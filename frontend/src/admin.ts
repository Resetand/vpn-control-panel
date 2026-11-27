import { createContext, useContext, useState } from "react";
import { errorMessage } from "./api";
import type { Change, ConfigurationView, Request, State } from "./api";
import type { Draft, DraftItem, DraftPreview } from "./draft";

type Entity = "client" | "node" | "inbound" | "provider";

interface Admin {
  state: ConfigurationView;
  preview?: DraftPreview;
  live: State;
  request: Request;
  draft?: Draft;
  put: (key: string, item?: DraftItem) => void;
  stage: (change: Change, title?: string, note?: string) => void;
  refreshProvider: (name: string) => Promise<void>;
}

export const AdminContext = createContext<Admin | null>(null);

export function useAdmin(): Admin {
  const admin = useContext(AdminContext);
  if (admin === null) throw new Error("Admin provider is missing");
  return admin;
}

export function useDraftForm<T extends object>(
  key: string,
  initial: T,
  prepare: (value: T, edits: Partial<T>) => Pick<DraftItem, "change" | "issue">,
) {
  const { draft, put } = useAdmin();
  const item = draft?.items[key];
  const edits: Partial<T> = (item?.fields as Partial<T> | undefined) ?? {};
  const value = { ...initial, ...edits };

  function update(fields: Partial<T>) {
    const nextEdits = { ...edits, ...fields };
    const item = prepare({ ...initial, ...nextEdits }, nextEdits);
    put(
      key,
      item.change || item.issue ? { fields: nextEdits, ...item } : undefined,
    );
  }

  return { value, edits, issue: item?.issue, update, reset: () => put(key) };
}

export function useCreation(kind: Entity, identifier?: string) {
  const { draft } = useAdmin();
  if (identifier === undefined) return undefined;
  return Object.values(draft?.items ?? {}).find((item) => {
    const change = item.change;
    if (!change || change.kind !== kind || change.key) return false;
    const data = change.data as { id?: number; tag?: string; name?: string };
    const identity =
      kind === "client"
        ? change.requestId?.replaceAll("-", "").toLowerCase()
        : String(data.id ?? data.tag ?? data.name);
    return identity === identifier;
  })?.change;
}

export function useOperation() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function run(operation: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await operation();
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return { busy, error, run };
}
