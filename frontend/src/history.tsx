import { useEffect, useState, type ReactNode } from "react";
import {
  ActionIcon,
  Badge,
  Button,
  Group,
  Loader,
  Paper,
  Select,
  Stack,
  Table,
  Text,
  Title,
} from "@mantine/core";
import { ChevronDown, ChevronUp, History, RotateCcw, X } from "lucide-react";
import { Link, useSearchParams } from "react-router-dom";
import { useAdmin } from "./admin";
import { errorMessage, formatDate } from "./api";
import type {
  HistoryDetailResponse,
  HistoryPageResponse,
  Revision,
} from "./api";
import { DiffTable } from "./changes";
import {
  Empty,
  entityNames,
  Notice,
  PageHeading,
  subscriptionProfileLabels,
} from "./common";

function useRevisions(filter?: HistoryFilter) {
  const { live, request } = useAdmin();
  const [page, setPage] = useState<
    HistoryPageResponse & { revision: number }
  >();
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const [loadingMore, setLoadingMore] = useState(false);
  const current = page?.revision === live.revision ? page : undefined;
  const params = new URLSearchParams({ limit: "30", ...filter });
  const url = `/history?${params}`;

  useEffect(() => {
    const controller = new AbortController();
    setError("");
    request<HistoryPageResponse>(url, undefined, controller.signal)
      .then((result) => {
        if (!controller.signal.aborted)
          setPage({ ...result, revision: live.revision });
      })
      .catch((failure) => {
        if (!controller.signal.aborted) setError(errorMessage(failure));
      });
    return () => controller.abort();
  }, [request, live.revision, retry, url]);

  async function more() {
    const before = current?.nextBefore;
    if (before == null || loadingMore) return;
    setLoadingMore(true);
    setError("");
    try {
      const next = await request<HistoryPageResponse>(
        `${url}&before=${before}`,
      );
      setPage((previous) =>
        previous?.revision === live.revision && previous.nextBefore === before
          ? {
              ...next,
              items: [...previous.items, ...next.items],
              revision: previous.revision,
            }
          : previous,
      );
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setLoadingMore(false);
    }
  }

  return {
    entries: current?.items,
    error,
    reload: () =>
      current?.nextBefore != null
        ? void more()
        : setRetry((previous) => previous + 1),
    hasMore: current?.nextBefore != null,
    loadingMore,
    more,
  };
}

const historyScopes = {
  clientId: "История клиента",
  inboundId: "История подключения",
  nodeId: "История узла",
  feedId: "История источника",
  profileId: "История профиля",
};

type HistoryScope = keyof typeof historyScopes;
type HistoryFilter = Partial<Record<HistoryScope, string>>;

export function historyFilter(params: URLSearchParams): HistoryFilter {
  for (const name of Object.keys(historyScopes) as HistoryScope[]) {
    const id = params.get(name);
    if (id) return { [name]: id };
  }
  return {};
}

export function HistoryLink({ filter, children }: { filter: HistoryFilter; children: ReactNode }) {
  return (
    <Button
      component={Link}
      to={`/history?${new URLSearchParams(filter)}`}
      size="compact-xs"
      variant="subtle"
      color="gray"
      leftSection={<History size={13} />}
    >
      {children}
    </Button>
  );
}

export function HistoryPage() {
  const { live, state, stage } = useAdmin();
  const [params] = useSearchParams();
  const filter = historyFilter(params);
  const { clientId } = filter;
  const scope = (Object.entries(filter) as [HistoryScope, string][])[0];
  const { entries, error, reload, hasMore, loadingMore, more } =
    useRevisions(filter);
  const [expanded, setExpanded] = useState<number>();
  const title = scope ? historyScopes[scope[0]] : "История";
  const description = scope
    ? {
        ...entityNames(state.config),
        ...subscriptionProfileLabels(state.config.subscriptionTypes),
      }[scope[1]]
    : "Изменения конфигурации и восстановление предыдущих версий.";

  return (
    <>
      <PageHeading
        title={title}
        description={description}
        actions={
          scope && (
            <Button component={Link} to="/history" variant="default">
              История всей конфигурации
            </Button>
          )
        }
      />
      {error && (
        <Notice>
          <Group justify="space-between">
            {error}
            <Button size="xs" variant="default" onClick={reload}>
              Повторить
            </Button>
          </Group>
        </Notice>
      )}
      {!error && !entries && <Loader size="sm" aria-label="Загружаем версии" />}
      {entries?.length === 0 && (
        <Paper withBorder>
          <Empty title="Версий пока нет" />
        </Paper>
      )}
      {entries && entries.length > 0 && (
        <Paper withBorder className="table-panel">
          <Table
            className="history-table"
            verticalSpacing="sm"
            horizontalSpacing="md"
            style={{ tableLayout: "fixed" }}
          >
            <Table.Thead>
              <Table.Tr>
                <Table.Th w={88}>Версия</Table.Th>
                <Table.Th>Изменение</Table.Th>
                <Table.Th w="20%" className="desktop-cell">
                  Время
                </Table.Th>
                <Table.Th w="16%" className="desktop-cell">
                  Автор
                </Table.Th>
                <Table.Th w={50} aria-label="Показать изменения" />
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {entries.map((entry) => {
                const active = entry.revision === live.revision;
                const open = expanded === entry.revision;
                return (
                  <HistoryRow
                    key={entry.revision}
                    entry={entry}
                    active={active}
                    expanded={open}
                    toggle={() =>
                      setExpanded(open ? undefined : entry.revision)
                    }
                    filter={filter}
                    restoreLabel={
                      clientId
                        ? "Восстановить настройки клиента…"
                        : "Восстановить всю конфигурацию…"
                    }
                    restore={!scope || clientId ? () =>
                      stage(
                        {
                          kind: "restore",
                          version: entry.revision,
                          clientId: clientId ?? undefined,
                        },
                        clientId
                          ? "Восстановить настройки клиента?"
                          : `Восстановить всю конфигурацию из версии ${entry.revision}?`,
                        clientId
                          ? undefined
                          : "Снимок целиком станет новой версией. Клиенты и настройки, добавленные после снимка, могут исчезнуть из текущей конфигурации.",
                      ) : undefined
                    }
                  />
                );
              })}
            </Table.Tbody>
          </Table>
          {hasMore && (
            <Group justify="center" p="sm">
              <Button
                variant="default"
                loading={loadingMore}
                onClick={() => void more()}
              >
                Загрузить ещё версии
              </Button>
            </Group>
          )}
        </Paper>
      )}
    </>
  );
}

function HistoryRow({
  entry,
  active,
  expanded,
  toggle,
  restore,
  restoreLabel,
  filter,
}: {
  entry: Revision;
  active: boolean;
  expanded: boolean;
  toggle: () => void;
  restore?: () => void;
  restoreLabel: string;
  filter: HistoryFilter;
}) {
  return (
    <>
      <Table.Tr>
        <Table.Td>
          <Text size="sm" ff="monospace">
            {entry.revision}
          </Text>
        </Table.Td>
        <Table.Td>
          <Stack gap={4} align="start">
            <Text size="sm" fw={550} className="break-anywhere">
              {entry.description}
            </Text>
            <Text size="xs" c="dimmed" hiddenFrom="sm">
              {entry.actor} · {formatDate(entry.createdAt)}
            </Text>
            {active && (
              <Badge color="ink" variant="light" size="sm">
                Текущая
              </Badge>
            )}
          </Stack>
        </Table.Td>
        <Table.Td className="desktop-cell">
          <Text size="sm" c="dimmed">
            {formatDate(entry.createdAt)}
          </Text>
        </Table.Td>
        <Table.Td className="desktop-cell">
          <Text size="sm" c="dimmed" className="break-anywhere">
            {entry.actor}
          </Text>
        </Table.Td>
        <Table.Td>
          <ActionIcon
            variant="subtle"
            color="gray"
            size="lg"
            onClick={toggle}
            aria-label={`Изменения версии ${entry.revision}`}
            aria-expanded={expanded}
          >
            {expanded ? <ChevronUp size={18} /> : <ChevronDown size={18} />}
          </ActionIcon>
        </Table.Td>
      </Table.Tr>
      {expanded && (
        <Table.Tr>
          <Table.Td colSpan={5} className="history-detail">
            <HistoryDiff revision={entry.revision} filter={filter} />
            {!active && restore && (
              <Group justify="end" mt="sm">
                <Button
                  variant="default"
                  size="xs"
                  leftSection={<RotateCcw size={14} />}
                  onClick={restore}
                >
                  {restoreLabel}
                </Button>
              </Group>
            )}
          </Table.Td>
        </Table.Tr>
      )}
    </>
  );
}

function HistoryDiff({ revision, filter }: { revision: number; filter: HistoryFilter }) {
  const { request, live } = useAdmin();
  const [detail, setDetail] = useState<HistoryDetailResponse>();
  const [error, setError] = useState("");
  const query = new URLSearchParams(filter).toString();
  useEffect(() => {
    const controller = new AbortController();
    request<HistoryDetailResponse>(
      `/history/${revision}${query ? `?${query}` : ""}`,
      undefined,
      controller.signal,
    )
      .then(setDetail)
      .catch((failure) => {
        if (!controller.signal.aborted) setError(errorMessage(failure));
      });
    return () => controller.abort();
  }, [query, revision, request]);
  if (error) return <Notice>{error}</Notice>;
  if (!detail) return <Loader size="xs" aria-label="Загружаем изменения" />;
  return (
    <DiffTable
      changes={detail.changes}
      names={{ ...entityNames(live.config), ...detail.names }}
      typeLabels={{
        ...subscriptionProfileLabels(live.config.subscriptionTypes),
        ...detail.typeLabels,
      }}
    />
  );
}

export function RestorePicker({
  clientId,
  close,
}: {
  clientId: string;
  close: () => void;
}) {
  const { live, stage } = useAdmin();
  const { entries, error, reload, hasMore, loadingMore, more } = useRevisions({ clientId });
  const [selected, setSelected] = useState<string | null>(null);
  const available =
    entries?.filter((item) => item.revision !== live.revision) ?? [];

  return (
    <Paper withBorder p="md">
      <Stack gap="sm">
        <Group justify="space-between">
          <Title order={2} size="h4">
            Восстановление настроек клиента
          </Title>
          <ActionIcon
            variant="subtle"
            color="gray"
            onClick={close}
            aria-label="Закрыть восстановление"
          >
            <X size={16} />
          </ActionIcon>
        </Group>
        {error && (
          <Notice>
            <Group justify="space-between">
              {error}
              <Button size="xs" variant="default" onClick={reload}>
                Повторить
              </Button>
            </Group>
          </Notice>
        )}
        {!error && !entries && (
          <Loader size="xs" aria-label="Загружаем версии" />
        )}
        {entries && available.length === 0 && (
          <Text size="sm" c="dimmed">
            Предыдущих версий пока нет.
          </Text>
        )}
        {hasMore && (
          <Group>
            <Button
              variant="default"
              size="xs"
              loading={loadingMore}
              onClick={() => void more()}
            >
              Загрузить ещё версии
            </Button>
          </Group>
        )}
        {available.length > 0 && (
          <Group align="end">
            <Select
              label="Версия настроек"
              value={selected}
              onChange={setSelected}
              searchable
              nothingFoundMessage="Версии не найдены"
              data={available.map((item) => ({
                value: String(item.revision),
                label: `${item.revision} · ${formatDate(item.createdAt)} · ${item.description}`,
              }))}
              className="restore-select"
            />
            <Button
              disabled={!selected}
              onClick={() => {
                stage(
                  { kind: "restore", version: Number(selected), clientId },
                  "Восстановить настройки клиента?",
                );
                close();
              }}
            >
              Подготовить восстановление
            </Button>
          </Group>
        )}
      </Stack>
    </Paper>
  );
}
