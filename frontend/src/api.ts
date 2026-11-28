export interface InboundFlags {
  critical?: boolean;
  outage?: boolean;
}

interface Inbound extends InboundFlags {
  tag: string;
  label: string;
}

export interface NodeInbound extends Inbound {
  xuiInboundId: number;
  xuiFallbackClientEmail?: string | null;
}

export interface ExternalInbound extends Inbound {
  uri?: string;
}

export interface Node {
  id: number;
  host: string;
  port: number;
  basePath?: string;
  scheme?: "http" | "https";
  label?: string | null;
  xuiFallbackClientEmail?: string | null;
  inbounds: NodeInbound[];
}

export interface Provider {
  name: string;
  updateInterval: number;
  inboundFilter?: string | null;
}

export interface ProviderEntry {
  slug: string;
  label: string;
  updatedAt?: string | null;
}

export interface Client {
  id: string;
  comment?: string;
  telegramId?: string | null;
  subscriptionInbounds?: Record<string, string[]>;
}

export interface Metadata {
  profileTitle?: string | null;
  profileUpdateInterval?: number | null;
  profileWebPageUrl?: string | null;
  subscriptionUserinfo?: string | null;
  supportUrl?: string | null;
  happProviderId?: string | null;
  announce?: string | null;
  routing?: string | null;
  routingEnable?: boolean | null;
}

export interface SubscriptionType extends Metadata {
  label: string;
  inboundTags: string[];
}

export type SubscriptionTypes = Record<string, SubscriptionType>;

export function subscriptionTypeValue<T>(values: Record<string, T> | undefined, typeId: string): T | undefined {
  return values && Object.hasOwn(values, typeId) ? values[typeId] : undefined;
}


export interface Configuration {
  clients: Client[];
  nodes: Node[];
  externalInbounds: ExternalInbound[];
  externalSubscriptions: Provider[];
  subscriptionTypes: SubscriptionTypes;
}

export interface ConfigurationView {
  revision: number;
  config: Configuration;
  effective: Record<string, Record<string, string[]>>;
  links: Record<string, Record<string, string>>;
  resolved: Record<string, ProviderEntry[]>;
  matches: Record<string, ProviderEntry | null>;
}

export interface State extends ConfigurationView {
  application: ApplicationState;
}

export type ChangeKind =
  | "client"
  | "node"
  | "inbound"
  | "provider"
  | "settings"
  | "delete-client"
  | "delete-node"
  | "delete-inbound"
  | "delete-provider"
  | "restore";

export interface Change {
  kind: ChangeKind;
  key?: string;
  nodeId?: number;
  data?: object;
  replacement?: string;
  version?: number;
  clientId?: string;
  requestId?: string;
}

export interface Difference {
  path: string;
  before: string | null;
  after: string | null;
}

export interface Preview {
  revision: number;
  changes: Difference[];
  affected: Array<{ id: string; profiles: string[] }>;
}

export type ApplicationStatus = "not_requested" | "unverified" | "complete" | "partial";

export interface ApplicationRow {
  name: string;
  ok: boolean;
  detail: string;
}

export interface ApplicationState {
  status: ApplicationStatus;
  results: ApplicationRow[];
}

export interface Application {
  revision: number;
  key?: string | null;
  application: ApplicationRow[];
  applicationStatus?: ApplicationStatus;
}

export interface Revision {
  revision: number;
  actor: string;
  description: string;
  createdAt: string;
}

export interface HistoryPageResponse {
  items: Revision[];
  nextBefore: number | null;
}

export interface HistoryDetailResponse {
  changes: Difference[];
  typeLabels?: Record<string, string>;
}

export interface Delivery {
  url: string;
  labels: string[];
  missing: string[];
}

export interface NodeEntry {
  id: number;
  remark: string;
  protocol: string;
}

export interface Session {
  csrfToken: string;
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

export type Request = <T>(
  path: string,
  body?: object,
  signal?: AbortSignal,
) => Promise<T>;

export async function request<T>(
  path: string,
  body?: object,
  csrfToken?: string,
  signal?: AbortSignal,
): Promise<T> {
  const response = await fetch(new URL(`api${path}`, document.baseURI), {
    method: body === undefined ? "GET" : "POST",
    credentials: "same-origin",
    cache: "no-store",
    signal,
    headers: {
      Accept: "application/json",
      ...(body === undefined ? {} : { "Content-Type": "application/json" }),
      ...(csrfToken === undefined || body === undefined
        ? {}
        : { "X-CSRF-Token": csrfToken }),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    const data: { detail?: unknown } = await response.json().catch(() => ({}));
    const defaults: Record<number, string> = {
      401: "Сеанс завершён. Войдите снова.",
      403: "Доступ к операции закрыт.",
      404: "Запись не найдена.",
      409: "Конфигурация изменилась. Загрузите текущую версию и повторите операцию.",
      422: "Проверьте заполнение полей.",
      429: "Слишком много попыток. Повторите позже.",
      503: "Сервис временно недоступен.",
    };
    const localized =
      defaults[response.status] ?? "Не удалось выполнить запрос.";
    const detail = typeof data.detail === "string" ? data.detail : undefined;
    throw new ApiError(
      response.status,
      detail && ![401, 403, 409, 429, 503].includes(response.status)
        ? detail
        : localized,
    );
  }
  return (response.status === 204 ? undefined : await response.json()) as T;
}

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  return "Не удалось связаться с сервером. Проверьте подключение и повторите запрос.";
}

export function formatDate(value: string): string {
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return value;
  return new Intl.DateTimeFormat("ru-RU", {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(date);
}
