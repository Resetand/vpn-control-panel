import {
  Group,
  NumberInput,
  Paper,
  SimpleGrid,
  Stack,
  Switch,
  TextInput,
  Textarea,
  Title,
} from "@mantine/core";
import { HistoryLink } from "./history";
import { useAdmin, useDraftForm } from "./admin";
import { profileValue, type SubscriptionType } from "./api";
import {
  inboundOptions,
  OrderEditor,
  PageHeading,
  SubscriptionProfileSelect,
  useSubscriptionProfile,
} from "./common";

const fields = {
  profileTitle: "Название профиля",
  profileWebPageUrl: "Страница профиля",
  supportUrl: "Ссылка поддержки",
  subscriptionUserinfo: "Заголовок Subscription-Userinfo",
  happProviderId: "ID провайдера Happ",
} as const;

type SubscriptionTypeEdits = Partial<
  Omit<SubscriptionType, "code" | "label" | "profileUpdateInterval">
> & {
  profileUpdateInterval?: number | string | null;
};

export function SettingsPage() {
  const { state, live, preview } = useAdmin();
  const { subscriptionTypes } = state.config;
  const selection = useSubscriptionProfile(subscriptionTypes);
  const { type, profileId } = selection;
  const catalog = inboundOptions(state.config);
  const initial: { subscriptionTypes: Record<string, SubscriptionTypeEdits> } =
    { subscriptionTypes: {} };
  const form = useDraftForm(
    "settings",
    initial,
    (_value, { subscriptionTypes: edits = {} }) => {
      if (
        Object.values(edits).some(
          (edit) => typeof edit.profileUpdateInterval === "string",
        )
      ) {
        return { issue: "Укажите целое число в интервале обновления профиля." };
      }
      // Clearing the rules clears their policy on save. Keep an explicit switch edit in the draft so typing the rules back preserves it.
      const changes = Object.fromEntries(
        Object.entries(edits).map(([id, { profileUpdateInterval, ...edit }]) => [
          id,
          {
            ...edit,
            ...(typeof profileUpdateInterval !== "string" && { profileUpdateInterval }),
            ...(edit.routing === null && { routingEnable: null }),
          },
        ]),
      );
      return {
        change: { kind: "settings", data: { subscriptionTypes: changes } },
      };
    },
  );

  const selectedEdits = profileValue(form.edits.subscriptionTypes, profileId);
  // A deletion in the same draft can rewrite an explicitly edited list.
  const profile = preview && !form.issue ? type : { ...type, ...selectedEdits };
  // While re-entered rules await a preview, the previous preview may still show the cleared policy.
  const publishedPolicy =
    !preview && !type.routing
      ? profileValue(live.config.subscriptionTypes, profileId)?.routingEnable
      : undefined;

  function updateType(edits: SubscriptionTypeEdits) {
    form.update({
      subscriptionTypes: {
        ...form.edits.subscriptionTypes,
        [profileId]: { ...selectedEdits, ...edits },
      },
    });
  }

  return (
    <>
      <PageHeading
        title="Профили подписок"
        actions={
          <Group gap="sm">
            <HistoryLink filter={{ profileId }}>История профиля</HistoryLink>
            <SubscriptionProfileSelect types={subscriptionTypes} {...selection} />
          </Group>
        }
      />
      <Paper
        withBorder
        p="md"
        component="section"
        aria-labelledby="profile-heading"
      >
        <Stack gap="md">
          <Title order={2} size="h4" id="profile-heading">
            Профиль подписки
          </Title>
          <OrderEditor
            key={profileId}
            title={type.label}
            value={profile.inboundIds}
            catalog={catalog}
            onChange={(inboundIds) =>
              updateType({ inboundIds: inboundIds ?? [] })
            }
          />
          <Textarea
            label="Объявление"
            description="Клиенты увидят при следующем обновлении подписки."
            value={profile.announce ?? ""}
            autosize
            minRows={2}
            onChange={(event) =>
              updateType({ announce: event.currentTarget.value || null })
            }
          />
          <SimpleGrid cols={{ base: 1, md: 2 }}>
            {Object.entries(fields).map(([key, label]) => {
              const field = key as keyof typeof fields;
              return (
                <TextInput
                  key={field}
                  label={label}
                  value={profile[field] ?? ""}
                  onChange={(event) =>
                    updateType({ [field]: event.currentTarget.value || null })
                  }
                />
              );
            })}
            <NumberInput
              label="Интервал обновления профиля"
              value={profile.profileUpdateInterval ?? ""}
              allowDecimal={false}
              allowNegative={false}
              hideControls
              onChange={(value) =>
                updateType({
                  profileUpdateInterval: value === "" ? null : value,
                })
              }
            />
          </SimpleGrid>
          <Textarea
            label="Маршрутизация"
            description="Пустое поле отключает отправку правил маршрутизации."
            value={profile.routing ?? ""}
            autosize
            onChange={(event) =>
              updateType({ routing: event.currentTarget.value || null })
            }
          />
          {profile.routing && (
            <Switch
              label="Включать правила в Happ"
              checked={profile.routingEnable ?? publishedPolicy ?? true}
              onChange={(event) =>
                updateType({ routingEnable: event.currentTarget.checked })
              }
            />
          )}
        </Stack>
      </Paper>
    </>
  );
}
