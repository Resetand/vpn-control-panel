import { useEffect, useState } from "react";
import { ApiError } from "./api";
import type { Change, ConfigurationView, Entity, Preview, Request } from "./api";

export interface DraftItem {
  change?: Change;
  fields?: object;
  issue?: string;
}

export interface Draft {
  id: string;
  revision: number;
  items: Record<string, DraftItem>;
}

export type DraftPreview = ConfigurationView & Preview & {
  previousNames?: Record<string, string>;
  previousTypeLabels?: Record<string, string>;
};

export function entityChangeKey(kind: Entity | `create-${Entity}` | `delete-${Entity}`, id: string) {
  return `${kind.replace(/^create-/, "")}/${id}`;
}

export function changeKey(change: Change): string {
  if (change.kind === "restore") return `restore/${change.clientId ?? ""}`;
  return "id" in change ? entityChangeKey(change.kind, change.id) : change.kind;
}

export function prepareDraft(draft: Draft) {
  const order: Partial<Record<Change["kind"], number>> = {
    restore: 0,
    "create-node": 1,
    "create-provider": 1,
    node: 1,
    provider: 1,
    "create-inbound": 2,
    inbound: 2,
    "create-client": 3,
    settings: 3,
    client: 3,
  };
  const changes = Object.values(draft.items).flatMap((item) =>
    item.change ? [item.change] : [],
  );
  changes.sort((a, b) => (order[a.kind] ?? 4) - (order[b.kind] ?? 4));
  return { revision: draft.revision, changes };
}

export function useDraftPreview(draft: Draft | undefined, request: Request) {
  const envelope = draft && prepareDraft(draft);
  const signature = envelope?.changes.length ? JSON.stringify(envelope) : "";
  const draftId = draft?.id;
  const [validated, setValidated] = useState<{
    draftId?: string;
    signature: string;
    result?: DraftPreview;
    error?: unknown;
  }>();
  const [lastPreview, setLastPreview] = useState<{
    draftId?: string;
    revision: number;
    result: DraftPreview;
  }>();
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!signature) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      const { revision, changes } = JSON.parse(signature) as ReturnType<
        typeof prepareDraft
      >;
      request<DraftPreview>(
        "/draft/preview?scoped=true",
        { revision, changes },
        controller.signal,
      )
        .then((result) => {
          if (controller.signal.aborted) return;
          setValidated({ draftId, signature, result });
          setLastPreview({ draftId, revision, result });
        })
        .catch((error) => {
          if (!controller.signal.aborted)
            setValidated({ draftId, signature, error });
        });
    }, 250);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [draftId, signature, request, attempt]);

  const current =
    validated?.draftId === draftId && validated?.signature === signature
      ? validated
      : undefined;
  return {
    envelope,
    preview: current?.result,
    lastPreview:
      signature &&
      lastPreview?.draftId === draftId &&
      lastPreview?.revision === draft?.revision
        ? lastPreview?.result
        : undefined,
    error: current?.error,
    pending: !!signature && !current,
    conflict:
      current?.error instanceof ApiError && current.error.status === 409,
    retryable:
      current?.error !== undefined &&
      (!(current.error instanceof ApiError) || current.error.status >= 500),
    retry: () => {
      setValidated(undefined);
      setAttempt((previous) => previous + 1);
    },
  };
}

// Only project additions needed to open or select a just-staged record. The API
// supplies the effective assignments and the results of restores and deletions.
export function showPendingAdditions(
  live: ConfigurationView,
  changes: Change[],
): ConfigurationView {
  const config = {
    ...live.config,
    clients: [...live.config.clients],
    nodes: [...live.config.nodes],
    externalSubscriptions: [...live.config.externalSubscriptions],
    externalInbounds: [...live.config.externalInbounds],
  };
  for (const change of changes) {
    if (change.kind === "create-client") {
      const { id, data } = change;
      if (config.clients.some((client) => client.id === id)) continue;
      const overrides = Object.entries(data.subscriptionInbounds ?? {}).flatMap(
        ([profileId, inboundIds]) => inboundIds === null ? [] : [[profileId, inboundIds]],
      );
      config.clients.push({
        id,
        xuiEmail: "",
        comment: data.comment,
        subscriptionInbounds: Object.fromEntries(overrides),
      });
    } else if (change.kind === "create-node") {
      const { id, data } = change;
      if (config.nodes.some((node) => node.id === id)) continue;
      const { host, port, scheme, basePath, label, xuiFallbackClientEmail } = data;
      if (host === undefined || port === undefined) continue;
      config.nodes.push({ id, host, port, scheme, basePath, label, xuiFallbackClientEmail, inbounds: [] });
    } else if (change.kind === "create-provider") {
      const { id, data } = change;
      if (config.externalSubscriptions.some((provider) => provider.id === id)) continue;
      const { name, url, updateInterval, inboundFilter } = data;
      if (name === undefined || updateInterval === undefined) continue;
      config.externalSubscriptions.push({ id, name, url, updateInterval, inboundFilter });
    } else if (change.kind === "create-inbound") {
      const { id, data } = change;
      if (config.externalInbounds.some((inbound) => inbound.id === id) ||
          config.nodes.some((node) => node.inbounds.some((inbound) => inbound.id === id))) continue;
      const { nodeId, label, critical, outage, xuiInboundId, xuiFallbackClientEmail, feedId, selectorKind, selector, uri } = data;
      if (label === undefined) continue;
      const inbound = { id, label, critical, outage };
      if (nodeId && xuiInboundId !== undefined) {
        config.nodes = config.nodes.map((node) =>
          node.id === nodeId
            ? { ...node, inbounds: [...node.inbounds, { ...inbound, xuiInboundId, xuiFallbackClientEmail }] }
            : node,
        );
      } else if (feedId && selectorKind && selector !== undefined) {
        config.externalInbounds.push({ ...inbound, feedId, selectorKind, selector });
      } else if (!nodeId) {
        config.externalInbounds.push({ ...inbound, uri });
      }
    }
  }
  return { ...live, config };
}
