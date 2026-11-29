import { useEffect, useState } from "react";
import { ApiError } from "./api";
import type { Change, ConfigurationView, Preview, Request } from "./api";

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

export function changeKey(change: Change): string {
  const data = change.data as
    | { id?: number; tag?: string; name?: string }
    | undefined;
  if (change.kind === "restore") return `restore/${change.clientId ?? ""}`;
  const identity =
    change.key ??
    change.requestId ??
    change.clientId ??
    data?.id ??
    data?.tag ??
    data?.name;
  return `${change.kind}/${identity ?? ""}`;
}

export function clientDraftId(requestId: string): string {
  return requestId.replaceAll("-", "").toLowerCase();
}

export function prepareDraft(draft: Draft) {
  const order: Partial<Record<Change["kind"], number>> = {
    restore: 0,
    node: 1,
    provider: 1,
    inbound: 2,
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
  const tags = new Set(
    [
      ...config.nodes.flatMap((node) => node.inbounds),
      ...config.externalInbounds,
    ].map((inbound) => inbound.tag),
  );
  for (const change of changes) {
    if (change.key || !change.data) continue;
    const data = change.data;
    if (change.kind === "client" && change.requestId) {
      const id = clientDraftId(change.requestId);
      if (!config.clients.some((client) => client.id === id)) {
        const { subscriptionInbounds, ...client } = data as Omit<
          ConfigurationView["config"]["clients"][number],
          "id" | "subscriptionInbounds"
        > & { subscriptionInbounds?: Record<string, string[] | null> };
        const overrides = Object.fromEntries(
          Object.entries(subscriptionInbounds ?? {}).flatMap(
            ([typeId, tags]) => (tags === null ? [] : [[typeId, tags]]),
          ),
        );
        config.clients.push({ ...client, id, subscriptionInbounds: overrides });
      }
    } else if (change.kind === "node" && "id" in data) {
      const { apiToken: _token, ...node } =
        data as ConfigurationView["config"]["nodes"][number] & {
          apiToken: string;
        };
      if (!config.nodes.some((item) => item.id === node.id))
        config.nodes.push({ ...node, inbounds: [] });
    } else if (change.kind === "provider") {
      const { name, updateInterval, inboundFilter } =
        data as ConfigurationView["config"]["externalSubscriptions"][number];
      if (
        !config.externalSubscriptions.some((provider) => provider.name === name)
      )
        config.externalSubscriptions.push({
          name,
          updateInterval,
          inboundFilter,
        });
    } else if (change.kind === "inbound") {
      const { nodeId, ...inbound } =
        data as ConfigurationView["config"]["nodes"][number]["inbounds"][number] & {
          nodeId?: number;
        };
      if (tags.has(inbound.tag)) continue;
      tags.add(inbound.tag);
      if (nodeId == null) {
        const { uri, ...external } =
          inbound as ConfigurationView["config"]["externalInbounds"][number];
        config.externalInbounds.push({
          ...external,
          uri: uri?.startsWith("@") ? uri : undefined,
        });
      } else
        config.nodes = config.nodes.map((node) =>
          node.id === nodeId
            ? { ...node, inbounds: [...node.inbounds, inbound] }
            : node,
        );
    }
  }
  return { ...live, config };
}
