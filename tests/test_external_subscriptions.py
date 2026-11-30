from __future__ import annotations

import asyncio
import base64
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from storage import inbound_id
from vpn_control_plane.data import (
    ControlPlaneStore,
    ExternalInboundRecord,
    ExternalSubscriptionRecord,
)
from vpn_control_plane.data.legacy import MigrationError, normalize_legacy_configuration
from vpn_control_plane.data.legacy_identity import legacy_entity_id
from vpn_control_plane.external_subscriptions import (
    ExternalSubscriptionService,
    ResolvedExternalInbound,
    ResolvedInboundsStore,
    assign_slugs,
    build_resolved_inbounds,
    parse_subscription_body,
    resolve_reference,
    slugify,
)
from vpn_control_plane.subscription import SubscriptionService

JsonObject = dict[str, Any]

NL_GEO = "vless://uuid@1.1.1.1:443?type=tcp#%F0%9F%87%B1%F0%9F%87%B9%20%D0%9B%D0%B8%D1%82%D0%B2%D0%B0"  # 🇱🇹 Литва
FI_WL = "vless://uuid@2.2.2.2:443?type=tcp#%F0%9F%87%AB%F0%9F%87%AE%20Finland%2C%20Extra%20Whitelist%20Bravo"


def _store(tmp_path: Path, raw: JsonObject) -> ControlPlaneStore:
    store = ControlPlaneStore(tmp_path / "state.db")
    store.restore(normalize_legacy_configuration(raw))
    return store


def _cache_save(store: ControlPlaneStore, resolved: list[ResolvedExternalInbound]) -> None:
    cache = ResolvedInboundsStore(store)
    [source] = cache.sources()
    cache.save(source, resolved, refreshed_at=datetime(2026, 1, 1, tzinfo=UTC))


@pytest.mark.asyncio
async def test_successful_empty_feed_replaces_old_entries_and_respects_interval(tmp_path: Path) -> None:
    store = _service_data(tmp_path)
    responses = iter([f"{FI_WL}\n", ""])

    async def fetch(url: str) -> str:
        return next(responses)

    service = ExternalSubscriptionService(store, fetcher=fetch)
    first = await service.refresh_all()
    assert first[FEED]
    assert await service.refresh_all() == {FEED: []}
    await service.refresh_due()
    assert ResolvedInboundsStore(store).load(store.load_feeds()) == {FEED: []}


@pytest.mark.asyncio
async def test_late_refresh_cannot_replace_newer_success(tmp_path: Path) -> None:
    store = _service_data(tmp_path)
    earlier_started = asyncio.Event()
    earlier_released = asyncio.Event()

    async def earlier(url: str) -> str:
        earlier_started.set()
        await earlier_released.wait()
        return "vless://earlier#Bravo\n"

    async def later(url: str) -> str:
        return "vless://later#Bravo\n"

    first = ExternalSubscriptionService(store, fetcher=earlier, now=lambda: datetime(2026, 1, 1, tzinfo=UTC))
    second = ExternalSubscriptionService(store, fetcher=later, now=lambda: datetime(2026, 1, 2, tzinfo=UTC))
    pending = asyncio.create_task(first.refresh_all())
    await earlier_started.wait()
    await second.refresh_all()
    earlier_released.set()

    [entry] = (await pending)[FEED]
    assert entry.uri == "vless://later"


# --------------------------------------------------------------------------- parser


def test_parser_plain_body_strips_fragment_and_decodes_label() -> None:
    entries = parse_subscription_body(f"{NL_GEO}\n{FI_WL}\n# not a link\n")

    assert len(entries) == 2
    assert entries[0].uri == "vless://uuid@1.1.1.1:443?type=tcp"
    assert entries[0].label == "🇱🇹 Литва"
    assert entries[1].label == "🇫🇮 Finland, Extra Whitelist Bravo"


def test_parser_decodes_base64_body() -> None:
    encoded = base64.b64encode(f"{NL_GEO}\n{FI_WL}\n".encode()).decode("ascii")

    assert [entry.label for entry in parse_subscription_body(encoded)] == [
        "🇱🇹 Литва",
        "🇫🇮 Finland, Extra Whitelist Bravo",
    ]


# --------------------------------------------------------------------------- slug


def test_slugify_drops_flags_and_keeps_cyrillic() -> None:
    assert slugify("🇳🇱 Netherlands, Extra Whitelist Delta") == "netherlands-extra-whitelist-delta"
    assert slugify("Амстердам, Нидерланды, Extra") == "амстердам-нидерланды-extra"
    assert slugify("🇸🇪") == ""


def test_assign_slugs_is_deterministic_with_collision_suffixes() -> None:
    entries = parse_subscription_body(
        "\n".join(
            [
                "vless://b#Dup",
                "vless://a#Dup",
                "vless://c",  # no fragment -> untitled
            ]
        )
    )

    slugs = {entry.uri: slug for slug, entry in assign_slugs(entries)}

    # Sorted by uri: a -> dup, b -> dup-2; empty fragment -> untitled.
    assert slugs == {"vless://a": "dup", "vless://b": "dup-2", "vless://c": "untitled"}


# --------------------------------------------------------------------------- reference parsing / resolution


@pytest.mark.parametrize("bad", ["@blanc", "@blanc:", "@:slug", "@blanc:~"])
def test_import_rejects_malformed_reference(bad: str) -> None:
    with pytest.raises(MigrationError):
        normalize_legacy_configuration(
            _state(
                external_inbounds=[{"tag": "one", "label": "One", "uri": bad}], subscriptions=[_blanc()], client_tags=[]
            )
        )


FEED = legacy_entity_id("subscription_feed", "blanc")


def external(**source: Any) -> ExternalInboundRecord:
    return ExternalInboundRecord.model_validate({"id": inbound_id("test"), "label": "Test", **source})


def _resolved() -> dict[str, list[ResolvedExternalInbound]]:
    return {
        FEED: [
            ResolvedExternalInbound(
                slug="вильнюс-литва-extra", label="🇱🇹 Вильнюс, Литва", uri="vless://lt", updated_at="t"
            ),
            ResolvedExternalInbound(slug="осло-extra", label="🇳🇴 Осло", uri="vless://no", updated_at="t"),
        ]
    }


def test_resolve_reference_literal_passthrough() -> None:
    assert resolve_reference(external(uri="wireguard://x#WG"), {}) == "wireguard://x#WG"


def test_resolve_reference_exact_and_regex_and_missing() -> None:
    resolved = _resolved()
    assert (
        resolve_reference(external(feedId=FEED, selectorKind="slug", selector="вильнюс-литва-extra"), resolved)
        == "vless://lt"
    )
    assert resolve_reference(external(feedId=FEED, selectorKind="regex", selector="литва"), resolved) == "vless://lt"
    assert resolve_reference(external(feedId=FEED, selectorKind="slug", selector="does-not-exist"), resolved) is None
    assert resolve_reference(external(feedId=FEED, selectorKind="regex", selector="непонятно"), resolved) is None
    assert (
        resolve_reference(
            external(feedId=legacy_entity_id("subscription_feed", "unknown"), selectorKind="regex", selector="x"),
            resolved,
        )
        is None
    )


# --------------------------------------------------------------------------- resolved-inbounds storage


def test_untouched_feed_has_no_cache(tmp_path: Path) -> None:
    store = _store(tmp_path, {"externalSubscriptions": [_blanc()]})
    assert ResolvedInboundsStore(store).load(store.load_feeds()) == {}


def test_store_roundtrip(tmp_path: Path) -> None:
    store = _store(tmp_path, {"externalSubscriptions": [_blanc()]})
    _cache_save(store, _resolved()[FEED])

    reloaded = ResolvedInboundsStore(ControlPlaneStore(store.data_file)).load(store.load_feeds())
    assert reloaded[FEED][0].slug == "вильнюс-литва-extra"
    assert reloaded[FEED][0].updated_at == _resolved()[FEED][0].updated_at
    with store.connection() as db:
        assert db.execute("SELECT uri FROM subscription_feed_entry WHERE position=0").fetchone()[0] == "vless://lt"


# --------------------------------------------------------------------------- state model validation


def _state(
    *, external_inbounds: list[JsonObject], subscriptions: list[JsonObject], client_tags: list[str]
) -> JsonObject:
    return {
        "nodes": [],
        "externalInbounds": external_inbounds,
        "externalSubscriptions": subscriptions,
        "clients": [{"id": "c1", "comment": "c", "subId": "tok", "inboundTags": client_tags}],
        "defaultClientInboundTags": [],
    }


def _blanc(**overrides: Any) -> JsonObject:
    base = {"name": "blanc", "url": "https://feed.example/sub", "updateInterval": 60}
    base.update(overrides)
    return base


def test_reference_to_known_subscription_loads_even_when_slug_absent(tmp_path: Path) -> None:
    state = _state(
        external_inbounds=[{"tag": "blanc-lt", "label": "🇱🇹 Литва", "uri": "@blanc:~литва"}],
        subscriptions=[_blanc()],
        client_tags=["blanc-lt"],
    )
    # The tag can be declared before its feed has been fetched.
    loaded = _store(tmp_path, state).load_state()
    entry = loaded.external_inbounds[0]
    assert (entry.feed_id, entry.selector_kind, entry.selector) == (FEED, "regex", "литва")


def test_reference_to_unknown_subscription_is_rejected(tmp_path: Path) -> None:
    state = _state(
        external_inbounds=[{"tag": "x", "label": "X", "uri": "@typo:slug"}],
        subscriptions=[_blanc()],
        client_tags=[],
    )
    with pytest.raises(MigrationError, match="unknown subscription"):
        _store(tmp_path, state)


def test_reference_with_invalid_regex_is_rejected(tmp_path: Path) -> None:
    state = _state(
        external_inbounds=[{"tag": "x", "label": "X", "uri": "@blanc:~["}],
        subscriptions=[_blanc()],
        client_tags=[],
    )
    with pytest.raises(MigrationError, match="invalid regex"):
        _store(tmp_path, state)


def test_duplicate_subscription_name_is_rejected(tmp_path: Path) -> None:
    state = _state(external_inbounds=[], subscriptions=[_blanc(), _blanc(url="https://other")], client_tags=[])
    with pytest.raises(MigrationError, match="duplicate external subscription name"):
        _store(tmp_path, state)


def test_invalid_inbound_filter_regex_is_rejected() -> None:
    with pytest.raises(ValueError):
        ExternalSubscriptionRecord.model_validate(_blanc(id=FEED, inboundFilter="["))


def test_feed_name_can_contain_punctuation_without_changing_its_id() -> None:
    feed = ExternalSubscriptionRecord.model_validate(_blanc(id=FEED, name="bl:anc"))
    assert feed.id == FEED and feed.name == "bl:anc"


# --------------------------------------------------------------------------- build_resolved_inbounds


def test_build_resolved_inbounds_applies_filter_and_stamps_now() -> None:
    subscription = ExternalSubscriptionRecord.model_validate(_blanc(id=FEED, inboundFilter="Литва"))
    entries = parse_subscription_body(f"{NL_GEO}\n{FI_WL}\n")  # only NL_GEO label contains "Литва"

    resolved = build_resolved_inbounds(subscription, entries, now="t1")
    assert [r.slug for r in resolved] == ["литва"]
    assert resolved[0].uri == "vless://uuid@1.1.1.1:443?type=tcp"
    assert resolved[0].updated_at == "t1"


def test_build_resolved_inbounds_without_filter_takes_all() -> None:
    subscription = ExternalSubscriptionRecord.model_validate(_blanc(id=FEED))
    entries = parse_subscription_body(f"{NL_GEO}\n{FI_WL}\n")

    assert len(build_resolved_inbounds(subscription, entries, now="t")) == 2


# --------------------------------------------------------------------------- refresh service


def _service_data(tmp_path: Path) -> ControlPlaneStore:
    return _store(
        tmp_path,
        _state(
            external_inbounds=[{"tag": "blanc-fi", "label": "🇫🇮 Финляндия", "uri": "@blanc:~bravo"}],
            subscriptions=[_blanc(inboundFilter="Bravo")],
            client_tags=["blanc-fi"],
        ),
    )


@pytest.mark.asyncio
async def test_refresh_caches_filtered_links(tmp_path: Path) -> None:
    store = _service_data(tmp_path)

    async def fetch(url: str) -> str:
        return f"{NL_GEO}\n{FI_WL}\n"

    service = ExternalSubscriptionService(store, fetcher=fetch)
    await service.refresh_due()

    resolved = ResolvedInboundsStore(store).load(store.load_feeds())
    assert [r.slug for r in resolved[FEED]] == ["finland-extra-whitelist-bravo"]


@pytest.mark.asyncio
async def test_refresh_keeps_last_known_on_fetch_failure(tmp_path: Path) -> None:
    store = _service_data(tmp_path)
    cache = ResolvedInboundsStore(store)
    _cache_save(store, [ResolvedExternalInbound(slug="cached", label="C", uri="vless://cached", updated_at="t")])

    async def failing(url: str) -> str:
        raise RuntimeError("boom")

    service = ExternalSubscriptionService(store, fetcher=failing)
    await service.refresh_due()

    assert cache.load(store.load_feeds())[FEED][0].uri == "vless://cached"


@pytest.mark.asyncio
async def test_refresh_respects_interval_and_dedupes_url(tmp_path: Path) -> None:
    store = _service_data(tmp_path)
    calls = {"n": 0}

    async def counting(url: str) -> str:
        calls["n"] += 1
        return f"{FI_WL}\n"

    service = ExternalSubscriptionService(store, fetcher=counting)
    await service.refresh_due()
    await service.refresh_due()  # within 60-minute interval -> no refetch

    assert calls["n"] == 1


@pytest.mark.parametrize(
    ("field", "value"),
    [("url", "https://replacement.example.test/source"), ("inboundFilter", "Alternate")],
)
@pytest.mark.asyncio
async def test_source_change_hides_previous_links_and_refetches_on_restart(
    tmp_path: Path, field: str, value: str
) -> None:
    store = _service_data(tmp_path)
    subscription = SubscriptionService(store, public_base_url="https://example.test/s")

    async def original(url: str) -> str:
        return "vless://original#Finland-Bravo\n"

    await ExternalSubscriptionService(store, fetcher=original).refresh_due()
    assert len((await subscription.build("tok")).links) == 1
    snapshot = store.snapshot()
    snapshot.raw["externalSubscriptions"][0][field] = value
    store.commit(snapshot.raw, expected_revision=snapshot.revision.id, actor="Owner", description="Replace source")

    assert (await subscription.build("tok")).links == []
    fetched: list[str] = []

    async def replacement(url: str) -> str:
        fetched.append(url)
        return "vless://replacement#Finland-Bravo-Alternate\n"

    await ExternalSubscriptionService(store, fetcher=replacement).refresh_due()

    assert fetched == [store.load_state().external_subscriptions[0].url]
    [link] = (await subscription.build("tok")).links
    assert link.startswith("vless://replacement")


@pytest.mark.asyncio
async def test_revision_restore_reuses_matching_cached_feed_without_network(tmp_path: Path) -> None:
    store = _service_data(tmp_path)
    initial = store.snapshot()
    _cache_save(store, [ResolvedExternalInbound(slug="bravo", label="Bravo", uri="vless://cached", updated_at="t")])
    changed = store.snapshot().raw
    changed["externalSubscriptions"][0]["url"] = "https://other.example/source"
    store.commit(changed, expected_revision=initial.revision.id, actor="Owner", description="Replace source")
    subscription = SubscriptionService(store, public_base_url="https://example.test/s")
    assert not (await subscription.build("tok")).links

    store.commit(
        initial.raw,
        expected_revision=initial.revision.id + 1,
        actor="Owner",
        description="Restore",
        restored_from=initial.revision.id,
    )

    [link] = (await subscription.build("tok")).links
    assert link.startswith("vless://cached")


# --------------------------------------------------------------------------- end-to-end render resilience


@pytest.mark.asyncio
async def test_subscription_render_resolves_refs_and_skips_missing(tmp_path: Path) -> None:
    store = _store(
        tmp_path,
        _state(
            external_inbounds=[
                {"tag": "blanc-se", "label": "🇸🇪 Швеция", "uri": "@blanc:~швеция"},
                {"tag": "blanc-missing", "label": "X", "uri": "@blanc:does-not-exist"},
                {"tag": "wg", "label": "WG", "uri": "wireguard://literal#WG"},
            ],
            subscriptions=[_blanc()],
            client_tags=["blanc-se", "blanc-missing", "wg"],
        ),
    )
    _cache_save(
        store,
        [
            ResolvedExternalInbound(
                slug="стокгольм-швеция-extra", label="🇸🇪 Стокгольм", uri="vless://se", updated_at="t"
            )
        ],
    )

    service = SubscriptionService(store, public_base_url="https://example.test/s")
    built = await service.build("tok")

    # Resolved Sweden + literal WG are present; the unresolved reference is silently skipped.
    assert any(link.startswith("vless://se") for link in built.links)
    assert any(link.startswith("wireguard://literal") for link in built.links)
    assert len(built.links) == 2


@pytest.mark.asyncio
async def test_damaged_cached_uri_preserves_other_links_from_the_same_subscription(tmp_path: Path) -> None:
    store = _store(
        tmp_path,
        _state(
            external_inbounds=[
                {"tag": "a", "label": "A", "uri": "@blanc:a"},
                {"tag": "b", "label": "B", "uri": "@blanc:b"},
                {"tag": "local", "label": "Local", "uri": "vless://literal"},
            ],
            subscriptions=[_blanc()],
            client_tags=["a", "b", "local"],
        ),
    )
    _cache_save(
        store,
        [ResolvedExternalInbound(slug=slug, label=slug, uri=f"vless://{slug}", updated_at="t") for slug in ("a", "b")],
    )
    with store.connection(write=True) as db:
        db.execute("PRAGMA ignore_check_constraints=ON")
        db.execute("UPDATE subscription_feed_entry SET uri=X'00' WHERE slug='a'")

    links = (await SubscriptionService(store, public_base_url="https://example.test/s").build("tok")).links

    assert [link.split("#")[0] for link in links] == ["vless://b", "vless://literal"]
