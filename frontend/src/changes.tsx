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
import { errorMessage, subscriptionTypeValue } from "./api";
import { subscriptionTypeLabels } from "./common";
import type { DraftPreview } from "./draft";
import type { Application, ApplicationState, Difference, Request } from "./api";

const fieldLabels: Record<string, string> = {
  subscriptionTypes: "Типы подписок",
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
  comment: "Комментарий",
  inboundTags: "Подключения по умолчанию",
  subscriptionInbounds: "Подключения в подписке",
  nodes: "Узлы 3x-ui",
  externalInbounds: "Внешние подключения",
  externalSubscriptions: "Источники",
  inbounds: "Подключения",
  label: "Название",
  uri: "Источник подключения",
  xuiInboundId: "ID inbound в 3x-ui",
  critical: "Критичное подключение",
  subId: "ID подписки",
  legacySubId: "Прежний ID подписки",
  telegramId: "Telegram ID",
  id: "ID",
  tag: "Тег",
  name: "Имя",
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
            const segments = path.split("/");
            const clientAssignments =
              segments[0] === "clients" &&
              segments[2] === "subscriptionInbounds";
            const subscriptionType = segments[0] === "subscriptionTypes";
            const typeIndex = clientAssignments ? 3 : subscriptionType ? 1 : -1;
            const list = clientAssignments
              ? "override"
              : subscriptionType && segments[2] === "inboundTags"
                ? "inbounds"
                : subscriptionType && segments.length === 1
                  ? "types"
                  : undefined;
            const valueNames = list === "types" ? typeLabels : names;
            return (
              <Table.Tr key={path}>
                <Table.Td fw={550}>
                  {segments
                    .map((part, index) => {
                      if (index === typeIndex) return named(typeLabels, part);
                      if (segments[0] === "clients" && index === 1) return part;
                      return named(fieldLabels, part);
                    })
                    .join(" / ")}
                </Table.Td>
                <Table.Td className="diff-before">
                  {formatValue(before, valueNames, list)}
                </Table.Td>
                <Table.Td className="diff-after">
                  {formatValue(after, valueNames, list)}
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

function formatValue(
  value: string | null,
  names: Record<string, string>,
  list?: "override" | "inbounds" | "types",
) {
  if (value === null || value === "—")
    return list === "override" ? "Общий набор" : "—";
  if (list && value.startsWith("[")) {
    const tags: unknown = JSON.parse(value);
    if (Array.isArray(tags)) {
      if (tags.length === 0) return "Пустой набор";
      return tags
        .map((tag: string, index) => `${index + 1}. ${named(names, tag)}`)
        .join("\n");
    }
  }
  if (value === "") return "Пустая строка";
  return value;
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
    ...subscriptionTypeLabels(preview.config.subscriptionTypes),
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
                      {id}
                    </Text>
                    <Group gap={5}>
                      {profiles.map((typeId) => {
                        const count = subscriptionTypeValue(preview.effective[id], typeId)?.length;
                        const status =
                          count === undefined
                            ? "подписка удалена"
                            : count === 0
                              ? "0 подключений · пусто"
                              : `подключений: ${count}`;
                        return (
                          <Badge
                            key={typeId}
                            variant="light"
                            color={count === 0 ? "orange" : "gray"}
                          >
                            {named(typeLabels, typeId)} · {status}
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
  request,
  update,
  dismiss,
}: ApplicationState & {
  revision: number;
  provider?: string;
  request: Request;
  update: (result: Application) => Promise<void>;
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
      await update(
        await request<Application>("/apply", provider ? { provider } : {}),
      );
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
                  {ok ? "Применено" : "Ошибка"}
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
