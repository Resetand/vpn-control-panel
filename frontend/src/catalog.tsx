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
  ThemeIcon,
  Title,
} from "@mantine/core";
import {
  Check,
  ChevronDown,
  CircleAlert,
  Layers3,
  Link2,
  Pencil,
  Plus,
  Radio,
  Rss,
  RotateCw,
  Search,
  Server,
  Trash2,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { Link, useSearchParams } from "react-router-dom";
import { useAdmin, useCreation, useDraftForm, useOperation } from "./admin";
import { errorMessage, formatDate, profileValue } from "./api";
import type {
  EntityChange,
  EntityData,
  ConfigurationView,
  ExternalInbound,
  Node,
  NodeEntry,
  NodeInbound,
  Provider,
  ProviderEntry,
  SelectorKind,
} from "./api";
import { entityChangeKey, prepareDraft } from "./draft";
import { HistoryLink } from "./history";
import {
  clientName,
  CodeTag,
  Empty,
  FormActions,
  inboundOptions,
  nodeName,
  Notice,
  PageHeading,
  subscriptionProfilePath,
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
    icon: Rss,
  },
};

const sourcePalette = ["blue", "teal", "grape", "orange", "indigo", "lime", "pink", "cyan"];

function catalogSourceColors(config: ConfigurationView["config"]) {
  const colors = new Map<string, string>();
  const used = new Set<string>();
  const ids = [...config.nodes, ...config.externalSubscriptions].map(({ id }) => id).sort();
  // Resolve palette collisions in UUID order so renames and catalog filters keep the same colors.
  for (const id of ids) {
    if (used.size === sourcePalette.length) used.clear();
    let index = parseInt(id.slice(-8), 16) % sourcePalette.length;
    while (used.has(sourcePalette[index])) index = (index + 1) % sourcePalette.length;
    const color = sourcePalette[index];
    colors.set(id, color);
    used.add(color);
  }
  return colors;
}

function catalogInbounds(state: ConfigurationView): CatalogInbound[] {
  return [
    ...state.config.nodes.flatMap((node) =>
      node.inbounds.map((record) => ({ record, node })),
    ),
    ...state.config.externalInbounds.map((record) => ({ record })),
  ];
}

interface Editing {
  section: CatalogSection;
  id?: string;
  nodeId?: string;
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
  const sourceColors = catalogSourceColors(state.config);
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
        id: resumedRemoval.slice(`remove/${section}/`.length),
        removing: true,
      }
    : createPending
      ? { section }
      : undefined;
  const selected = editing?.section === section ? editing : resumed;
  const close = () => setEditing(undefined);

  const editorKey = selected
    ? `${section}/${selected.id ?? "new"}/${selected.nodeId ?? ""}/${selected.removing ?? ""}`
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
            {selected.removing && selected.id !== undefined ? (
              <RemoveCatalog
                section={section}
                itemId={selected.id}
                close={close}
              />
            ) : (
              <>
                {section === "inbounds" && (
                  <InboundForm
                    inbound={inbounds.find(
                      ({ record }) => record.id === selected.id,
                    )}
                    nodeId={selected.nodeId}
                    close={close}
                  />
                )}
                {section === "nodes" && (
                  <NodeForm
                    node={state.config.nodes.find(
                      (node) => node.id === selected.id,
                    )}
                    close={close}
                  />
                )}
                {section === "providers" && (
                  <ProviderForm
                    provider={state.config.externalSubscriptions.find(
                      (provider) => provider.id === selected.id,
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
                contains(record.label, node ? nodeName(node) : ""),
              )
              .map((inbound) => (
                <InboundRow
                  key={inbound.record.id}
                  value={inbound}
                  sourceColors={sourceColors}
                  edit={() => edit({ section, id: inbound.record.id })}
                  remove={() =>
                    edit({ section, id: inbound.record.id, removing: true })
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
                  icon={Server}
                  color={sourceColors.get(node.id)}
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
                      <HistoryLink filter={{ nodeId: node.id }}>История узла</HistoryLink>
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
                        edit={() => edit({ section, id: node.id })}
                        remove={() =>
                          edit({
                            section,
                            id: node.id,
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
                  key={provider.id}
                  provider={provider}
                  color={sourceColors.get(provider.id)}
                  edit={() => edit({ section, id: provider.id })}
                  remove={() =>
                    edit({ section, id: provider.id, removing: true })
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
  icon: Icon,
  color = "gray",
  actions,
}: {
  title: string;
  description: ReactNode;
  icon: LucideIcon;
  color?: string;
  actions: ReactNode;
}) {
  return (
    <div className="catalog-row">
      <div className="catalog-main">
        <ThemeIcon
          className="catalog-symbol"
          size={34}
          radius={7}
          variant="light"
          color={color}
          c={`${color}.8`}
          aria-hidden="true"
        >
          <Icon size={18} />
        </ThemeIcon>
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
  color,
  edit,
  remove,
}: {
  provider: Provider;
  color?: string;
  edit: () => void;
  remove: () => void;
}) {
  const { state, live, refreshProvider } = useAdmin();
  const operation = useOperation();
  const entries = state.resolved[provider.id] ?? [];
  const updated = entries[0]?.updatedAt;
  return (
    <div>
      <CatalogRow
        title={provider.name}
        icon={Rss}
        color={color}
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
                  (item) => item.id === provider.id,
                )
              }
              onClick={() =>
                void operation.run(() => refreshProvider(provider.id))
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
  sourceColors,
  edit,
  remove,
}: {
  value: CatalogInbound;
  sourceColors: ReadonlyMap<string, string>;
  edit: () => void;
  remove: () => void;
}) {
  const { state } = useAdmin();
  const { record, node } = value;
  const [expanded, setExpanded] = useState(false);
  const feedId = "feedId" in record ? record.feedId : undefined;
  const sourceId = node?.id ?? feedId;
  const provider = state.config.externalSubscriptions.find(({ id }) => id === feedId);
  const match = state.matches[record.id];
  const source = node
    ? `3x-ui · ${nodeName(node)}`
    : feedId
      ? provider?.name ?? "Внешний источник"
      : "Статическая ссылка";

  return (
    <div>
      <CatalogRow
        title={record.label}
        icon={node ? Server : feedId ? Rss : Link2}
        color={sourceId && sourceColors.get(sourceId)}
        description={
          <Group gap={7}>
            <Text size="xs" c="dimmed" className="break-anywhere">
              {source}
              {feedId && (
                <> · {match?.label ?? <Text span inherit c="orange.9">Совпадение не найдено</Text>}</>
              )}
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
            <HistoryLink filter={{ inboundId: record.id }}>История подключения</HistoryLink>
            <CatalogActions edit={edit} remove={remove} />
          </>
        }
      />
      {expanded && (
        <div className="catalog-expanded">
          <Assignments inboundIds={[record.id]} />
        </div>
      )}
    </div>
  );
}

function Assignments({ inboundIds }: { inboundIds: string[] }) {
  const { state } = useAdmin();
  const { clients, subscriptionTypes } = state.config;
  const contains = (assigned: string[]) =>
    inboundIds.some((id) => assigned.includes(id));
  const defaults = Object.entries(subscriptionTypes).filter(([, type]) =>
    contains(type.inboundIds),
  );
  const consumers = clients.flatMap((client) => {
    const profileIds = Object.entries(state.effective[client.id] ?? {})
      .filter(([, assigned]) => contains(assigned))
      .map(([profileId]) => profileId);
    return profileIds.length ? [{ client, profileIds }] : [];
  });
  return (
    <Stack gap={8}>
      {defaults.length > 0 && (
        <Group gap={8}>
          <Text size="sm" fw={600}>
            Подключения по умолчанию
          </Text>
          {defaults.map(([profileId, type]) => (
            <Badge key={profileId} variant="light">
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
            {consumers.map(({ client, profileIds }) => (
              <Table.Tr key={client.id}>
                <Table.Td>
                  <Link
                    to={subscriptionProfilePath(
                      `/clients/${encodeURIComponent(client.id)}`,
                      profileIds[0],
                    )}
                    className="consumer-link"
                  >
                    {clientName(client)}
                  </Link>
                </Table.Td>
                <Table.Td>
                  <Group gap={5}>
                    {profileIds.map((profileId) => (
                      <Badge key={profileId} color="gray" variant="light">
                        {profileValue(subscriptionTypes, profileId)?.label ?? profileId}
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
  itemId,
  close,
}: {
  section: CatalogSection;
  itemId: string;
  close: () => void;
}) {
  const { state, stage } = useAdmin();
  const removal = useDraftForm(
    `remove/${section}/${itemId}`,
    { replacement: null as string | null },
    () => ({ issue: "Завершите подготовку удаления в каталоге." }),
  );
  const { replacement } = removal.value;
  const inbounds = catalogInbounds(state);
  const affected = inbounds.filter(({ record, node }) => {
    if (section === "inbounds") return record.id === itemId;
    if (section === "nodes") return node?.id === itemId;
    return (
      !node &&
      "feedId" in record &&
      record.feedId === itemId
    );
  });
  const inboundIds = affected.map(({ record }) => record.id);
  const kind =
    section === "inbounds"
      ? "delete-inbound"
      : section === "nodes"
        ? "delete-node"
        : "delete-provider";
  const name =
    section === "inbounds"
      ? affected[0]?.record.label
      : section === "nodes"
        ? state.config.nodes.find((node) => node.id === itemId)?.host
        : state.config.externalSubscriptions.find(({ id }) => id === itemId)?.name;
  const title = `Удалить ${section === "inbounds" ? "подключение" : section === "nodes" ? "узел" : "источник"} «${name ?? itemId}»?`;
  const replacements = inboundOptions(state.config).filter(
    (option) => !inboundIds.includes(option.value),
  );

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        stage({ kind, id: itemId, replacement: replacement ?? undefined });
        removal.reset();
        close();
      }}
    >
      <Stack gap="md">
        <Title order={2} size="h4">
          {title}
        </Title>
        {inboundIds.length > 0 && (
          <>
            <Group gap={6}>
              {affected.map(({ record }) => (
                <CodeTag key={record.id}>
                  {record.label}
                </CodeTag>
              ))}
            </Group>
            <Assignments inboundIds={inboundIds} />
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
  currentBody: { id?: string; data?: object; selectorKind?: SelectorKind; selector?: string },
) {
  const { request, draft } = useAdmin();
  const [feedback, setFeedback] = useState<{
    body: string;
    id?: string;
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
      setFeedback({ body, id: currentBody.id, value });
    } catch (failure) {
      setFeedback({ body, id: currentBody.id, error: errorMessage(failure) });
    } finally {
      setBusy(false);
    }
  }

  return {
    value: feedback?.body === body ? feedback.value : undefined,
    cached: feedback?.id === currentBody.id ? feedback?.value : undefined,
    error: feedback?.body === body ? feedback.error : undefined,
    busy,
    run,
  };
}

function useCatalogForm<T extends object, K extends "node" | "inbound" | "provider">(
  kind: K,
  id: string | undefined,
  initial: T,
  asData: (values: T, edits: Partial<T>) => EntityData[K] | undefined,
) {
  const { stage } = useAdmin();
  const creation = useCreation(kind, id);
  const nouns = {
    node: ["nodes", "узел"],
    inbound: ["inbounds", "подключение"],
    provider: ["providers", "источник"],
  };
  const [section, noun] = nouns[kind];
  const formKey = id
    ? entityChangeKey(kind, id)
    : `create/${section}`;

  const form = useDraftForm(formKey, initial, (values, edits) => {
    if (!id) return { issue: `Добавьте ${noun} в черновик.` };
    const data = asData(values, edits);
    if (!data)
      return {
        change: creation as EntityChange | undefined,
        issue: "Заполните обязательные поля.",
      };
    const patch = Object.fromEntries(
      Object.entries(data).filter(([, value]) => value !== undefined),
    );
    if (!creation && !Object.keys(patch).length) return {};
    const change = {
      kind: creation ? `create-${kind}` : kind,
      id,
      data: { ...creation?.data, ...patch },
    } as EntityChange;
    if (change.kind === "create-inbound") {
      const inbound = change.data;
      if (inbound.nodeId || Object.hasOwn(patch, "feedId")) {
        delete inbound.uri;
      }
      if (inbound.nodeId || Object.hasOwn(patch, "uri")) {
        delete inbound.feedId;
        delete inbound.selectorKind;
        delete inbound.selector;
      }
      if (!inbound.nodeId) {
        delete inbound.xuiInboundId;
        delete inbound.xuiFallbackClientEmail;
      }
    }
    return { change };
  });

  const data = asData(form.value, form.edits);

  function submit(event: FormEvent<HTMLFormElement>, close: () => void) {
    event.preventDefault();
    if (!id) {
      if (!data) return;
      stage({ kind: `create-${kind}`, id: crypto.randomUUID(), data } as EntityChange);
      form.reset();
    }
    close();
  }

  return { ...form, submit, data, valid: data !== undefined };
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
  const id = node?.id;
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

  const form = useCatalogForm("node", id, initial, asData);
  const { host, port, path, scheme, label, token, fallback } =
    form.value;
  const discovery = useDiscovery<{ inbounds: NodeEntry[] }>("/discover/node", {
    id,
    data: form.data,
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
            Проверить доступ к панели
          </Button>
        </Group>
        {discovery.error && <Notice>{discovery.error}</Notice>}
        {discovered && (
          <Alert
            color="ink"
            icon={<Check size={17} />}
            title="Панель доступна"
            role="status"
          >
            Входы 3x-ui: {discovered.length}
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
  const id = provider?.id;
  const occupied = (name: string) =>
    state.config.externalSubscriptions.some(
      (item) => item.id !== id && item.name === name.trim(),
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
      name: !provider || edits.name !== undefined ? name.trim() : undefined,
      url: url.trim() || undefined,
      updateInterval:
        !provider || edits.interval !== undefined ? interval : undefined,
      inboundFilter: edits.filter !== undefined ? filter || null : undefined,
    };
  }

  const form = useCatalogForm("provider", id, initial, asData);
  const { name, url, interval, filter } = form.value;
  const discovery = useDiscovery<ProviderDiscovery>("/discover/provider", {
    id,
    data: form.data,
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
            label="Ссылка подписки"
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

type InboundSource = "node" | "static" | "provider";

function InboundForm({
  inbound,
  nodeId: initialNodeId,
  close,
}: {
  inbound?: CatalogInbound;
  nodeId?: string;
  close: () => void;
}) {
  const { state, live } = useAdmin();
  const existing = inbound?.record;
  const origin = inbound?.node;
  const reference = existing && "feedId" in existing && existing.feedId ? existing : undefined;
  const initialType: InboundSource = origin || !existing ? "node" : reference ? "provider" : "static";
  const initialEntry = existing && "xuiInboundId" in existing ? existing.xuiInboundId : undefined;
  const catalog = catalogInbounds(state);
  const duplicateLabel = (label: string) =>
    catalog.some(
      ({ record }) => record.id !== existing?.id && record.label === label.trim(),
    );
  const creation = useCreation("inbound", existing?.id);
  const hasStaticLink = creation
    ? Boolean(creation.data.uri)
    : live.config.externalInbounds.some(({ id, feedId }) => id === existing?.id && !feedId);
  const initial = {
    type: initialType,
    label: existing?.label ?? "",
    nodeId: origin?.id ?? initialNodeId ?? "",
    entryId: initialEntry === undefined ? "" : String(initialEntry),
    fallback:
      existing && "xuiFallbackClientEmail" in existing
        ? (existing.xuiFallbackClientEmail ?? "")
        : "",
    uri: "",
    critical: existing?.critical ?? false,
    outage: existing?.outage ?? false,
    feedId: reference?.feedId ?? "",
    selectorKind: reference?.selectorKind ?? ("slug" as const),
    slug: reference?.selectorKind === "slug" ? reference.selector : "",
    rule: reference?.selectorKind === "regex" ? reference.selector : "",
  };

  function asData(values: typeof initial, edits: Partial<typeof initial>): EntityData["inbound"] | undefined {
    const { type, label, nodeId, entryId, fallback, uri, critical, outage, feedId, selectorKind } = values;
    if (!label.trim() || duplicateLabel(label)) return undefined;

    const base = {
      label: !existing || edits.label !== undefined ? label.trim() : undefined,
      critical: edits.critical !== undefined ? critical : undefined,
      outage: edits.outage !== undefined ? outage : undefined,
    };
    const sourceEdited = !existing || edits.type !== undefined || edits.nodeId !== undefined;
    if (type === "node") {
      if (!nodeId || !entryId) return undefined;
      return {
        ...base,
        nodeId: sourceEdited ? nodeId : undefined,
        xuiInboundId: sourceEdited || edits.entryId !== undefined ? Number(entryId) : undefined,
        xuiFallbackClientEmail: sourceEdited || edits.fallback !== undefined ? fallback || null : undefined,
      };
    }
    if (type === "static") {
      if (!uri.trim() && !hasStaticLink) return undefined;
      return { ...base, nodeId: sourceEdited ? null : undefined, uri: uri.trim() || undefined };
    }
    const selector = selectorKind === "slug" ? values.slug : values.rule.trim();
    if (!feedId || !selector) return undefined;
    const selectorEdited = sourceEdited || edits.feedId !== undefined ||
      edits.selectorKind !== undefined || edits.slug !== undefined || edits.rule !== undefined;
    return {
      ...base,
      nodeId: sourceEdited ? null : undefined,
      ...(selectorEdited && { feedId, selectorKind, selector }),
    };
  }

  const form = useCatalogForm("inbound", existing?.id, initial, asData);
  const { type, label, nodeId, entryId, fallback, uri, critical, outage, feedId, selectorKind, slug, rule } = form.value;
  const selector = selectorKind === "slug" ? slug : rule.trim();
  const nodeDiscovery = useDiscovery<{ inbounds: NodeEntry[] }>(
    "/discover/node",
    { id: nodeId },
  );
  const providerDiscovery = useDiscovery<ProviderDiscovery>(
    "/discover/provider",
    { id: feedId, ...(selector && { selectorKind, selector }) },
  );
  const nodeEntries = nodeDiscovery.value?.inbounds ?? [];
  const providerPreview = providerDiscovery.value;
  const cachedProviderEntries =
    providerDiscovery.cached?.entries ?? state.resolved[feedId] ?? [];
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
    nodeOptions.push({ value: entryId, label: `Вход 3x-ui #${entryId}` });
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
  const match = providerPreview
    ? providerPreview.match
    : reference?.feedId === feedId && reference.selectorKind === selectorKind && reference.selector === selector
      ? state.matches[reference.id]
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
        </SimpleGrid>
        <Select
          label="Источник подключения"
          value={type}
          allowDeselect={false}
          onChange={(value) => form.update({ type: value === "node" || value === "static" || value === "provider" ? value : initialType })}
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
                  value: node.id,
                  label: nodeName(node),
                }))}
                nothingFoundMessage="Узлы не найдены"
                onChange={(value) =>
                  form.update({ nodeId: value ?? "", entryId: "" })
                }
                required
              />
              <Select
                label="Вход 3x-ui"
                value={entryId || null}
                searchable
                data={nodeOptions}
                onChange={(value) => form.update({ entryId: value ?? "" })}
                disabled={!nodeId}
                placeholder="Выберите вход"
                nothingFoundMessage="Сначала загрузите входы 3x-ui"
                required
              />
            </SimpleGrid>
            <TextInput
              label="Резервный клиент для этого входа"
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
                Загрузить входы 3x-ui
              </Button>
            </Group>
            {nodeDiscovery.error && <Notice>{nodeDiscovery.error}</Notice>}
            {nodeDiscovery.value && nodeEntries.length === 0 && (
              <Alert color="orange" role="status">
                На панели нет входов.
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
            required={!hasStaticLink}
            description={
              hasStaticLink ? "Пустое поле сохраняет текущую ссылку." : undefined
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
                value={feedId || null}
                data={state.config.externalSubscriptions.map(({ id, name }) => ({ value: id, label: name }))}
                onChange={(value) =>
                  form.update({ feedId: value ?? "", slug: "" })
                }
                required
                searchable
                nothingFoundMessage="Источники не найдены"
              />
              <Select
                label="Способ выбора"
                value={selectorKind}
                onChange={(value) =>
                  form.update({ selectorKind: value === "regex" ? "regex" : "slug" })
                }
                allowDeselect={false}
                data={[
                  { value: "slug", label: "Конкретная запись" },
                  { value: "regex", label: "Первое совпадение по правилу" },
                ]}
              />
            </SimpleGrid>
            {selectorKind === "slug" ? (
              <Select
                label="Запись источника"
                value={slug || null}
                onChange={(value) => form.update({ slug: value ?? "" })}
                data={providerEntries}
                searchable
                disabled={!feedId}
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
                disabled={!feedId}
                loading={providerDiscovery.busy}
                onClick={() => void providerDiscovery.run()}
              >
                {selector ? "Проверить совпадение" : "Загрузить записи"}
              </Button>
            </Group>
            {providerDiscovery.error && (
              <Notice>{providerDiscovery.error}</Notice>
            )}
            {selector && match && (
              <Alert
                color="ink"
                icon={<Check size={17} />}
                role="status"
                title="Найдена запись"
              >
                {match.label} <CodeTag>{match.slug}</CodeTag>
              </Alert>
            )}
            {selector && match === null && (
              <Alert
                color="orange"
                icon={<CircleAlert size={17} />}
                role="status"
              >
                Нет совпадения. Ссылка не попадёт в подписку, пока запись не
                появится у провайдера.
              </Alert>
            )}
            {!selector && providerPreview && (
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
