import { useState } from "react";
import {
  Alert,
  Badge,
  Button,
  Group,
  Modal,
  Paper,
  ScrollArea,
  Stack,
  Table,
  Text,
} from "@mantine/core";
import { Check, CircleAlert, RotateCw } from "lucide-react";
import { errorMessage, profileValue } from "./api";
import { subscriptionProfileLabels } from "./common";
import type { DraftPreview } from "./draft";
import type { ApplicationState, Difference, JsonValue } from "./api";

const fieldLabels: Record<string, string> = {
  subscriptionTypes: "Профили подписок",
  profileTitle: "Название профиля",
  profileUpdateInterval: "Интервал обновления",
  profileWebPageUrl: "Страница профиля",
  subscriptionUserinfo: "Заголовок Subscription-Userinfo",
  supportUrl: "Ссылка поддержки",
  happProviderId: "ID провайдера Happ",
  announce: "Объявление",
  routing: "Маршрутизация",
  routingEnable: "Включать правила в Happ",
  clients: "Клиенты",
  comment: "Название клиента",
  inboundIds: "Подключения по умолчанию",
  subscriptionInbounds: "Подключения в подписке",
  nodes: "Узлы 3x-ui",
  externalInbounds: "Внешние подключения",
  externalSubscriptions: "Источники",
  inbounds: "Подключения",
  label: "Название",
  uri: "Источник подключения",
  xuiInboundId: "ID входа 3x-ui",
  critical: "Критичное подключение",
  subId: "ID подписки",
  legacySubId: "Прежний ID подписки",
  telegramId: "Telegram ID",
  id: "ID",
  name: "Имя источника",
  xuiEmail: "ID в 3x-ui",
  code: "Код профиля",
  feedId: "Внешний источник",
  selectorKind: "Способ выбора",
  selector: "Запись или правило выбора",
  xuiFallbackClientEmail: "Резервный клиент 3x-ui",
  outage: "Объявлен недоступным",
  host: "Хост",
  port: "Порт",
  apiToken: "Токен API",
  basePath: "Путь к панели",
  scheme: "Схема",
  url: "URL источника",
  updateInterval: "Интервал обновления",
  inboundFilter: "Фильтр",
};

export function DiffTable({
  changes,
  names = {},
  typeLabels = {},
}: {
  changes: Difference[];
  names?: Record<string, string>;
  typeLabels?: Record<string, string>;
}) {
  if (changes.length === 0)
    return (
      <Text size="sm" c="dimmed">
        Нет изменений.
      </Text>
    );
  return (
    <ScrollArea.Autosize mah={380} type="auto">
      <Table className="diff-table" verticalSpacing="xs" withRowBorders>
        <Table.Thead>
          <Table.Tr>
            <Table.Th>Поле</Table.Th>
            <Table.Th>Было</Table.Th>
            <Table.Th>Станет</Table.Th>
          </Table.Tr>
        </Table.Thead>
        <Table.Tbody>
          {changes.map(({ path, before, after }) => {
            const list = assignmentList(path);
            return (
              <Table.Tr key={JSON.stringify(path)}>
                <Table.Td fw={550}>
                  {path.map((part, index) => {
                    if (isProfileId(path, index)) return named(typeLabels, part);
                    if (isEntityId(path, index)) return named(names, part);
                    return named(fieldLabels, part);
                  }).join(" / ")}
                </Table.Td>
                <Table.Td className="diff-before">
                  {formatValue(before, path, names, typeLabels, list)}
                </Table.Td>
                <Table.Td className="diff-after">
                  {formatValue(after, path, names, typeLabels, list)}
                </Table.Td>
              </Table.Tr>
            );
          })}
        </Table.Tbody>
      </Table>
    </ScrollArea.Autosize>
  );
}

function named(names: Record<string, string>, key: string) {
  return Object.hasOwn(names, key) ? names[key] : key;
}

const entityCollections = new Set(["clients", "nodes", "inbounds", "externalInbounds", "externalSubscriptions"]);

function isProfileId(path: string[], index: number) {
  return (path[0] === "subscriptionTypes" && index === 1) ||
    (path[0] === "clients" && path[2] === "subscriptionInbounds" && index === 3);
}

function isEntityId(path: string[], index: number) {
  return (index === 1 && entityCollections.has(path[0])) ||
    (path[0] === "nodes" && path[2] === "inbounds" && index === 3);
}

function assignmentList(path: string[]) {
  if (path[0] === "clients" && path[2] === "subscriptionInbounds" && path.length === 4) return "override";
  if (path[0] === "subscriptionTypes" && path[2] === "inboundIds") return "inbounds";
}

function formatValue(
  value: JsonValue,
  path: string[],
  names: Record<string, string>,
  typeLabels: Record<string, string>,
  list = assignmentList(path),
): string {
  if (value === null) return list === "override" ? "Как в профиле" : "—";
  if (value === "") return "Пустая строка";
  if (typeof value === "boolean") return value ? "Да" : "Нет";
  if (typeof value === "number") return String(value);
  const field = path.at(-1);
  if (typeof value === "string") {
    if (field === "feedId") return named(names, value);
    if (field === "selectorKind") return value === "slug" ? "Конкретная запись" : "Первое совпадение по правилу";
    return value;
  }
  if (Array.isArray(value)) {
    if (value.length === 0) return list ? "Пустой набор" : "Пустой список";
    const itemNames = field === "subscriptionTypes" ? typeLabels : names;
    const ids = list || field === "subscriptionTypes" || entityCollections.has(field ?? "");
    return value.map((item, index) => {
      const label = ids && typeof item === "string"
        ? named(itemNames, item)
        : formatValue(item, [...path, String(index)], names, typeLabels);
      return `${index + 1}. ${label}`;
    }).join("\n");
  }
  return Object.entries(value).map(([key, item]) => {
    const part = isProfileId([...path, key], path.length)
      ? named(typeLabels, key)
      : named(fieldLabels, key);
    return `${part} · ${formatValue(item, [...path, key], names, typeLabels)}`;
  }).join("\n") || "—";
}

export function SaveDraftDialog({
  preview,
  names,
  previousTypeLabels,
  busy,
  error,
  close,
  save,
}: {
  preview: DraftPreview;
  names: Record<string, string>;
  previousTypeLabels?: Record<string, string>;
  busy: boolean;
  error?: string;
  close: () => void;
  save: () => void;
}) {
  const typeLabels = {
    ...previousTypeLabels,
    ...subscriptionProfileLabels(preview.config.subscriptionTypes),
  };
  return (
    <Modal
      opened
      onClose={close}
      closeOnClickOutside={!busy}
      closeOnEscape={!busy}
      withCloseButton={!busy}
      closeButtonProps={{ "aria-label": "Закрыть" }}
      title="Сохранить изменения?"
      size="xl"
    >
      <Stack gap="md">
        {error && (
          <Alert color="red" role="alert" icon={<CircleAlert size={17} />}>
            {error}
          </Alert>
        )}
        <DiffTable
          changes={preview.changes}
          names={names}
          typeLabels={typeLabels}
        />
        {preview.affected.length > 0 && (
          <Stack gap={6}>
            <Text fw={650} size="sm">
              Затронутые клиенты · {preview.affected.length}
            </Text>
            <ScrollArea.Autosize mah={180} offsetScrollbars>
              <Stack gap={5}>
                {preview.affected.map(({ id, profiles }) => (
                  <Group
                    className="affected-row"
                    key={id}
                    gap={8}
                    justify="space-between"
                  >
                    <Text size="sm" ff="monospace" className="break-anywhere">
                      {named(names, id)}
                    </Text>
                    <Group gap={5}>
                      {profiles.map((profileId) => {
                        const count = profileValue(preview.effective[id], profileId)?.length;
                        const status =
                          count === undefined
                            ? "подписка удалена"
                            : count === 0
                              ? "0 подключений · пусто"
                              : `подключений: ${count}`;
                        return (
                          <Badge
                            key={profileId}
                            variant="light"
                            color={count === 0 ? "orange" : "gray"}
                          >
                            {named(typeLabels, profileId)} · {status}
                          </Badge>
                        );
                      })}
                    </Group>
                  </Group>
                ))}
              </Stack>
            </ScrollArea.Autosize>
          </Stack>
        )}
        <Group justify="end">
          <Button variant="default" disabled={busy} onClick={close}>
            К черновику
          </Button>
          {preview.changes.length > 0 && (
            <Button loading={busy} onClick={save}>
              Подтвердить сохранение
            </Button>
          )}
        </Group>
      </Stack>
    </Modal>
  );
}

export function ApplicationReport({
  revision,
  status,
  results,
  provider,
  onRetry,
  dismiss,
}: ApplicationState & {
  revision: number;
  provider?: boolean;
  onRetry: () => Promise<void>;
  dismiss?: () => void;
}) {
  const [retrying, setRetrying] = useState(false);
  const [error, setError] = useState("");
  const success = status === "complete";
  const title = provider
    ? success
      ? "Источник обновлён"
      : "Не удалось обновить источник"
    : status === "unverified"
      ? `Версия ${revision} · применение не проверено`
      : success
        ? `Версия ${revision} применена`
        : `Версия ${revision} сохранена, применение завершилось с ошибками`;

  async function retry() {
    setRetrying(true);
    setError("");
    try {
      await onRetry();
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setRetrying(false);
    }
  }

  return (
    <Alert
      mb="lg"
      color={success ? "ink" : "orange"}
      role="status"
      variant="light"
      withCloseButton={!!dismiss && !retrying}
      title={title}
      closeButtonLabel="Закрыть результат"
      onClose={dismiss}
      icon={success ? <Check size={18} /> : <CircleAlert size={18} />}
    >
      {results.length > 0 && (
        <Stack gap={6} mt={4}>
          {results.map(({ name, ok, detail }, index) => (
            <Paper key={`${name}/${index}`} px="sm" py={6} withBorder>
              <Group justify="space-between" gap="xs">
                <Text size="sm" fw={600}>
                  {name}
                </Text>
                <Badge color={ok ? "ink" : "orange"} variant="light">
                  {ok ? (provider ? "Обновлён" : "Применено") : "Ошибка"}
                </Badge>
              </Group>
              {detail && (
                <Text mt={2} size="xs" c="dimmed" className="break-anywhere">
                  {detail}
                </Text>
              )}
            </Paper>
          ))}
        </Stack>
      )}
      {!success && (
        <Button
          size="xs"
          mt="sm"
          variant="white"
          leftSection={<RotateCw size={14} />}
          loading={retrying}
          onClick={() => void retry()}
        >
          {provider
            ? "Повторить обновление источника"
            : "Повторить применение текущей версии"}
        </Button>
      )}
      {error && (
        <Text c="red" mt="xs" size="sm" role="alert">
          {error}
        </Text>
      )}
    </Alert>
  );
}
