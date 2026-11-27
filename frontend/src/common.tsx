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
import type { Configuration, SubscriptionTypes } from "./api";
import { SortableConnections } from "./SortableConnections";

const defaultSubscriptionType = "default";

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

export function useSubscriptionType(types: SubscriptionTypes) {
  const [params, setParams] = useSearchParams();
  const requested = params.get("typeId");
  const typeId =
    requested && Object.hasOwn(types, requested)
      ? requested
      : defaultSubscriptionType;

  function select(nextTypeId: string) {
    const next = new URLSearchParams(params);
    if (nextTypeId === defaultSubscriptionType) next.delete("typeId");
    else next.set("typeId", nextTypeId);
    setParams(next, { replace: true });
  }

  return {
    typeId,
    type: types[typeId],
    select,
    path: (base: string) => subscriptionTypePath(base, typeId),
  };
}

export function subscriptionTypePath(path: string, typeId: string) {
  return `${path}?${new URLSearchParams({ typeId })}`;
}

export function subscriptionTypeLabels(types: SubscriptionTypes) {
  return Object.fromEntries(
    Object.entries(types).map(([typeId, { label }]) => [typeId, label]),
  );
}

export function SubscriptionTypeSelect({
  types,
  typeId,
  select,
}: {
  types: SubscriptionTypes;
  typeId: string;
  select: (typeId: string) => void;
}) {
  return (
    <NativeSelect
      className="subscription-type"
      size="sm"
      aria-label="Тип подписки"
      value={typeId}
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
  ].map(({ tag, label }) => ({
    value: tag,
    label: `${label} · ${tag}`,
    name: label,
  }));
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
  const tags = value ?? inherited ?? [];
  const modes = [
    { value: "inherited", label: "Общий набор" },
    { value: "custom", label: "Свой набор" },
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
          onChange={(mode) => onChange(mode === "custom" ? [...tags] : null)}
        />
      )}
      {tags.length === 0 ? (
        <Text size="sm" c="dimmed" className="empty-order">
          Набор пуст
        </Text>
      ) : (
        <SortableConnections
          title={title}
          editable={!inheritedMode}
          items={tags.map((tag) => ({
            tag,
            name: catalog.find((option) => option.value === tag)?.name ?? tag,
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
          data={catalog.filter((option) => !tags.includes(option.value))}
          nothingFoundMessage="Нет доступных подключений"
          onChange={(tag) => {
            if (tag !== null) onChange([...tags, tag]);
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
