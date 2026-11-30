import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import {
  Alert,
  Badge,
  Button,
  Group,
  Paper,
  Stack,
  Table,
  Text,
  TextInput,
  Textarea,
  Title,
} from "@mantine/core";
import {
  ArrowLeft,
  ChevronRight,
  History,
  Plus,
  Radio,
  RotateCcw,
  Search,
  Trash2,
} from "lucide-react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useAdmin, useCreation, useDraftForm } from "./admin";
import { errorMessage, profileValue } from "./api";
import type { Client, ClientData, Delivery, EntityChange } from "./api";
import {
  clientName,
  CodeTag,
  CopyLink,
  Empty,
  inboundOptions,
  Notice,
  OrderEditor,
  PageHeading,
  SubscriptionProfileSelect,
  useSubscriptionProfile,
} from "./common";
import { RestorePicker } from "./history";
import { entityChangeKey } from "./draft";

export function ClientsPage() {
  const { state, live } = useAdmin();
  const [query, setQuery] = useState("");
  const { clients, subscriptionTypes } = state.config;
  const publishedIds = new Set(live.config.clients.map(({ id }) => id));
  const selection = useSubscriptionProfile(subscriptionTypes);
  const { profileId, type, path } = selection;
  const input = query.trim().toLocaleLowerCase("ru");
  const filtered = clients.filter((client) =>
    [client.xuiEmail, client.comment, client.telegramId].some((value) =>
      value?.toLocaleLowerCase("ru").includes(input),
    ),
  );

  return (
    <>
      <PageHeading
        title="Клиенты"
        actions={
          <Button
            component={Link}
            to={path("/clients/actions/new")}
            leftSection={<Plus size={17} />}
          >
            Добавить клиента
          </Button>
        }
      />
      <Paper withBorder className="table-panel">
        <div className="table-toolbar">
          <TextInput
            aria-label="Поиск клиентов"
            placeholder="Имя, ID или Telegram ID"
            value={query}
            onChange={(event) => setQuery(event.currentTarget.value)}
            type="search"
            leftSection={<Search size={17} />}
            className="search-input"
          />
          <Group gap="sm">
            <SubscriptionProfileSelect types={subscriptionTypes} {...selection} />
            <Text size="sm" c="dimmed">
              {input
                ? `${filtered.length} из ${clients.length}`
                : `Всего: ${clients.length}`}
            </Text>
          </Group>
        </div>
        {filtered.length === 0 ? (
          <Empty title={input ? "Клиенты не найдены" : "Клиентов пока нет"}>
            {input
              ? "Попробуйте ввести другой запрос."
              : "Добавьте клиента, чтобы выдать ему подписку."}
          </Empty>
        ) : (
          <Table
            className="client-table"
            verticalSpacing="sm"
            horizontalSpacing="md"
          >
            <Table.Thead>
              <Table.Tr>
                <Table.Th>Клиент</Table.Th>
                <Table.Th>Подключения</Table.Th>
                <Table.Th aria-label="Открыть карточку" />
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {filtered.map((client) => {
                const override = profileValue(client.subscriptionInbounds, profileId);
                const inboundIds =
                  profileValue(state.effective[client.id], profileId) ??
                  override ??
                  type.inboundIds;
                const href = path(`/clients/${encodeURIComponent(client.id)}`);
                return (
                  <Table.Tr key={client.id}>
                    <Table.Td>
                      <Link to={href} className="client-name">
                        <Text fw={650} size="sm" className="break-anywhere">
                          {clientName(client)}
                        </Text>
                        {!publishedIds.has(client.id) && (
                          <Badge size="xs" variant="light">
                            Черновик
                          </Badge>
                        )}
                        {client.comment && client.xuiEmail && (
                          <Text
                            size="xs"
                            c="dimmed"
                            ff="monospace"
                            className="break-anywhere"
                          >
                            {client.xuiEmail}
                          </Text>
                        )}
                      </Link>
                    </Table.Td>
                    <Table.Td>
                      <ConnectionSummary
                        count={inboundIds.length}
                        custom={override !== undefined}
                      />
                    </Table.Td>
                    <Table.Td w={55}>
                      <Link
                        className="table-arrow"
                        to={href}
                        aria-label={`Открыть ${clientName(client)}`}
                      >
                        <ChevronRight size={18} />
                      </Link>
                    </Table.Td>
                  </Table.Tr>
                );
              })}
            </Table.Tbody>
          </Table>
        )}
      </Paper>
    </>
  );
}

function ConnectionSummary({
  count,
  custom,
}: {
  count: number;
  custom: boolean;
}) {
  return (
    <Group gap={7} wrap="nowrap">
      <Badge variant="light" color={custom ? "ink" : "gray"}>
        {count}
      </Badge>
      <Text size="xs" c="dimmed">
        {custom ? "Настроен для клиента" : "Как в профиле"}
      </Text>
    </Group>
  );
}

export function ClientPage({ creating = false }: { creating?: boolean }) {
  const { id } = useParams();
  const { state, live, stage } = useAdmin();
  const client = creating
    ? undefined
    : state.config.clients.find((item) => item.id === id);
  const selection = useSubscriptionProfile(state.config.subscriptionTypes);
  const [restore, setRestore] = useState(false);
  const links = client ? live.links[client.id] : undefined;
  const back = (
    <Button
      component={Link}
      to={selection.path("/clients")}
      variant="subtle"
      color="gray"
      size="compact-sm"
      leftSection={<ArrowLeft size={15} />}
    >
      Клиенты
    </Button>
  );

  if (!creating && !client)
    return (
      <>
        <PageHeading title="Клиент не найден" back={back} />
        <Empty title="В конфигурации нет такого клиента" />
      </>
    );
  return (
    <>
      <PageHeading
        title={client ? clientName(client) : "Новый клиент"}
        back={back}
        actions={
          client &&
          links && (
            <>
              <Button
                component={Link}
                to={`/history?clientId=${encodeURIComponent(client.id)}`}
                variant="default"
                leftSection={<History size={16} />}
              >
                История клиента
              </Button>
              <Button
                variant="default"
                leftSection={<RotateCcw size={16} />}
                onClick={() => setRestore((value) => !value)}
              >
                Восстановить настройки клиента…
              </Button>
            </>
          )
        }
      />
      <Stack gap="lg">
        {restore && client && (
          <RestorePicker clientId={client.id} close={() => setRestore(false)} />
        )}
        <ClientForm client={client} selection={selection} />
        {client && (
          <Group justify="end">
            <Button
              color="red"
              variant="subtle"
              leftSection={<Trash2 size={16} />}
              onClick={() =>
                stage(
                  { kind: "delete-client", id: client.id },
                  "Подготовить удаление клиента?",
                  "Ссылки подписок клиента перестанут работать. Ранее выданные ключи могут остаться действующими на узлах, а бот может повторно создать клиента по текущим правилам.",
                )
              }
            >
              Удалить клиента
            </Button>
          </Group>
        )}
      </Stack>
    </>
  );
}

type ClientEdits = {
  comment: string;
  subscriptionInbounds: Record<string, string[] | null>;
};

function ClientForm({
  client,
  selection,
}: {
  client?: Client;
  selection: ReturnType<typeof useSubscriptionProfile>;
}) {
  const { state, live, preview, stage } = useAdmin();
  const { type, profileId, path } = selection;
  const navigate = useNavigate();
  const creation = useCreation("client", client?.id);
  const initial: ClientEdits = {
    comment: client?.comment ?? "",
    subscriptionInbounds: client?.subscriptionInbounds ?? {},
  };
  const catalog = inboundOptions(state.config);
  const key = client
    ? entityChangeKey("client", client.id)
    : "create/client";

  function patch(edits: ClientData): ClientData {
    return {
      ...creation?.data,
      ...edits,
      ...(edits.subscriptionInbounds && {
        subscriptionInbounds: {
          ...creation?.data.subscriptionInbounds,
          ...edits.subscriptionInbounds,
        },
      }),
    };
  }

  const form = useDraftForm(key, initial, (_value, edits) => {
    if (!client) return { issue: "Добавьте нового клиента в черновик." };
    const change: EntityChange<"client"> = {
      kind: creation ? "create-client" : "client",
      id: client.id,
      data: patch(edits),
    };
    return { change };
  });
  const useProjection = preview && client;
  const comment = useProjection ? initial.comment : form.value.comment;
  const assignments = useProjection
    ? initial.subscriptionInbounds
    : { ...initial.subscriptionInbounds, ...form.edits.subscriptionInbounds };
  const url = client && profileValue(live.links[client.id], profileId);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (client) return;
    const id = crypto.randomUUID();
    stage({ kind: "create-client", id, data: patch(form.edits) });
    form.reset();
    navigate(path(`/clients/${id}`));
  }

  return (
    <form onSubmit={submit}>
      <Stack gap="md">
        <Paper withBorder p="md">
          <Stack gap="sm">
            <Textarea
              label="Название клиента"
              placeholder="Например, рабочий ноутбук"
              value={comment}
              onChange={(event) =>
                form.update({ comment: event.currentTarget.value })
              }
              autosize
              minRows={2}
            />
            {client && (
              <Group gap={6}>
                {client.xuiEmail && <CodeTag>ID в 3x-ui {client.xuiEmail}</CodeTag>}
                {client.telegramId && (
                  <CodeTag>Telegram {client.telegramId}</CodeTag>
                )}
              </Group>
            )}
          </Stack>
        </Paper>
        <Paper withBorder p="md">
          <Stack gap="md">
            <Group justify="space-between" align="center">
              <Title order={2} size="h4">
                Подписка
              </Title>
              <SubscriptionProfileSelect
                types={state.config.subscriptionTypes}
                {...selection}
              />
            </Group>
            {client &&
              (url ? (
                <PublishedSubscription
                  key={`published/${live.revision}/${profileId}`}
                  clientId={client.id}
                  profileId={profileId}
                  url={url}
                />
              ) : (
                <Text size="sm" c="dimmed">
                  Ссылка появится после сохранения черновика.
                </Text>
              ))}
            <OrderEditor
              key={profileId}
              title={type.label}
              value={profileValue(assignments, profileId) ?? null}
              inherited={type.inboundIds}
              catalog={catalog}
              onChange={(inboundIds) =>
                form.update({
                  subscriptionInbounds: {
                    ...form.edits.subscriptionInbounds,
                    [profileId]: inboundIds,
                  },
                })
              }
            />
          </Stack>
        </Paper>
        {!client && (
          <Group justify="end">
            <Button
              type="button"
              variant="default"
              onClick={() => {
                form.reset();
                navigate(path("/clients"));
              }}
            >
              Отмена
            </Button>
            <Button type="submit">Добавить клиента в черновик</Button>
          </Group>
        )}
      </Stack>
    </form>
  );
}

function PublishedSubscription({
  clientId,
  profileId,
  url,
}: {
  clientId: string;
  profileId: string;
  url: string;
}) {
  const { request } = useAdmin();
  const pending = useRef<AbortController | null>(null);
  const [delivery, setDelivery] = useState<Delivery>();
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => () => pending.current?.abort(), []);

  async function checkDelivery() {
    const controller = new AbortController();
    pending.current?.abort();
    pending.current = controller;
    setChecking(true);
    setError("");
    setDelivery(undefined);
    try {
      const params = new URLSearchParams({ profileId });
      const result = await request<Delivery>(
        `/clients/${encodeURIComponent(clientId)}/delivery?${params}`,
        undefined,
        controller.signal,
      );
      if (!controller.signal.aborted) setDelivery(result);
    } catch (failure) {
      if (!controller.signal.aborted) setError(errorMessage(failure));
    } finally {
      if (!controller.signal.aborted) setChecking(false);
    }
  }

  return (
    <Stack gap="sm">
      <CopyLink value={url} />
      <Group>
        <Button
          type="button"
          variant="default"
          leftSection={<Radio size={16} />}
          loading={checking}
          onClick={() => void checkDelivery()}
        >
          Проверить подписку
        </Button>
      </Group>
      {error && <Notice>{error}</Notice>}
      {delivery && <DeliveryResult delivery={delivery} />}
    </Stack>
  );
}

function DeliveryResult({ delivery }: { delivery: Delivery }) {
  return (
    <Paper withBorder p="sm">
      <Stack gap={8}>
        <Text fw={650} size="sm">
          Подключения в действующей подписке
        </Text>
        {delivery.labels.length > 0 ? (
          <ol className="delivery-labels">
            {delivery.labels.map((label, index) => (
              <li key={index}>{label}</li>
            ))}
          </ol>
        ) : (
          <Text c="dimmed" size="sm">
            Подключений нет
          </Text>
        )}
        {delivery.missing.length > 0 && (
          <Alert color="orange" title="Не попали в подписку">
            <ul className="delivery-labels">
              {delivery.missing.map((reason, index) => (
                <li key={index}>{reason}</li>
              ))}
            </ul>
          </Alert>
        )}
      </Stack>
    </Paper>
  );
}
