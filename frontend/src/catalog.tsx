import { useEffect, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import {
  Alert,
  Badge,
  Button,
  Group,
  NumberInput,
  Paper,
  PasswordInput,
  Select,
  SimpleGrid,
  Stack,
  Switch,
  Table,
  Tabs,
  Text,
  TextInput,
  Textarea,
  Title,
} from "@mantine/core";
import {
  Cable,
  Check,
  ChevronDown,
  CircleAlert,
  ExternalLink,
  History,
  Layers3,
  Pencil,
  Plus,
  Radio,
  RotateCw,
  Search,
  Server,
  Trash2,
} from "lucide-react";
import { Link, useSearchParams } from "react-router-dom";
import { useAdmin, useCreation, useDraftForm, useOperation } from "./admin";
import { errorMessage, formatDate, subscriptionTypeValue } from "./api";
import type {
  Change,
  ChangeKind,
  ConfigurationView,
  ExternalInbound,
  Node,
  NodeEntry,
  NodeInbound,
  Provider,
  ProviderEntry,
} from "./api";
import { changeKey, prepareDraft } from "./draft";
import {
  CodeTag,
  Empty,
  FormActions,
  inboundOptions,
  Notice,
  PageHeading,
  subscriptionTypePath,
} from "./common";

type CatalogSection = "inbounds" | "nodes" | "providers";
type CatalogInbound =
  | { record: NodeInbound; node: Node }
  | { record: ExternalInbound; node?: undefined };

const sections = {
  inbounds: {
    label: "Подключения",
    add: "Добавить подключение",
    icon: Layers3,
  },
  nodes: { label: "Узлы 3x-ui", add: "Добавить узел", icon: Server },
  providers: {
    label: "Внешние источники",
    add: "Добавить источник",
    icon: ExternalLink,
  },
};

function catalogInbounds(state: ConfigurationView): CatalogInbound[] {
  return [
    ...state.config.nodes.flatMap((node) =>
      node.inbounds.map((record) => ({ record, node })),
    ),
    ...state.config.externalInbounds.map((record) => ({ record })),
  ];
}

function providerReference(
  uri?: string,
): { provider: string; query: string } | undefined {
  if (!uri?.startsWith("@")) return undefined;
  const separator = uri.indexOf(":");
  return { provider: uri.slice(1, separator), query: uri.slice(separator + 1) };
}

function nodeName(node: Node): string {
  return node.label || node.host;
}

interface Editing {
  section: CatalogSection;
  key?: string;
  nodeId?: number;
  removing?: boolean;
}

export function CatalogPage() {
  const { state, draft } = useAdmin();
  const [params, setParams] = useSearchParams();
  const [editing, setEditing] = useState<Editing>();
  const [search, setSearch] = useState("");
  const editor = useRef<HTMLDivElement>(null);
  const tab = params.get("tab");
  const section: CatalogSection =
    tab === "nodes" || tab === "providers" ? tab : "inbounds";
  const inbounds = catalogInbounds(state);
  const query = search.trim().toLocaleLowerCase("ru");
  const contains = (...items: string[]) =>
    items.some((value) => value.toLocaleLowerCase("ru").includes(query));
  const resumedRemoval = Object.keys(draft?.items ?? {}).find((key) =>
    key.startsWith(`remove/${section}/`),
  );
  const createPending = draft?.items[`create/${section}`] !== undefined;
  const resumed: Editing | undefined = resumedRemoval
    ? {
        section,
        key: resumedRemoval.slice(`remove/${section}/`.length),
        removing: true,
      }
    : createPending
      ? { section }
      : undefined;
  const selected = editing?.section === section ? editing : resumed;
  const close = () => setEditing(undefined);

  const editorKey = selected
    ? `${section}/${selected.key ?? "new"}/${selected.nodeId ?? ""}/${selected.removing ?? ""}`
    : "";
  const removing = selected?.removing;
  useEffect(() => {
    if (!editorKey) return;
    editor.current?.scrollIntoView({ block: "nearest" });
    if (removing) editor.current?.focus({ preventScroll: true });
  }, [editorKey, removing]);

  function switchSection(value: string | null) {
    setSearch("");
    close();
    setParams(value === "inbounds" || value === null ? {} : { tab: value });
  }

  function edit(value: Editing) {
    if (section !== value.section) switchSection(value.section);
    setEditing(value);
  }

  return (
    <>
      <PageHeading
        title="Каталог подключений"
        actions={
          <Button
            leftSection={<Plus size={17} />}
            onClick={() => edit({ section })}
          >
            {sections[section].add}
          </Button>
        }
      />
      <Tabs value={section} onChange={switchSection} className="catalog-tabs">
        <Tabs.List>
          {Object.entries(sections).map(([value, { label, icon: Icon }]) => (
            <Tabs.Tab
              value={value}
              key={value}
              leftSection={<Icon size={16} />}
            >
              {label}
            </Tabs.Tab>
          ))}
        </Tabs.List>
        {selected && (
          <Paper
            withBorder
            p="md"
            my="md"
            ref={editor}
            tabIndex={-1}
            className="catalog-editor"
            key={editorKey}
          >
            {selected.removing && selected.key !== undefined ? (
              <RemoveCatalog
                section={section}
                itemKey={selected.key}
                close={close}
              />
            ) : (
              <>
                {section === "inbounds" && (
                  <InboundForm
                    inbound={inbounds.find(
                      ({ record }) => record.tag === selected.key,
                    )}
                    nodeId={selected.nodeId}
                    close={close}
                  />
                )}
                {section === "nodes" && (
                  <NodeForm
                    node={state.config.nodes.find(
                      (node) => String(node.id) === selected.key,
                    )}
                    close={close}
                  />
                )}
                {section === "providers" && (
                  <ProviderForm
                    provider={state.config.externalSubscriptions.find(
                      (provider) => provider.name === selected.key,
                    )}
                    close={close}
                  />
                )}
              </>
            )}
          </Paper>
        )}
        <TextInput
          className="search-input"
          my="md"
          type="search"
          aria-label={`Поиск в разделе «${sections[section].label}»`}
          placeholder="Найти в каталоге"
          leftSection={<Search size={17} />}
          value={search}
          onChange={(event) => setSearch(event.currentTarget.value)}
        />
        <Tabs.Panel value="inbounds">
          <CatalogList empty="Подключения не найдены">
            {inbounds
              .filter(({ node, record }) =>
                contains(record.tag, record.label, node ? nodeName(node) : ""),
              )
              .map((inbound) => (
                <InboundRow
                  key={inbound.record.tag}
                  value={inbound}
                  edit={() => edit({ section, key: inbound.record.tag })}
                  remove={() =>
                    edit({ section, key: inbound.record.tag, removing: true })
                  }
                />
              ))}
          </CatalogList>
        </Tabs.Panel>
        <Tabs.Panel value="nodes">
          <CatalogList empty="Узлы не найдены">
            {state.config.nodes
              .filter((node) => contains(node.host, node.label ?? ""))
              .map((node) => (
                <CatalogRow
                  key={node.id}
                  symbol={<Server size={18} />}
                  title={nodeName(node)}
                  description={
                    <Group gap={6}>
                      <CodeTag>
                        {node.host}:{node.port}
                      </CodeTag>
                      <Text size="xs" c="dimmed">
                        Подключений: {node.inbounds.length}
                      </Text>
                    </Group>
                  }
                  actions={
                    <>
                      <Button
                        size="compact-xs"
                        variant="subtle"
                        onClick={() =>
                          edit({ section: "inbounds", nodeId: node.id })
                        }
                      >
                        Добавить подключение
                      </Button>
                      <CatalogActions
                        edit={() => edit({ section, key: String(node.id) })}
                        remove={() =>
                          edit({
                            section,
                            key: String(node.id),
                            removing: true,
                          })
                        }
                      />
                    </>
                  }
                />
              ))}
          </CatalogList>
        </Tabs.Panel>
        <Tabs.Panel value="providers">
          <CatalogList empty="Источники не найдены">
            {state.config.externalSubscriptions
              .filter((provider) => contains(provider.name))
              .map((provider) => (
                <ProviderRow
                  key={provider.name}
                  provider={provider}
                  edit={() => edit({ section, key: provider.name })}
                  remove={() =>
                    edit({ section, key: provider.name, removing: true })
                  }
                />
              ))}
          </CatalogList>
        </Tabs.Panel>
      </Tabs>
    </>
  );
}

function CatalogList({
  children,
  empty,
}: {
  children: ReactNode[];
  empty: string;
}) {
  return (
    <Paper className="catalog-list" withBorder>
      {children.length ? children : <Empty title={empty} />}
    </Paper>
  );
}

function CatalogRow({
  title,
  description,
  symbol,
  actions,
}: {
  title: string;
  description: ReactNode;
  symbol: ReactNode;
  actions: ReactNode;
}) {
  return (
    <div className="catalog-row">
      <div className="catalog-main">
        <span className="catalog-symbol" aria-hidden="true">
          {symbol}
        </span>
        <Stack gap={5} className="catalog-content">
          <Text fw={650} className="break-anywhere">
            {title}
          </Text>
          {description}
        </Stack>
      </div>
      <Group gap={5} className="catalog-actions">
        {actions}
      </Group>
    </div>
  );
}

function CatalogActions({
  edit,
  remove,
}: {
  edit: () => void;
  remove: () => void;
}) {
  return (
    <>
      <Button
        size="compact-xs"
        variant="subtle"
        color="gray"
        leftSection={<Pencil size={13} />}
        onClick={edit}
      >
        Изменить
      </Button>
      <Button
        size="compact-xs"
        variant="subtle"
        color="red"
        leftSection={<Trash2 size={13} />}
        onClick={remove}
      >
        Удалить
      </Button>
    </>
  );
}

function ProviderRow({
  provider,
  edit,
  remove,
}: {
  provider: Provider;
  edit: () => void;
  remove: () => void;
}) {
  const { state, live, refreshProvider } = useAdmin();
  const operation = useOperation();
  const entries = state.resolved[provider.name] ?? [];
  const updated = entries[0]?.updatedAt;
  return (
    <div>
      <CatalogRow
        title={provider.name}
        symbol={<ExternalLink size={18} />}
        description={
          <Group gap={7}>
            <Text size="xs" c="dimmed">
              Записей: {entries.length}
            </Text>
            <Text c="dimmed" size="xs">
              Обновление каждые {provider.updateInterval} мин
            </Text>
            {updated && (
              <Text c="dimmed" size="xs">
                Обновлено {formatDate(updated)}
              </Text>
            )}
          </Group>
        }
        actions={
          <>
            <Button
              size="compact-xs"
              variant="subtle"
              leftSection={<RotateCw size={13} />}
              loading={operation.busy}
              disabled={
                !live.config.externalSubscriptions.some(
                  (item) => item.name === provider.name,
                )
              }
              onClick={() =>
                void operation.run(() => refreshProvider(provider.name))
              }
            >
              Обновить источник
            </Button>
            <CatalogActions edit={edit} remove={remove} />
          </>
        }
      />
      {operation.error && (
        <div className="catalog-expanded">
          <Notice>{operation.error}</Notice>
        </div>
      )}
    </div>
  );
}

function InboundRow({
  value,
  edit,
  remove,
}: {
  value: CatalogInbound;
  edit: () => void;
  remove: () => void;
}) {
  const { state } = useAdmin();
  const { record, node } = value;
  const [expanded, setExpanded] = useState(false);
  const provider =
    !node && "uri" in record ? providerReference(record.uri) : undefined;
  const match = state.matches[record.tag];
  const source = node
    ? `3x-ui · ${nodeName(node)}`
    : provider
      ? `Источник · ${provider.provider}`
      : "Статическая ссылка";

  return (
    <div>
      <CatalogRow
        title={record.label}
        symbol={<Cable size={18} />}
        description={
          <Stack gap={5}>
            <Group gap={7}>
              <CodeTag>{record.tag}</CodeTag>
              <Text size="xs" c="dimmed" className="break-anywhere">
                {source}
              </Text>
              {record.critical && (
                <Badge color="orange" variant="light">
                  Критичный
                </Badge>
              )}
              {record.outage && (
                <Badge color="red" variant="light">
                  Объявлен недоступным
                </Badge>
              )}
            </Group>
            {provider && (
              <Text size="xs" c={match ? "dimmed" : "orange.9"}>
                {match
                  ? `Совпадение: ${match.label}`
                  : "В сохранённом списке совпадений нет"}
              </Text>
            )}
          </Stack>
        }
        actions={
          <>
            <Button
              size="compact-xs"
              variant="subtle"
              color="gray"
              rightSection={<ChevronDown size={13} />}
              aria-expanded={expanded}
              onClick={() => setExpanded((value) => !value)}
            >
              Кто использует
            </Button>
            <Button
              component={Link}
              to={`/history?tag=${encodeURIComponent(record.tag)}`}
              size="compact-xs"
              variant="subtle"
              color="gray"
              leftSection={<History size={13} />}
            >
              История подключения
            </Button>
            <CatalogActions edit={edit} remove={remove} />
          </>
        }
      />
      {expanded && (
        <div className="catalog-expanded">
          <Assignments tags={[record.tag]} />
        </div>
      )}
    </div>
  );
}

function Assignments({ tags }: { tags: string[] }) {
  const { state } = useAdmin();
  const { clients, subscriptionTypes } = state.config;
  const contains = (assigned: string[]) =>
    tags.some((tag) => assigned.includes(tag));
  const defaults = Object.entries(subscriptionTypes).filter(([, type]) =>
    contains(type.inboundTags),
  );
  const consumers = clients.flatMap((client) => {
    const typeIds = Object.entries(state.effective[client.id] ?? {})
      .filter(([, assigned]) => contains(assigned))
      .map(([typeId]) => typeId);
    return typeIds.length ? [{ client, typeIds }] : [];
  });
  return (
    <Stack gap={8}>
      {defaults.length > 0 && (
        <Group gap={8}>
          <Text size="sm" fw={600}>
            Подключения по умолчанию
          </Text>
          {defaults.map(([typeId, type]) => (
            <Badge key={typeId} variant="light">
              {type.label}
            </Badge>
          ))}
        </Group>
      )}
      {consumers.length === 0 ? (
        <Text c="dimmed" size="sm">
          В подписках клиентов не используется.
        </Text>
      ) : (
        <Table verticalSpacing={5} withRowBorders={false}>
          <Table.Tbody>
            {consumers.map(({ client: { id, comment }, typeIds }) => (
              <Table.Tr key={id}>
                <Table.Td>
                  <Link
                    to={subscriptionTypePath(
                      `/clients/${encodeURIComponent(id)}`,
                      typeIds[0],
                    )}
                    className="consumer-link"
                  >
                    {comment || id}
                  </Link>
                </Table.Td>
                <Table.Td>
                  <Group gap={5}>
                    {typeIds.map((typeId) => (
                      <Badge key={typeId} color="gray" variant="light">
                        {subscriptionTypeValue(subscriptionTypes, typeId)?.label ?? typeId}
                      </Badge>
                    ))}
                  </Group>
                </Table.Td>
              </Table.Tr>
            ))}
          </Table.Tbody>
        </Table>
      )}
    </Stack>
  );
}

function RemoveCatalog({
  section,
  itemKey,
  close,
}: {
  section: CatalogSection;
  itemKey: string;
  close: () => void;
}) {
  const { state, stage } = useAdmin();
  const removal = useDraftForm(
    `remove/${section}/${itemKey}`,
    { replacement: null as string | null },
    () => ({ issue: "Завершите подготовку удаления в каталоге." }),
  );
  const { replacement } = removal.value;
  const inbounds = catalogInbounds(state);
  const affected = inbounds.filter(({ record, node }) => {
    if (section === "inbounds") return record.tag === itemKey;
    if (section === "nodes") return String(node?.id) === itemKey;
    return (
      !node &&
      "uri" in record &&
      providerReference(record.uri)?.provider === itemKey
    );
  });
  const tags = affected.map(({ record }) => record.tag);
  const kind: ChangeKind =
    section === "inbounds"
      ? "delete-inbound"
      : section === "nodes"
        ? "delete-node"
        : "delete-provider";
  const name =
    section === "inbounds"
      ? affected[0]?.record.label
      : section === "nodes"
        ? state.config.nodes.find((node) => String(node.id) === itemKey)?.host
        : itemKey;
  const title = `Удалить ${section === "inbounds" ? "подключение" : section === "nodes" ? "узел" : "источник"} «${name ?? itemKey}»?`;
  const replacements = inboundOptions(state.config).filter(
    (option) => !tags.includes(option.value),
  );

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        stage({ kind, key: itemKey, replacement: replacement ?? undefined });
        removal.reset();
        close();
      }}
    >
      <Stack gap="md">
        <Title order={2} size="h4">
          {title}
        </Title>
        {tags.length > 0 && (
          <>
            <Group gap={6}>
              {affected.map(({ record }) => (
                <CodeTag key={record.tag}>
                  {record.label} · {record.tag}
                </CodeTag>
              ))}
            </Group>
            <Assignments tags={tags} />
            <Select
              label="Замена в подписках"
              placeholder="Удалить из подписок без замены"
              value={replacement}
              onChange={(value) => removal.update({ replacement: value })}
              data={replacements}
              clearable
              searchable
              nothingFoundMessage="Подключения не найдены"
              data-autofocus
            />
          </>
        )}
        <FormActions
          cancel={() => {
            removal.reset();
            close();
          }}
          text="Добавить удаление в черновик"
        />
      </Stack>
    </form>
  );
}

function useDiscovery<T>(
  path: string,
  currentBody: { key?: string; data?: object; query?: string },
) {
  const { request, draft } = useAdmin();
  const [feedback, setFeedback] = useState<{
    body: string;
    key?: string;
    value?: T;
    error?: string;
  }>();
  const body = JSON.stringify(currentBody);
  const [busy, setBusy] = useState(false);

  async function run() {
    if (busy) return;
    setBusy(true);
    setFeedback(undefined);
    try {
      const envelope = draft && prepareDraft(draft);
      const value = await request<T>(path, {
        ...currentBody,
        draft: envelope?.changes.length ? envelope : undefined,
      });
      setFeedback({ body, key: currentBody.key, value });
    } catch (failure) {
      setFeedback({ body, key: currentBody.key, error: errorMessage(failure) });
    } finally {
      setBusy(false);
    }
  }

  return {
    value: feedback?.body === body ? feedback.value : undefined,
    cached: feedback?.key === currentBody.key ? feedback?.value : undefined,
    error: feedback?.body === body ? feedback.error : undefined,
    busy,
    run,
  };
}

function useCatalogForm<T extends object>(
  kind: "node" | "inbound" | "provider",
  key: string | undefined,
  initial: T,
  asData: (values: T, edits: Partial<T>) => object | undefined,
) {
  const { stage } = useAdmin();
  const creation = useCreation(kind, key);
  const nouns = {
    node: ["nodes", "узел"],
    inbound: ["inbounds", "подключение"],
    provider: ["providers", "источник"],
  };
  const [section, noun] = nouns[kind];
  const formKey = key
    ? changeKey(creation ?? { kind, key })
    : `create/${section}`;

  function build(values: T, edits: Partial<T>): Change | undefined {
    const data = asData(values, edits);
    if (!data) return undefined;
    const patch = Object.fromEntries(
      Object.entries(data).filter(([, value]) => value !== undefined),
    );
    if (!creation) return { kind, key, data: patch };
    const next = { ...creation.data, ...patch };
    if (kind === "inbound" && next.nodeId != null) delete next.uri;
    if (kind === "inbound" && next.nodeId == null) {
      delete next.xuiInboundId;
      delete next.xuiFallbackClientEmail;
    }
    return { ...creation, data: next };
  }

  const form = useDraftForm(formKey, initial, (values, edits) => {
    if (!key) return { issue: `Добавьте ${noun} в черновик.` };
    const change = build(values, edits);
    if (!change)
      return {
        change: creation,
        issue: `Заполните обязательные поля для записи «${key}».`,
      };
    return Object.keys(change.data ?? {}).length ? { change } : {};
  });

  function submit(event: FormEvent<HTMLFormElement>, close: () => void) {
    event.preventDefault();
    if (!key) {
      const change = build(form.value, form.edits);
      if (!change) return;
      stage(change);
      form.reset();
    }
    close();
  }

  return {
    ...form,
    submit,
    valid: asData(form.value, form.edits) !== undefined,
  };
}

function CatalogFormActions({
  editing,
  valid,
  cancel,
}: {
  editing: boolean;
  valid: boolean;
  cancel: () => void;
}) {
  if (!editing)
    return (
      <FormActions
        cancel={cancel}
        disabled={!valid}
        text="Добавить в черновик"
      />
    );
  return (
    <Group justify="end">
      <Button variant="default" onClick={cancel}>
        Готово
      </Button>
    </Group>
  );
}

function NodeForm({ node, close }: { node?: Node; close: () => void }) {
  const { state, live } = useAdmin();
  const nextId =
    Math.max(
      0,
      ...live.config.nodes.map((item) => item.id),
      ...state.config.nodes.map((item) => item.id),
    ) + 1;
  const key = node && String(node.id);
  const initial = {
    host: node?.host ?? "",
    port: (node?.port ?? 443) as number | string,
    path: node?.basePath ?? "/",
    scheme: node?.scheme ?? "https",
    label: node?.label ?? "",
    token: "",
    fallback: node?.xuiFallbackClientEmail ?? "",
  };

  function asData(
    {
      host,
      port,
      path,
      scheme,
      label,
      token,
      fallback,
    }: typeof initial,
    edits: Partial<typeof initial>,
  ) {
    if (
      !host.trim() ||
      typeof port !== "number" ||
      port < 1 ||
      port > 65535 ||
      (!token.trim() && !node)
    )
      return undefined;
    return {
      id: node ? undefined : nextId,
      host: !node || edits.host !== undefined ? host.trim() : undefined,
      port: !node || edits.port !== undefined ? port : undefined,
      basePath: edits.path !== undefined ? path : undefined,
      scheme: edits.scheme !== undefined ? scheme : undefined,
      label: edits.label !== undefined ? label || null : undefined,
      apiToken: token.trim() || undefined,
      xuiFallbackClientEmail:
        edits.fallback !== undefined ? fallback || null : undefined,
    };
  }

  const form = useCatalogForm("node", key, initial, asData);
  const { host, port, path, scheme, label, token, fallback } =
    form.value;
  const discovery = useDiscovery<{ inbounds: NodeEntry[] }>("/discover/node", {
    key,
    data: asData(form.value, form.edits),
  });
  const discovered = discovery.value?.inbounds;

  return (
    <form onSubmit={(event) => form.submit(event, close)}>
      <Stack gap="md">
        <Title order={2} size="h4">
          {node ? `Узел «${nodeName(node)}»` : "Новый узел"}
        </Title>
        <SimpleGrid cols={{ base: 1, md: 2 }}>
          <TextInput
            label="Хост"
            placeholder="vpn.example.org"
            value={host}
            onChange={(event) =>
              form.update({ host: event.currentTarget.value })
            }
            required
            autoFocus
          />
          <TextInput
            label="Название"
            value={label}
            onChange={(event) =>
              form.update({ label: event.currentTarget.value })
            }
          />
          <Select
            label="Схема подключения"
            data={["https", "http"]}
            value={scheme}
            onChange={(value) =>
              form.update({ scheme: value === "http" ? "http" : "https" })
            }
            allowDeselect={false}
          />
          <NumberInput
            label="Порт"
            min={1}
            max={65535}
            value={port}
            onChange={(value) => form.update({ port: value })}
            allowDecimal={false}
            required
          />
          <TextInput
            label="Путь к панели"
            value={path}
            onChange={(event) =>
              form.update({ path: event.currentTarget.value })
            }
          />
          <PasswordInput
            label="Токен API 3x-ui"
            value={token}
            onChange={(event) =>
              form.update({ token: event.currentTarget.value })
            }
            required={!node}
            autoComplete="off"
            description={
              node ? "Пустое поле сохраняет текущий токен." : undefined
            }
            visibilityToggleButtonProps={{
              "aria-label": "Показать или скрыть токен",
            }}
          />
          <TextInput
            label="Резервный клиент 3x-ui"
            value={fallback}
            onChange={(event) =>
              form.update({ fallback: event.currentTarget.value })
            }
          />
        </SimpleGrid>
        <Group>
          <Button
            variant="default"
            leftSection={<Radio size={16} />}
            disabled={!form.valid}
            loading={discovery.busy}
            onClick={() => void discovery.run()}
          >
            Проверить подключение
          </Button>
        </Group>
        {discovery.error && <Notice>{discovery.error}</Notice>}
        {discovered && (
          <Alert
            color="ink"
            icon={<Check size={17} />}
            title="Подключение работает"
            role="status"
          >
            Inbounds в 3x-ui: {discovered.length}
          </Alert>
        )}
        <CatalogFormActions
          editing={!!node}
          valid={form.valid}
          cancel={() => {
            if (!node) form.reset();
            close();
          }}
        />
      </Stack>
    </form>
  );
}

interface ProviderDiscovery {
  entries: ProviderEntry[];
  match?: ProviderEntry | null;
}

function ProviderForm({
  provider,
  close,
}: {
  provider?: Provider;
  close: () => void;
}) {
  const { state } = useAdmin();
  const key = provider?.name;
  const occupied = (name: string) =>
    !provider &&
    state.config.externalSubscriptions.some(
      (item) => item.name === name.trim(),
    );
  const initial = {
    name: provider?.name ?? "",
    url: "",
    interval: (provider?.updateInterval ?? 60) as number | string,
    filter: provider?.inboundFilter ?? "",
  };

  function asData(
    { name, url, interval, filter }: typeof initial,
    edits: Partial<typeof initial>,
  ) {
    if (
      !name.trim() ||
      occupied(name) ||
      typeof interval !== "number" ||
      interval < 1 ||
      (!url.trim() && !provider)
    )
      return undefined;
    return {
      name: provider ? undefined : name.trim(),
      url: url.trim() || undefined,
      updateInterval:
        !provider || edits.interval !== undefined ? interval : undefined,
      inboundFilter: edits.filter !== undefined ? filter || null : undefined,
    };
  }

  const form = useCatalogForm("provider", key, initial, asData);
  const { name, url, interval, filter } = form.value;
  const discovery = useDiscovery<ProviderDiscovery>("/discover/provider", {
    key,
    data: asData(form.value, form.edits),
  });
  const discovered = discovery.value?.entries;

  return (
    <form onSubmit={(event) => form.submit(event, close)}>
      <Stack gap="md">
        <Title order={2} size="h4">
          {provider ? `Источник «${name}»` : "Новый источник"}
        </Title>
        <SimpleGrid cols={{ base: 1, md: 2 }}>
          <TextInput
            label="Имя источника"
            error={occupied(name) ? "Имя уже используется." : undefined}
            value={name}
            onChange={(event) =>
              form.update({ name: event.currentTarget.value })
            }
            required
            readOnly={!!provider}
            autoFocus
          />
          <NumberInput
            label="Интервал обновления, мин"
            min={1}
            value={interval}
            onChange={(value) => form.update({ interval: value })}
            allowDecimal={false}
            required
          />
          <PasswordInput
            label="URL подписки провайдера"
            value={url}
            onChange={(event) =>
              form.update({ url: event.currentTarget.value })
            }
            required={!provider}
            autoComplete="off"
            description={
              provider ? "Пустое поле сохраняет текущий URL." : undefined
            }
            visibilityToggleButtonProps={{
              "aria-label": "Показать или скрыть URL",
            }}
          />
          <TextInput
            label="Фильтр (regex)"
            placeholder="Например, Finland|Sweden"
            value={filter}
            onChange={(event) =>
              form.update({ filter: event.currentTarget.value })
            }
            description="Применяется к названиям записей."
          />
        </SimpleGrid>
        <Group>
          <Button
            variant="default"
            leftSection={<Radio size={16} />}
            disabled={!form.valid}
            loading={discovery.busy}
            onClick={() => void discovery.run()}
          >
            Загрузить записи
          </Button>
        </Group>
        {discovery.error && <Notice>{discovery.error}</Notice>}
        {discovered && <ProviderEntries entries={discovered} />}
        <CatalogFormActions
          editing={!!provider}
          valid={form.valid}
          cancel={() => {
            if (!provider) form.reset();
            close();
          }}
        />
      </Stack>
    </form>
  );
}

function ProviderEntries({ entries }: { entries: ProviderEntry[] }) {
  return (
    <Alert
      color={entries.length ? "ink" : "orange"}
      icon={entries.length ? <Check size={17} /> : <CircleAlert size={17} />}
      title={
        entries.length
          ? `Записей по фильтру: ${entries.length}`
          : "Фильтр не нашёл записей"
      }
      role="status"
    >
      {entries.length > 0 && (
        <ul
          className="provider-preview"
          aria-label="Записи источника"
          tabIndex={0}
        >
          {entries.map((entry) => (
            <li key={entry.slug}>
              {entry.label} <CodeTag>{entry.slug}</CodeTag>
            </li>
          ))}
        </ul>
      )}
    </Alert>
  );
}

function InboundForm({
  inbound,
  nodeId: initialNodeId,
  close,
}: {
  inbound?: CatalogInbound;
  nodeId?: number;
  close: () => void;
}) {
  const { state } = useAdmin();
  const existing = inbound?.record;
  const origin = inbound?.node;
  const reference =
    existing && "uri" in existing ? providerReference(existing.uri) : undefined;
  const initialType =
    origin || !existing ? "node" : reference ? "provider" : "static";
  const initialEntry =
    existing && "xuiInboundId" in existing ? existing.xuiInboundId : undefined;
  const catalog = catalogInbounds(state);
  const duplicateTag = (tag: string) =>
    !existing && catalog.some(({ record }) => record.tag === tag.trim());
  const duplicateLabel = (label: string) =>
    catalog.some(
      ({ record }) =>
        record.tag !== existing?.tag && record.label === label.trim(),
    );
  const initial = {
    type: initialType as string,
    tag: existing?.tag ?? "",
    label: existing?.label ?? "",
    nodeId: String(origin?.id ?? initialNodeId ?? ""),
    entryId: initialEntry ? String(initialEntry) : "",
    fallback:
      existing && "xuiFallbackClientEmail" in existing
        ? (existing.xuiFallbackClientEmail ?? "")
        : "",
    uri: "",
    critical: existing?.critical ?? false,
    outage: existing?.outage ?? false,
    provider: reference?.provider ?? "",
    selection: reference?.query.startsWith("~") ? "rule" : "entry",
    slug: reference?.query.startsWith("~") ? "" : (reference?.query ?? ""),
    rule: reference?.query.startsWith("~") ? reference.query.slice(1) : "",
  };

  function asData(values: typeof initial, edits: Partial<typeof initial>) {
    const {
      type,
      tag,
      label,
      nodeId,
      entryId,
      fallback,
      uri,
      critical,
      outage,
      provider,
    } = values;
    const query = referenceQuery(values);
    const fixedStatic =
      !!existing && initialType === "static" && type === "static";
    const validSource =
      type === "node"
        ? nodeId && entryId
        : type === "provider"
          ? provider && query
          : uri.trim() || fixedStatic;
    if (
      !validSource ||
      !tag.trim() ||
      !label.trim() ||
      duplicateTag(tag) ||
      duplicateLabel(label)
    )
      return undefined;
    const sourceEdited =
      !existing || edits.type !== undefined || edits.nodeId !== undefined;
    const providerEdited =
      sourceEdited ||
      edits.provider !== undefined ||
      edits.selection !== undefined ||
      edits.slug !== undefined ||
      edits.rule !== undefined;
    const providerUri = `@${provider}:${query}`;
    return {
      tag: existing ? undefined : tag.trim(),
      label: !existing || edits.label !== undefined ? label.trim() : undefined,
      critical: edits.critical !== undefined ? critical : undefined,
      outage: edits.outage !== undefined ? outage : undefined,
      nodeId: sourceEdited
        ? type === "node"
          ? Number(nodeId)
          : null
        : undefined,
      xuiInboundId:
        type === "node" && (sourceEdited || edits.entryId !== undefined)
          ? Number(entryId)
          : undefined,
      xuiFallbackClientEmail:
        type === "node" && (sourceEdited || edits.fallback !== undefined)
          ? fallback || null
          : undefined,
      uri:
        type === "provider" && providerEdited
          ? providerUri
          : type === "static"
            ? uri.trim() || undefined
            : undefined,
    };
  }

  const form = useCatalogForm("inbound", existing?.tag, initial, asData);
  const {
    type,
    tag,
    label,
    nodeId,
    entryId,
    fallback,
    uri,
    critical,
    outage,
    provider,
    selection,
    slug,
    rule,
  } = form.value;
  const query = referenceQuery(form.value);
  const nodeDiscovery = useDiscovery<{ inbounds: NodeEntry[] }>(
    "/discover/node",
    { key: nodeId },
  );
  const providerDiscovery = useDiscovery<ProviderDiscovery>(
    "/discover/provider",
    { key: provider, query: query || undefined },
  );
  const nodeEntries = nodeDiscovery.value?.inbounds ?? [];
  const providerPreview = providerDiscovery.value;
  const cachedProviderEntries =
    providerDiscovery.cached?.entries ?? state.resolved[provider] ?? [];
  const providerEntries = cachedProviderEntries.map((entry) => ({
    value: entry.slug,
    label: `${entry.label} · ${entry.slug}`,
  }));
  if (slug && !providerEntries.some((option) => option.value === slug))
    providerEntries.push({ value: slug, label: slug });
  const nodeOptions = nodeEntries.map((entry) => ({
    value: String(entry.id),
    label: `${entry.remark || "Без названия"} · ${entry.protocol} · #${entry.id}`,
  }));
  if (entryId && !nodeOptions.some((entry) => entry.value === entryId))
    nodeOptions.push({ value: entryId, label: `Inbound #${entryId}` });
  const nameField =
    type === "provider"
      ? {
          label: "Название в подписке",
          description:
            "Название у провайдера используется для поиска. Клиент увидит введённое здесь название. У vpn:// название встроено в профиль.",
        }
      : type === "static"
        ? {
            label: "Название в каталоге",
            description:
              "Если в ссылке уже есть подпись, она сохранится. Иначе клиент увидит название из каталога. Ссылки vpn:// передаются без изменений.",
          }
        : { label: "Название" };
  const fixedStatic =
    !!existing && initialType === "static" && type === "static";
  const match = providerPreview
    ? providerPreview.match
    : reference?.provider === provider && reference.query === query
      ? state.matches[tag]
      : undefined;
  const fetching = providerDiscovery.busy || nodeDiscovery.busy;

  return (
    <form onSubmit={(event) => form.submit(event, close)}>
      <Stack gap="md">
        <Title order={2} size="h4">
          {existing ? `Подключение «${existing.label}»` : "Новое подключение"}
        </Title>
        <SimpleGrid cols={{ base: 1, md: 2 }}>
          <TextInput
            {...nameField}
            error={
              duplicateLabel(label) ? "Название уже используется." : undefined
            }
            value={label}
            onChange={(event) =>
              form.update({ label: event.currentTarget.value })
            }
            required
            autoFocus
          />
          <TextInput
            label="Тег"
            error={duplicateTag(tag) ? "Тег уже используется." : undefined}
            value={tag}
            onChange={(event) =>
              form.update({ tag: event.currentTarget.value })
            }
            required
            readOnly={!!existing}
          />
        </SimpleGrid>
        <Select
          label="Источник подключения"
          value={type}
          allowDeselect={false}
          onChange={(value) => form.update({ type: value ?? initialType })}
          data={[
            { value: "node", label: "Узел 3x-ui" },
            { value: "static", label: "Статическая ссылка" },
            { value: "provider", label: "Внешний источник" },
          ]}
        />
        {type === "node" && (
          <>
            <SimpleGrid cols={{ base: 1, md: 2 }}>
              <Select
                label="Узел 3x-ui"
                value={nodeId || null}
                searchable
                data={state.config.nodes.map((node) => ({
                  value: String(node.id),
                  label: nodeName(node),
                }))}
                nothingFoundMessage="Узлы не найдены"
                onChange={(value) =>
                  form.update({ nodeId: value ?? "", entryId: "" })
                }
                required
              />
              <Select
                label="Inbound 3x-ui"
                value={entryId || null}
                searchable
                data={nodeOptions}
                onChange={(value) => form.update({ entryId: value ?? "" })}
                disabled={!nodeId}
                placeholder="Выберите inbound"
                nothingFoundMessage="Сначала загрузите inbounds"
                required
              />
            </SimpleGrid>
            <TextInput
              label="Резервный клиент для этого inbound"
              value={fallback}
              onChange={(event) =>
                form.update({ fallback: event.currentTarget.value })
              }
            />
            <Group>
              <Button
                variant="default"
                leftSection={<Radio size={16} />}
                disabled={!nodeId}
                loading={nodeDiscovery.busy}
                onClick={() => void nodeDiscovery.run()}
              >
                Загрузить inbounds
              </Button>
            </Group>
            {nodeDiscovery.error && <Notice>{nodeDiscovery.error}</Notice>}
            {nodeDiscovery.value && nodeEntries.length === 0 && (
              <Alert color="orange" role="status">
                Узел не вернул inbounds.
              </Alert>
            )}
          </>
        )}
        {type === "static" && (
          <Textarea
            label="Ссылка подключения"
            placeholder="vless://…"
            value={uri}
            onChange={(event) =>
              form.update({ uri: event.currentTarget.value })
            }
            required={!fixedStatic}
            description={
              fixedStatic ? "Пустое поле сохраняет текущую ссылку." : undefined
            }
            autoComplete="off"
            minRows={2}
          />
        )}
        {type === "provider" && (
          <>
            <SimpleGrid cols={{ base: 1, md: 2 }}>
              <Select
                label="Внешний источник"
                value={provider || null}
                data={state.config.externalSubscriptions.map(
                  (item) => item.name,
                )}
                onChange={(value) =>
                  form.update({ provider: value ?? "", slug: "" })
                }
                required
                searchable
                nothingFoundMessage="Источники не найдены"
              />
              <Select
                label="Способ выбора"
                value={selection}
                onChange={(value) =>
                  form.update({ selection: value ?? "entry" })
                }
                allowDeselect={false}
                data={[
                  { value: "entry", label: "Конкретная запись" },
                  { value: "rule", label: "Первое совпадение по правилу" },
                ]}
              />
            </SimpleGrid>
            {selection === "entry" ? (
              <Select
                label="Запись источника"
                value={slug || null}
                onChange={(value) => form.update({ slug: value ?? "" })}
                data={providerEntries}
                searchable
                disabled={!provider}
                nothingFoundMessage="Загрузите записи источника"
                required
              />
            ) : (
              <TextInput
                label="Правило выбора (regex)"
                value={rule}
                onChange={(event) =>
                  form.update({ rule: event.currentTarget.value })
                }
                placeholder="Например, finland"
                description="Проверяется по идентификатору записи."
                required
              />
            )}
            <Group>
              <Button
                variant="default"
                leftSection={<Radio size={16} />}
                disabled={!provider}
                loading={providerDiscovery.busy}
                onClick={() => void providerDiscovery.run()}
              >
                {query ? "Проверить совпадение" : "Загрузить записи"}
              </Button>
            </Group>
            {providerDiscovery.error && (
              <Notice>{providerDiscovery.error}</Notice>
            )}
            {query && match && (
              <Alert
                color="ink"
                icon={<Check size={17} />}
                role="status"
                title="Найдена запись"
              >
                {match.label} <CodeTag>{match.slug}</CodeTag>
              </Alert>
            )}
            {query && match === null && (
              <Alert
                color="orange"
                icon={<CircleAlert size={17} />}
                role="status"
              >
                Нет совпадения. Ссылка не попадёт в подписку, пока запись не
                появится у провайдера.
              </Alert>
            )}
            {!query && providerPreview && (
              <ProviderEntries entries={providerPreview.entries} />
            )}
          </>
        )}
        <Group gap="lg">
          <Switch
            label="Критичное подключение"
            checked={critical}
            onChange={(event) =>
              form.update({ critical: event.currentTarget.checked })
            }
          />
          <Switch
            label="Объявить недоступным"
            checked={outage}
            onChange={(event) =>
              form.update({ outage: event.currentTarget.checked })
            }
          />
        </Group>
        <CatalogFormActions
          editing={!!existing}
          valid={form.valid && !fetching}
          cancel={() => {
            if (!existing) form.reset();
            close();
          }}
        />
      </Stack>
    </form>
  );
}

function referenceQuery({
  selection,
  rule,
  slug,
}: {
  selection: string;
  rule: string;
  slug: string;
}) {
  return selection === "entry" ? slug : rule.trim() ? `~${rule.trim()}` : "";
}
