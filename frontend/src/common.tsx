import { useState } from "react";
import type { ReactNode } from "react";
import {
  ActionIcon,
  Alert,
  Button,
  Group,
  NativeSelect,
  Select,
  Stack,
  Text,
  Title,
} from "@mantine/core";
import { CircleAlert, Copy, ListFilter, Plus } from "lucide-react";
import { useSearchParams } from "react-router-dom";
import type { Client, Configuration, Node, SubscriptionTypes } from "./api";
import { SortableConnections } from "./SortableConnections";

export function PageHeading({
  title,
  description,
  actions,
  back,
}: {
  title: string;
  description?: string;
  actions?: ReactNode;
  back?: ReactNode;
}) {
  return (
    <header className="page-heading">
      {back && <div className="heading-back">{back}</div>}
      <Group justify="space-between" align="end" gap="md">
        <div>
          <Title order={1} className="page-title">
            {title}
          </Title>
          {description && (
            <Text size="sm" c="dimmed" mt={5}>
              {description}
            </Text>
          )}
        </div>
        {actions && <Group gap="sm">{actions}</Group>}
      </Group>
    </header>
  );
}

export function Empty({
  title,
  children,
}: {
  title: string;
  children?: ReactNode;
}) {
  return (
    <div className="empty-state">
      <ListFilter size={21} strokeWidth={1.6} aria-hidden="true" />
      <Text fw={600}>{title}</Text>
      {children && (
        <Text size="sm" c="dimmed">
          {children}
        </Text>
      )}
    </div>
  );
}

export function Notice({ children }: { children: ReactNode }) {
  return (
    <Alert color="red" role="alert" icon={<CircleAlert size={17} />}>
      {children}
    </Alert>
  );
}

export function CodeTag({ children }: { children: ReactNode }) {
  return <span className="code-tag">{children}</span>;
}

export function CopyLink({ value }: { value: string }) {
  const [message, setMessage] = useState("");
  return (
    <Stack gap={6}>
      <Text fw={650} size="sm">Ссылка подписки</Text>
      <div className="copy-link">
        <code>{value}</code>
        <ActionIcon
          type="button"
          variant="default"
          size={35}
          aria-label="Скопировать ссылку"
          onClick={async () => {
            try {
              await navigator.clipboard.writeText(value);
              setMessage("Ссылка скопирована");
            } catch {
              setMessage(
                "Автоматическое копирование недоступно. Выделите и скопируйте ссылку вручную.",
              );
            }
          }}
        >
          <Copy size={16} />
        </ActionIcon>
      </div>
      {message && (
        <Text role="status" size="xs">
          {message}
        </Text>
      )}
    </Stack>
  );
}

export function useSubscriptionProfile(types: SubscriptionTypes) {
  const [params, setParams] = useSearchParams();
  const requested = params.get("profileId");
  const defaultProfileId = Object.entries(types).find(([, profile]) => profile.code === "default")?.[0]
    ?? Object.keys(types)[0];
  const profileId =
    requested && Object.hasOwn(types, requested)
      ? requested
      : defaultProfileId;

  function select(nextProfileId: string) {
    const next = new URLSearchParams(params);
    if (nextProfileId === defaultProfileId) next.delete("profileId");
    else next.set("profileId", nextProfileId);
    setParams(next, { replace: true });
  }

  return {
    profileId,
    type: types[profileId],
    select,
    path: (base: string) => subscriptionProfilePath(base, profileId),
  };
}

export function subscriptionProfilePath(path: string, profileId: string) {
  return `${path}?${new URLSearchParams({ profileId })}`;
}

export function subscriptionProfileLabels(types: SubscriptionTypes) {
  return Object.fromEntries(
    Object.entries(types).map(([profileId, { label }]) => [profileId, label]),
  );
}

export function SubscriptionProfileSelect({
  types,
  profileId,
  select,
}: {
  types: SubscriptionTypes;
  profileId: string;
  select: (profileId: string) => void;
}) {
  return (
    <NativeSelect
      className="subscription-type"
      size="sm"
      aria-label="Профиль"
      value={profileId}
      data={Object.entries(types).map(([value, { label }]) => ({
        value,
        label,
      }))}
      onChange={(event) => select(event.currentTarget.value)}
    />
  );
}

export function inboundOptions(config: Configuration) {
  return [
    ...config.nodes.flatMap((node) => node.inbounds),
    ...config.externalInbounds,
  ].map(({ id, label }) => ({ value: id, label }));
}

export function clientName(client: Client) {
  return client.comment || client.xuiEmail || "Новый клиент";
}

export function nodeName(node: Node) {
  return node.label || node.host;
}

export function entityNames(config: Configuration): Record<string, string> {
  return Object.fromEntries([
    ...inboundOptions(config).map(({ value, label }) => [value, label]),
    ...config.clients.map((client) => [client.id, clientName(client)]),
    ...config.nodes.map((node) => [node.id, nodeName(node)]),
    ...config.externalSubscriptions.map(({ id, name }) => [id, name]),
  ]);
}

export type InboundOption = ReturnType<typeof inboundOptions>[number];

export function OrderEditor({
  title,
  value,
  inherited,
  catalog,
  onChange,
}: {
  title: string;
  value: string[] | null;
  inherited?: string[];
  catalog: InboundOption[];
  onChange: (value: string[] | null) => void;
}) {
  const inheritedMode = value === null;
  const inboundIds = value ?? inherited ?? [];
  const modes = [
    { value: "inherited", label: "Как в профиле" },
    { value: "custom", label: "Настроить для клиента" },
  ];

  return (
    <Stack gap="sm">
      <Title order={3} size="h5">
        Подключения
      </Title>
      {inherited !== undefined && (
        <Select
          aria-label={`Режим: ${title}`}
          value={inheritedMode ? "inherited" : "custom"}
          data={modes}
          allowDeselect={false}
          onChange={(mode) => onChange(mode === "custom" ? [...inboundIds] : null)}
        />
      )}
      {inboundIds.length === 0 ? (
        <Text size="sm" c="dimmed" className="empty-order">
          Набор пуст
        </Text>
      ) : (
        <SortableConnections
          title={title}
          editable={!inheritedMode}
          items={inboundIds.map((id) => ({
            id,
            name: catalog.find((option) => option.value === id)?.label ?? id,
          }))}
          onChange={onChange}
        />
      )}
      {!inheritedMode && (
        <Select
          aria-label={`Добавить подключение: ${title}`}
          placeholder="Добавить подключение"
          value={null}
          searchable
          leftSection={<Plus size={16} />}
          data={catalog.filter((option) => !inboundIds.includes(option.value))}
          nothingFoundMessage="Нет доступных подключений"
          onChange={(id) => {
            if (id !== null) onChange([...inboundIds, id]);
          }}
        />
      )}
    </Stack>
  );
}

export function FormActions({
  cancel,
  text = "Проверить изменения",
  disabled,
  busy,
}: {
  cancel: () => void;
  text?: string;
  disabled?: boolean;
  busy?: boolean;
}) {
  return (
    <Group justify="end">
      <Button variant="default" disabled={busy} onClick={cancel}>
        Отмена
      </Button>
      <Button disabled={disabled} loading={busy} type="submit">
        {text}
      </Button>
    </Group>
  );
}
