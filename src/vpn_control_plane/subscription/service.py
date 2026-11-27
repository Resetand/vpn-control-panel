from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import secrets
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from importlib.resources import files
from io import BytesIO
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit

import qrcode  # type: ignore[import-untyped]
from fastapi import Response

from vpn_control_plane.data import (
    ClientRecord,
    ControlPlaneState,
    ControlPlaneStore,
    ExternalCatalogInbound,
    NodeCatalogInbound,
    NodeInboundRecord,
    NodeRecord,
    SubscriptionMetadata,
    build_inbound_catalog,
    effective_inbound_tags,
    subscription_metadata,
)
from vpn_control_plane.data.subscription_types import ABROAD_SUBSCRIPTION_TYPE, DEFAULT_SUBSCRIPTION_TYPE
from vpn_control_plane.external_subscriptions.cache import ResolvedInboundsStore, resolve_reference
from vpn_control_plane.provisioning import client_email
from vpn_control_plane.xui import XuiNodeClient


class SubscriptionError(RuntimeError):
    pass


class UnknownSubscriptionClientError(SubscriptionError):
    pass


class UnknownSubscriptionTypeError(SubscriptionError):
    pass


@dataclass(frozen=True)
class BuiltSubscription:
    client: ClientRecord
    links: list[str]
    metadata: SubscriptionMetadata
    public_url: str
    subscription_userinfo: str | None = None
    node_errors: tuple[str, ...] = field(default_factory=tuple)
    delivered_tags: tuple[str, ...] = ()
    failed_node_ids: tuple[int, ...] = ()


@dataclass
class SubscriptionTraffic:
    matched: bool = False
    upload: int = 0
    download: int = 0
    total: int = 0
    expire: int | None = None

    def add(self, stat: object) -> None:
        if not isinstance(stat, dict):
            return
        self.matched = True
        self.upload += _nonnegative_int(stat.get("up"))
        self.download += _nonnegative_int(stat.get("down"))
        total = _nonnegative_int(stat.get("total"))
        if total > 0:
            self.total += total
        expire = _timestamp_seconds(stat.get("expiryTime"))
        if expire is not None:
            self.expire = max(self.expire or 0, expire)


@dataclass(frozen=True)
class _NodeSubscriptionData:
    links_by_tag: dict[str, str] = field(default_factory=dict)
    traffic: object = None
    error: str | None = None


def normalize_subscription_base_url(value: str) -> str:
    return value.rstrip("/")


def build_public_subscription_url(public_base_url: str, sub_id: str) -> str:
    return f"{normalize_subscription_base_url(public_base_url)}/{quote(sub_id.strip('/'), safe='')}"


def build_public_subscription_token(sub_id: str, salt: str | None) -> str:
    sub_id = sub_id.strip().strip("/")
    if not salt:
        return sub_id
    digest = hmac.new(salt.encode("utf-8"), sub_id.encode("utf-8"), hashlib.sha256).digest()
    return _base62_encode(int.from_bytes(digest, byteorder="big"))


def _base62_encode(value: int) -> str:
    alphabet = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
    if value == 0:
        return alphabet[0]
    encoded = ""
    base = len(alphabet)
    while value:
        value, remainder = divmod(value, base)
        encoded = f"{alphabet[remainder]}{encoded}"
    return encoded


class SubscriptionService:
    def __init__(
        self,
        store: ControlPlaneStore,
        *,
        public_base_url: str,
        token_salt: str | None = None,
        node_client_factory: Callable[[NodeRecord], XuiNodeClient] | None = None,
        resolved_inbounds_path: Path | str | None = None,
        node_fetch_timeout_seconds: float = 4.0,
    ) -> None:
        self._store = store
        self._public_base_url = normalize_subscription_base_url(public_base_url)
        self._token_salt = token_salt or None
        self._node_client_factory = node_client_factory or XuiNodeClient
        self._node_fetch_timeout_seconds = node_fetch_timeout_seconds
        self._resolved_inbounds_store = (
            ResolvedInboundsStore(resolved_inbounds_path) if resolved_inbounds_path is not None else None
        )

    def public_token_for_client(self, client: ClientRecord) -> str:
        return build_public_subscription_token(client.effective_sub_id, self._token_salt)

    def public_url_for_client(self, client: ClientRecord, type_id: str = DEFAULT_SUBSCRIPTION_TYPE) -> str:
        token = self.public_token_for_client(client)
        # Preserve both published URL formats. A query parameter keeps new type IDs out of the
        # namespace already used by configured legacy route prefixes and existing client IDs.
        if type_id == ABROAD_SUBSCRIPTION_TYPE:
            return build_public_subscription_url(f"{self._public_base_url}/{ABROAD_SUBSCRIPTION_TYPE}", token)
        url = build_public_subscription_url(self._public_base_url, token)
        return url if type_id == DEFAULT_SUBSCRIPTION_TYPE else f"{url}?{urlencode({'typeId': type_id})}"

    def is_public_token_for_client(self, token: str, client: ClientRecord) -> bool:
        return secrets.compare_digest(token.strip().strip("/"), self.public_token_for_client(client))

    async def build(self, requested_sub_id: str, *, type_id: str = DEFAULT_SUBSCRIPTION_TYPE) -> BuiltSubscription:
        requested_sub_id = requested_sub_id.strip().strip("/")
        state = await asyncio.to_thread(self._store.load_state)
        client = self._find_client(state.clients, requested_sub_id)
        if client is None:
            raise UnknownSubscriptionClientError("unknown subscription client")

        return await self.build_for_client(state, client, type_id=type_id)

    async def build_for_client(
        self, state: ControlPlaneState, client: ClientRecord, *, type_id: str = DEFAULT_SUBSCRIPTION_TYPE
    ) -> BuiltSubscription:
        if type_id not in state.subscription_types:
            raise UnknownSubscriptionTypeError("unknown subscription type")
        catalog = build_inbound_catalog(state)
        resolved_inbounds = (
            await asyncio.to_thread(self._resolved_inbounds_store.load, state.external_subscriptions)
            if self._resolved_inbounds_store is not None
            else {}
        )
        requested_tags = effective_inbound_tags(state, client, type_id)
        requested_nodes: dict[int, tuple[NodeRecord, list[NodeInboundRecord]]] = {}
        for tag in requested_tags:
            catalog_inbound = catalog[tag]
            if isinstance(catalog_inbound, NodeCatalogInbound):
                _, inbounds = requested_nodes.setdefault(catalog_inbound.node.id, (catalog_inbound.node, []))
                inbounds.append(catalog_inbound.inbound)

        node_clients: dict[int, XuiNodeClient] = {}
        node_data: dict[int, _NodeSubscriptionData] = {}
        node_errors: list[str] = []
        links: list[str] = []
        delivered_tags: list[str] = []
        traffic = SubscriptionTraffic()
        email = client_email(client.id)

        try:
            fetch_node_ids: list[int] = []
            fetch_tasks: list[asyncio.Task[_NodeSubscriptionData]] = []
            for node_id, (node, inbounds) in requested_nodes.items():
                try:
                    node_client = self._node_client_factory(node)
                except Exception as exc:  # noqa: BLE001 - isolate a broken node client.
                    node_data[node_id] = _NodeSubscriptionData(error=str(exc))
                    continue
                node_clients[node_id] = node_client
                fetch_node_ids.append(node_id)
                fetch_tasks.append(asyncio.create_task(self._fetch_node_data(node, inbounds, node_client, email)))
            fetched = await asyncio.gather(*fetch_tasks)
            node_data.update(zip(fetch_node_ids, fetched, strict=True))
            for node_id, data in node_data.items():
                if data.error is not None:
                    node_errors.append(f"node {node_id}: {data.error}")
                elif data.traffic is not None:
                    traffic.add(data.traffic)

            for tag in requested_tags:
                catalog_inbound = catalog[tag]
                if isinstance(catalog_inbound, ExternalCatalogInbound):
                    external_inbound = catalog_inbound.inbound
                    # uri is either a literal link or an "@name:slug" reference resolved from the
                    # external-subscriptions file; an unresolved reference is silently skipped.
                    uri = resolve_reference(external_inbound.uri, resolved_inbounds)
                    if uri and uri.strip():
                        delivered_tags.append(tag)
                        links.append(_normalize_link(uri.strip(), external_inbound.label, keep_fragment=True))
                    continue

                assert isinstance(catalog_inbound, NodeCatalogInbound)
                node = catalog_inbound.node
                node_inbound = catalog_inbound.inbound

                # Emit ONLY this allowed inbound's link, relabelled with our friendly label
                # (the panel fragment is the inbound remark, not our control-plane label).
                data = node_data[node.id]
                link = data.links_by_tag.get(tag)
                if link:
                    delivered_tags.append(tag)
                    links.append(_normalize_link(link, node_inbound.label))
        finally:
            await asyncio.gather(*(self._close_node_client(client) for client in node_clients.values()))

        metadata = subscription_metadata(state, type_id)
        return BuiltSubscription(
            client=client,
            links=links,
            metadata=metadata,
            public_url=self.public_url_for_client(client, type_id),
            subscription_userinfo=_build_subscription_userinfo(metadata.subscription_userinfo, traffic),
            node_errors=tuple(node_errors),
            delivered_tags=tuple(delivered_tags),
            failed_node_ids=tuple(i for i, item in node_data.items() if item.error),
        )

    async def _fetch_node_data(
        self,
        node: NodeRecord,
        inbounds: list[NodeInboundRecord],
        client: XuiNodeClient,
        email: str,
    ) -> _NodeSubscriptionData:
        links_by_tag: dict[str, str] = {}
        fallbacks: dict[str, list[tuple[str, str]]] = {}
        links_fetched = False
        error = None
        try:
            async with asyncio.timeout(self._node_fetch_timeout_seconds):
                remarks = {
                    ib.id: str(ib.raw.get("remark") or "")
                    for ib in await client.list_inbounds()
                    if ib.raw.get("enable") is not False
                }
                personal = _links_by_remark(await client.get_client_links(email))
                for inbound in inbounds:
                    fallback = inbound.xui_fallback_client_email or node.xui_fallback_client_email
                    targets = fallbacks.setdefault(fallback, []) if fallback and fallback != email else None
                    remark = remarks.get(inbound.xui_inbound_id)
                    if remark and remark in personal:
                        links_by_tag[inbound.tag] = personal[remark]
                    elif remark and targets is not None:
                        targets.append((inbound.tag, remark))

                async def read_fallback(fallback: str, targets: list[tuple[str, str]]) -> None:
                    by_remark = _links_by_remark(await client.get_client_links(fallback))
                    for tag, remark in targets:
                        if remark in by_remark:
                            links_by_tag[tag] = by_remark[remark]

                # A failed fallback must not discard the personal links or the other accounts' links.
                results = await asyncio.gather(
                    *(read_fallback(fallback, targets) for fallback, targets in fallbacks.items() if targets),
                    return_exceptions=True,
                )
                error = next((str(result) for result in results if isinstance(result, Exception)), None)
                links_fetched = True
                try:
                    traffic = await client.get_client_traffic(email)
                    for fallback in fallbacks:
                        if traffic:
                            break
                        traffic = await client.get_client_traffic(fallback)
                except Exception:  # noqa: BLE001 - traffic is non-fatal
                    traffic = None
                return _NodeSubscriptionData(links_by_tag, traffic, error)
        except TimeoutError:
            if links_fetched:
                return _NodeSubscriptionData(links_by_tag, error=error)
            return _NodeSubscriptionData(links_by_tag, error=f"timed out after {self._node_fetch_timeout_seconds:g}s")
        except Exception as exc:  # noqa: BLE001 - keep partial subscriptions available when one node is down.
            return _NodeSubscriptionData(links_by_tag, error=str(exc))

    async def _close_node_client(self, client: XuiNodeClient) -> None:
        close = getattr(client, "close", None)
        if close is None:
            return
        try:
            async with asyncio.timeout(self._node_fetch_timeout_seconds):
                await close()
        except Exception:  # noqa: BLE001 - cleanup must not break a ready subscription.
            pass

    def _find_client(self, clients: Sequence[ClientRecord], requested_sub_id: str) -> ClientRecord | None:
        for client in clients:
            if client.effective_sub_id == requested_sub_id:
                return client
        for client in clients:
            if requested_sub_id in client.legacy_subscription_ids:
                return client
        if self._token_salt:
            for client in clients:
                if secrets.compare_digest(requested_sub_id, self.public_token_for_client(client)):
                    return client
        return None


def _links_by_remark(links: list[str]) -> dict[str, str]:
    by_remark: dict[str, str] = {}
    for link in links:
        by_remark.setdefault(_panel_link_remark(link), link)
    return by_remark


def render_subscription_response(subscription: BuiltSubscription) -> Response:
    return render_subscription_text_response(subscription)


def render_subscription_by_accept(subscription: BuiltSubscription, accept: str | None) -> Response:
    if _accepts(accept, "text/html"):
        return render_subscription_html_response(subscription)
    if _accepts(accept, "application/json"):
        return render_subscription_json_response(subscription)
    return render_subscription_text_response(subscription)


def render_subscription_text_response(subscription: BuiltSubscription) -> Response:
    encoded_body = _encoded_subscription_body(subscription)
    return Response(
        content=encoded_body,
        media_type="text/plain; charset=utf-8",
        headers=subscription_metadata_headers(
            subscription.metadata,
            subscription.public_url,
            subscription_userinfo=subscription.subscription_userinfo,
        ),
    )


def render_subscription_json_response(subscription: BuiltSubscription) -> Response:
    payload = _subscription_view_payload(subscription)
    return Response(
        content=json.dumps(payload, ensure_ascii=False),
        media_type="application/json; charset=utf-8",
    )


def render_subscription_html_response(subscription: BuiltSubscription) -> Response:
    payload = _subscription_view_payload(subscription, include_qr=True)
    template = files("vpn_control_plane.subscription").joinpath("assets/subscription.html").read_text(encoding="utf-8")
    title = payload["subscription"]["title"]
    nonce = secrets.token_urlsafe(18)
    template = template.replace("<script>", f'<script nonce="{nonce}">')
    content = template.replace("__SUBSCRIPTION_TITLE__", _html_escape(title)).replace(
        "__SUBSCRIPTION_PAYLOAD__",
        _json_script_escape(json.dumps(payload, ensure_ascii=False)),
    )
    # This public page shares its origin with the private admin UI; only our inline script may run.
    return Response(
        content=content,
        media_type="text/html; charset=utf-8",
        headers={
            "Content-Security-Policy": f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; "
            "img-src data:; base-uri 'none'; form-action 'none'",
            "Referrer-Policy": "no-referrer",
        },
    )


def _decoded_subscription_body(subscription: BuiltSubscription) -> str:
    decoded_body = "\n".join(subscription.links)
    if decoded_body:
        decoded_body = f"{decoded_body}\n"
    return decoded_body


def _encoded_subscription_body(subscription: BuiltSubscription) -> str:
    return base64.b64encode(_decoded_subscription_body(subscription).encode("utf-8")).decode("ascii")


def _subscription_view_payload(subscription: BuiltSubscription, *, include_qr: bool = False) -> dict[str, Any]:
    profile_title = subscription.metadata.profile_title or ""
    client_title = subscription.client.comment or subscription.client.effective_sub_id
    title = profile_title or client_title
    links = [_subscription_link_payload(link, index) for index, link in enumerate(subscription.links)]
    subscription_info: dict[str, Any] = {
        "id": subscription.client.effective_sub_id,
        "title": title,
        "profile_title": profile_title,
        "client_title": client_title,
        "public_url": subscription.public_url,
        "decoded": _decoded_subscription_body(subscription),
        "encoded": _encoded_subscription_body(subscription),
    }
    if include_qr:
        subscription_info["qr"] = _qr_png_data_uri(subscription.public_url)

    return {
        "subscription": subscription_info,
        "links": links,
        "recommended_clients": _recommended_clients(),
        "metadata": subscription.metadata.model_dump(by_alias=True),
        "subscription_userinfo": subscription.subscription_userinfo,
        "node_errors": list(subscription.node_errors),
    }


def _subscription_link_payload(link: str, index: int) -> dict[str, Any]:
    return {
        "name": subscription_link_name(link, index),
        "protocol": _subscription_link_protocol(link),
        "url": link,
    }


def subscription_link_name(link: str, index: int) -> str:
    fragment = urlsplit(link).fragment
    if fragment:
        try:
            decoded = unquote(fragment).strip()
        except Exception:  # noqa: BLE001 - fragments from external links can be arbitrary.
            decoded = fragment.strip()
        if decoded:
            return decoded
    return f"Key {index + 1}"


def _subscription_link_protocol(link: str) -> str:
    scheme, separator, _rest = link.partition("://")
    if separator and scheme:
        return scheme.upper()
    return "LINK"


def _recommended_clients() -> dict[str, dict[str, str]]:
    content = files("vpn_control_plane.telegram").joinpath("clients_recommended.json").read_text(encoding="utf-8")
    return cast(dict[str, dict[str, str]], json.loads(content))


def _qr_png_data_uri(value: str) -> str:
    image = qrcode.make(value)
    buffer = BytesIO()
    image.save(buffer, "PNG")
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def _accepts(accept: str | None, media_type: str) -> bool:
    if not accept:
        return False
    for item in accept.lower().split(","):
        value = item.split(";", 1)[0].strip()
        if value == media_type:
            return True
    return False


def _html_escape(value: object) -> str:
    return str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _json_script_escape(value: str) -> str:
    return value.replace("&", r"\u0026").replace("<", r"\u003c").replace(">", r"\u003e")


def subscription_metadata_headers(
    metadata: SubscriptionMetadata,
    public_url: str,
    *,
    subscription_userinfo: str | None = None,
) -> dict[str, str]:
    headers: dict[str, str] = {"content-disposition": 'attachment; filename="subscription.txt"'}
    if metadata.profile_title:
        headers["profile-title"] = _base64_header(metadata.profile_title)
    if metadata.profile_update_interval is not None:
        headers["profile-update-interval"] = str(metadata.profile_update_interval)
    headers["profile-web-page-url"] = metadata.profile_web_page_url or public_url
    userinfo = subscription_userinfo or metadata.subscription_userinfo
    if userinfo:
        headers["subscription-userinfo"] = userinfo
    if metadata.support_url:
        headers["support-url"] = metadata.support_url
    if metadata.announce:
        headers["announce"] = _base64_header(metadata.announce)
    if metadata.routing:
        routing_enable = metadata.routing_enable if metadata.routing_enable is not None else True
        headers["routing-enable"] = str(routing_enable).lower()
        headers["routing"] = metadata.routing
    elif metadata.routing_enable is not None:
        headers["routing-enable"] = str(metadata.routing_enable).lower()
    return headers


def _build_subscription_userinfo(configured_userinfo: str | None, traffic: SubscriptionTraffic) -> str | None:
    if not traffic.matched:
        return configured_userinfo

    configured = _parse_subscription_userinfo(configured_userinfo)
    total = traffic.total if traffic.total > 0 else _nonnegative_int(configured.get("total"))
    values = {
        "upload": str(traffic.upload),
        "download": str(traffic.download),
        "total": str(total),
    }
    expire = traffic.expire or _timestamp_seconds(configured.get("expire"))
    if expire is not None:
        values["expire"] = str(expire)
    return "; ".join(f"{key}={value}" for key, value in values.items())


def _parse_subscription_userinfo(value: str | None) -> dict[str, str]:
    if not value:
        return {}
    parsed: dict[str, str] = {}
    for part in value.split(";"):
        key, separator, raw_value = part.strip().partition("=")
        if separator and key:
            parsed[key.strip()] = raw_value.strip()
    return parsed


def _nonnegative_int(value: object) -> int:
    if isinstance(value, bool):
        parsed = int(value)
    elif isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = int(value)
        except ValueError:
            return 0
    else:
        return 0
    return max(parsed, 0)


def _timestamp_seconds(value: object) -> int | None:
    timestamp = _nonnegative_int(value)
    if timestamp <= 0:
        return None
    if timestamp >= 10_000_000_000:
        return timestamp // 1000
    return timestamp


# AmneziaWG share links are ``vpn://<base64 wg config>``: the whole payload is the config,
# so a ``#label`` suffix would corrupt the base64 the client decodes, and the inbound remark
# arrives as a ``# <remark>`` comment inside that config instead of as a URL fragment.
_AMNEZIAWG_SCHEME = "vpn://"


def _panel_link_remark(uri: str) -> str:
    """The inbound remark the panel keyed this share link by — its URL fragment, except for
    AmneziaWG links, where it is a comment line inside the encoded WireGuard config."""
    fragment = unquote(urlsplit(uri).fragment)
    if fragment or not uri.lower().startswith(_AMNEZIAWG_SCHEME):
        return fragment
    payload = uri[len(_AMNEZIAWG_SCHEME) :]
    try:
        config = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return ""
    for line in config.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            return stripped.lstrip("#").strip()
    return ""


# Query parameters defined by the official Hysteria2 URI scheme
# (https://v2.hysteria.network/docs/developers/URI-Scheme/). Anything else is a
# third-party extension and must not be assumed to be understood by other clients.
_HYSTERIA2_SCHEMES = ("hysteria2://", "hy2://")
_HYSTERIA2_SPEC_PARAMS = {"sni", "insecure", "obfs", "obfs-password", "pinsha256", "mport"}


def _normalize_link(uri: str, label: str, *, keep_fragment: bool = False) -> str:
    if uri.lower().startswith(_AMNEZIAWG_SCHEME):
        return uri
    prefix, _, fragment = uri.partition("#")
    if label and not (keep_fragment and fragment):
        uri = f"{prefix}#{quote(label, safe='')}"
    return _normalize_hysteria2_link(uri)


def _normalize_hysteria2_link(uri: str) -> str:
    """3x-ui emits Hysteria2 share links in the v2rayN/Xray dialect -- it appends ``fp``,
    ``security``, ``type`` and ``alpn`` query params and uses ``allowInsecure``. None of those
    belong to the official Hysteria2 URI scheme. Lenient clients (e.g. Happ) silently normalize
    the link, but strict parsers (sing-box via podkop) trip over the extras -- notably ``fp`` --
    and fail to build a working outbound.

    Keep only the spec-defined query params, translating ``allowInsecure`` to ``insecure``, and
    preserve everything else (auth, host, port, fragment label) verbatim."""
    if not uri.lower().startswith(_HYSTERIA2_SCHEMES):
        return uri

    parts = urlsplit(uri)
    kept: list[tuple[str, str]] = []
    seen: set[str] = set()
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        name = key.lower()
        if name == "allowinsecure":
            name, key, value = "insecure", "insecure", ("1" if value in ("1", "true") else "0")
        if name not in _HYSTERIA2_SPEC_PARAMS or name in seen:
            continue
        seen.add(name)
        kept.append((key, value))

    query = urlencode(kept)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))


def _base64_header_payload(value: str) -> bytes | None:
    if not value.startswith("base64:"):
        return None
    try:
        return base64.b64decode(value.removeprefix("base64:"), validate=True)
    except ValueError:
        return None


def _base64_header(value: str) -> str:
    if _base64_header_payload(value) is not None:
        return value
    return "base64:" + base64.b64encode(value.encode("utf-8")).decode("ascii")
