import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import {
  Alert,
  AppShell,
  Avatar,
  Burger,
  Button,
  Group,
  Loader,
  Menu,
  Modal,
  NavLink,
  Paper,
  PasswordInput,
  Stack,
  Text,
  ThemeIcon,
  Title,
  UnstyledButton,
} from "@mantine/core";
import { useDisclosure } from "@mantine/hooks";
import {
  ChevronDown,
  ChevronRight,
  CircleAlert,
  History as HistoryIcon,
  Layers3,
  LogOut,
  Save,
  Settings2,
  Shield,
  UsersRound,
} from "lucide-react";
import {
  Link,
  matchPath,
  matchRoutes,
  NavLink as RouterNavLink,
  Navigate,
  Route,
  Routes,
  useLocation,
} from "react-router-dom";
import { AdminContext } from "./admin";
import { ApiError, errorMessage, request } from "./api";
import type {
  Application,
  ApplicationState,
  Change,
  Request,
  Session,
  State,
} from "./api";
import { ApplicationReport, SaveDraftDialog } from "./changes";
import { changeKey, showPendingAdditions, useDraftPreview } from "./draft";
import type { Draft, DraftItem } from "./draft";
import { ClientPage, ClientsPage } from "./clients";
import { SettingsPage } from "./settings";
import { HistoryPage } from "./history";
import { inboundOptions, subscriptionTypeLabels } from "./common";

const CatalogPage = lazy(() =>
  import("./catalog").then((module) => ({ default: module.CatalogPage })),
);

const sections = [
  { to: "/clients", label: "Клиенты", icon: UsersRound },
  { to: "/subscription", label: "Подписки", icon: Settings2 },
  { to: "/catalog", label: "Каталог", icon: Layers3 },
  { to: "/history", label: "История", icon: HistoryIcon },
];

function stateRequest(pathname: string, search: string) {
  const params = new URLSearchParams();
  if (matchPath("/history", pathname)) {
    params.set("screen", "history");
    const filters = new URLSearchParams(search);
    const clientId = filters.get("clientId");
    const tag = filters.get("tag");
    if (clientId) params.set("clientId", clientId);
    else if (tag) params.set("tag", tag);
  } else if (matchPath("/catalog", pathname)) {
    params.set("screen", "catalog");
  } else if (matchPath("/subscription", pathname)) {
    params.set("screen", "subscription");
  } else if (matchPath("/clients/actions/new", pathname)) {
    params.set("screen", "client");
  } else {
    const clientId = matchRoutes([{ path: "/clients/:id" }], pathname)?.[0].params.id;
    params.set("screen", clientId === undefined ? "clients" : "client");
    if (clientId !== undefined) params.set("clientId", clientId);
  }
  return `/state?${params}`;
}

function Brand() {
  return (
    <Group gap={10} wrap="nowrap">
      <ThemeIcon size={34} radius={9}>
        <Shield size={18} strokeWidth={2.2} aria-hidden="true" />
      </ThemeIcon>
      <Text fw={700} size="sm" className="brand-text">
        VPN Control Plane
      </Text>
    </Group>
  );
}

function Login({ setSession }: { setSession: (session: Session) => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const form = event.currentTarget;
    const password = new FormData(form).get("password");
    setBusy(true);
    setError("");
    try {
      setSession(await request<Session>("/login", { password }));
      form.reset();
    } catch (failure) {
      setError(
        failure instanceof ApiError && failure.status === 401
          ? "Пароль не подошёл."
          : errorMessage(failure),
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="login-page">
      <Paper className="login-panel" p={32} withBorder>
        <form onSubmit={submit}>
          <Stack gap="lg">
            <Brand />
            <div>
              <Title order={1} className="page-title">
                Вход в панель
              </Title>
              <Text mt={6} size="sm" c="dimmed">
                Используйте пароль владельца.
              </Text>
            </div>
            <input
              name="username"
              autoComplete="username"
              value="owner"
              readOnly
              hidden
            />
            <PasswordInput
              name="password"
              label="Пароль"
              autoComplete="current-password"
              required
              autoFocus
              visibilityToggleButtonProps={{
                "aria-label": "Показать или скрыть пароль",
              }}
            />
            {error && (
              <Alert color="red" icon={<CircleAlert size={16} />} role="alert">
                {error}
              </Alert>
            )}
            <Button type="submit" fullWidth loading={busy}>
              Войти
            </Button>
          </Stack>
        </form>
      </Paper>
    </main>
  );
}

export function App() {
  const [session, setSession] = useState<Session | null>();
  const [error, setError] = useState("");

  const endSession = useCallback(() => setSession(null), []);

  async function checkSession(signal?: AbortSignal) {
    setError("");
    try {
      setSession(
        await request<Session>("/session", undefined, undefined, signal),
      );
    } catch (failure) {
      if (signal?.aborted) return;
      if (failure instanceof ApiError && failure.status === 401)
        setSession(null);
      else setError(errorMessage(failure));
    }
  }

  useEffect(() => {
    const controller = new AbortController();
    void checkSession(controller.signal);
    return () => controller.abort();
  }, []);

  if (error)
    return (
      <CenterPage>
        <Alert color="red" title="Панель недоступна" role="alert">
          <Stack align="start">
            <Text size="sm">{error}</Text>
            <Button onClick={() => void checkSession()}>Повторить</Button>
          </Stack>
        </Alert>
      </CenterPage>
    );
  if (session === undefined)
    return (
      <CenterPage>
        <Loader aria-label="Проверяем сеанс" />
      </CenterPage>
    );
  if (session === null) return <Login setSession={setSession} />;
  return <Console session={session} endSession={endSession} />;
}

function CenterPage({ children }: { children: ReactNode }) {
  return <main className="login-page">{children}</main>;
}

function Console({
  session,
  endSession,
}: {
  session: Session;
  endSession: () => void;
}) {
  const [opened, { toggle, close }] = useDisclosure(false);
  const [loaded, setLoaded] = useState<{ path: string; state: State }>();
  const pendingState = useRef<AbortController | null>(null);
  const [draft, setDraft] = useState<Draft>();
  const [commitOpen, setCommitOpen] = useState(false);
  const [committing, setCommitting] = useState(false);
  const [commitError, setCommitError] = useState("");
  const [discardOpen, setDiscardOpen] = useState(false);
  const [error, setError] = useState("");
  const [operation, setOperation] = useState<{
    change: Change;
    title: string;
    note?: string;
  }>();
  const [recentApplication, setRecentApplication] = useState<Application>();
  const [providerReport, setProviderReport] = useState<{
    result: Application;
    name: string;
  }>();
  const [logoutAll, setLogoutAll] = useState(false);
  const [signingOut, setSigningOut] = useState(false);
  const location = useLocation();
  const statePath = stateRequest(location.pathname, location.search);
  const currentStatePath = useRef(statePath);
  const live = loaded?.path === statePath ? loaded.state : undefined;
  useLayoutEffect(() => {
    currentStatePath.current = statePath;
  }, [statePath]);

  useEffect(() => {
    window.scrollTo(0, 0);
  }, [location.pathname]);

  const activeSection =
    sections.find(({ to }) => location.pathname.startsWith(to)) ?? sections[0];
  const csrfToken = session.csrfToken;
  const requestAdmin: Request = useCallback(
    async <T,>(path: string, body?: object, signal?: AbortSignal) => {
      try {
        return await request<T>(path, body, csrfToken, signal);
      } catch (failure) {
        if (!signal?.aborted && failure instanceof ApiError && failure.status === 401)
          endSession();
        throw failure;
      }
    },
    [csrfToken, endSession],
  );

  const validation = useDraftPreview(draft, requestAdmin);
  const baseState = validation.lastPreview ?? live;
  const state =
    validation.preview ??
    (baseState && validation.envelope
      ? showPendingAdditions(baseState, validation.envelope.changes)
      : baseState);
  const application = publishedApplication(loaded?.state, recentApplication);
  const items = Object.values(draft?.items ?? {});
  const issues = [
    ...new Set(items.flatMap((item) => (item.issue ? [item.issue] : []))),
  ];

  const refresh = useCallback(async () => {
    pendingState.current?.abort();
    const controller = new AbortController();
    pendingState.current = controller;
    const { signal } = controller;
    const path = currentStatePath.current;
    setError("");
    try {
      const state = await requestAdmin<State>(path, undefined, signal);
      if (signal.aborted || path !== currentStatePath.current) return;
      setLoaded({ path, state });
      return state;
    } catch (failure) {
      if (!signal.aborted && path === currentStatePath.current)
        setError(errorMessage(failure));
    }
  }, [requestAdmin]);

  useEffect(() => {
    void refresh();
    return () => pendingState.current?.abort();
  }, [refresh, statePath]);

  useEffect(() => {
    let lastActivity = 0;
    function markActivity(event: Event) {
      if (!event.isTrusted || Date.now() - lastActivity < 60_000) return;
      lastActivity = Date.now();
      void requestAdmin("/session/activity", {}).catch(() => undefined);
    }
    window.addEventListener("pointerdown", markActivity);
    window.addEventListener("keydown", markActivity);
    return () => {
      window.removeEventListener("pointerdown", markActivity);
      window.removeEventListener("keydown", markActivity);
    };
  }, [requestAdmin]);

  async function signOut(all: boolean) {
    setSigningOut(true);
    try {
      await requestAdmin(all ? "/logout-all" : "/logout", {});
      endSession();
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setSigningOut(false);
    }
  }

  const hasDraft = draft !== undefined;
  useEffect(() => {
    if (!hasDraft) return;
    function warn(event: BeforeUnloadEvent) {
      event.preventDefault();
      event.returnValue = "";
    }
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [hasDraft]);

  function put(key: string, item?: DraftItem) {
    if (!live) return;
    const id = draft?.id ?? crypto.randomUUID();
    setDraft((current) => {
      const next = { ...current?.items };
      if (item) next[key] = item;
      else delete next[key];
      return Object.keys(next).length
        ? {
            id: current?.id ?? id,
            revision: current?.revision ?? live.revision,
            items: next,
          }
        : undefined;
    });
    setCommitError("");
  }

  function stage(change: Change, title?: string, note?: string) {
    if (title) setOperation({ change, title, note });
    else put(changeKey(change), { change });
  }

  async function showResult(result: Application) {
    setRecentApplication(result);
    await refresh();
    window.scrollTo(0, 0);
  }

  async function rebase() {
    const latest = await refresh();
    if (!latest) return;
    if (latest.revision === draft?.revision) validation.retry();
    setDraft((current) =>
      current && current.id === draft?.id
        ? { ...current, revision: latest.revision }
        : current,
    );
    setCommitError("");
    setCommitOpen(false);
  }

  async function commit() {
    if (!validation.envelope || !validation.preview || committing) return;
    setCommitting(true);
    setCommitError("");
    try {
      const result = await requestAdmin<Application>("/draft/commit", {
        ...validation.envelope,
        revision: validation.preview.revision,
      });
      await showResult(result);
      setDraft(undefined);
      setCommitOpen(false);
    } catch (failure) {
      setCommitError(errorMessage(failure));
      if (failure instanceof ApiError && failure.status === 409)
        setCommitOpen(false);
    } finally {
      setCommitting(false);
    }
  }

  async function refreshProvider(name: string) {
    const result = await requestAdmin<Application>("/apply", {
      provider: name,
    });
    setProviderReport({ result, name });
    await refresh();
    window.scrollTo(0, 0);
  }

  return (
    <AppShell
      header={{ height: 60 }}
      navbar={{ width: 232, breakpoint: "sm", collapsed: { mobile: !opened } }}
    >
      <a href="#admin-content" className="skip-link">
        Перейти к содержимому
      </a>
      <AppShell.Header className="topbar">
        <Group h="100%" gap="sm" wrap="nowrap">
          <Burger
            opened={opened}
            onClick={toggle}
            hiddenFrom="sm"
            size="sm"
            aria-label={opened ? "Закрыть меню" : "Открыть меню"}
            aria-expanded={opened}
          />
          <Link className="topbar-brand" to="/clients" onClick={close}>
            <Brand />
          </Link>
          <Group className="topbar-section" gap={8} visibleFrom="sm">
            <ChevronRight size={14} aria-hidden="true" />
            {activeSection.label}
          </Group>
        </Group>
        {loaded && (
          <Button
            component={Link}
            to="/history"
            onClick={close}
            variant="subtle"
            color="gray"
            size="compact-sm"
            leftSection={<HistoryIcon size={15} />}
          >
            Версия {loaded.state.revision}
          </Button>
        )}
      </AppShell.Header>
      <AppShell.Navbar p="sm" className="sidebar">
        <nav aria-label="Разделы панели">
          <Stack gap={5}>
            {sections.map(({ to, label, icon: Icon }) => (
              <NavLink
                key={to}
                component={RouterNavLink}
                to={to}
                active={activeSection.to === to}
                onClick={close}
                label={label}
                leftSection={<Icon size={18} aria-hidden="true" />}
                className="section-link"
              />
            ))}
          </Stack>
        </nav>
        <div className="account">
          <Menu position="top-start" width={235} shadow="sm">
            <Menu.Target>
              <UnstyledButton
                className="account-button"
                aria-label="Меню сеанса владельца"
              >
                <Avatar color="ink" size="sm" radius="md">
                  В
                </Avatar>
                <Text size="sm" fw={600} flex={1}>
                  Владелец
                </Text>
                <ChevronDown size={16} aria-hidden="true" />
              </UnstyledButton>
            </Menu.Target>
            <Menu.Dropdown>
              <Menu.Item
                leftSection={<LogOut size={16} />}
                disabled={signingOut}
                onClick={() => void signOut(false)}
              >
                Выйти
              </Menu.Item>
              <Menu.Item
                color="red"
                disabled={signingOut}
                onClick={() => setLogoutAll(true)}
              >
                Завершить все сеансы
              </Menu.Item>
            </Menu.Dropdown>
          </Menu>
        </div>
      </AppShell.Navbar>
      <AppShell.Main
        className={draft ? "main-area has-draft" : "main-area"}
        id="admin-content"
        tabIndex={-1}
      >
        <div className="main-inner">
          {error && (
            <Alert
              mb="lg"
              color="red"
              title="Ошибка"
              role="alert"
              icon={<CircleAlert size={18} />}
            >
              <Group justify="space-between">
                <Text size="sm">{error}</Text>
                <Button
                  size="xs"
                  variant="default"
                  onClick={() => void refresh()}
                >
                  Обновить
                </Button>
              </Group>
            </Alert>
          )}
          {application &&
            (application.status === "partial" ||
              application.status === "unverified" ||
              (application.status === "complete" &&
                recentApplication?.revision === application.revision)) && (
              <ApplicationReport
                {...application}
                request={requestAdmin}
                update={showResult}
                dismiss={
                  application.status === "complete"
                    ? () => setRecentApplication(undefined)
                    : undefined
                }
              />
            )}
          {providerReport && (
            <ApplicationReport
              key={providerReport.name}
              revision={providerReport.result.revision}
              {...applicationFromResponse(providerReport.result)}
              provider={providerReport.name}
              request={requestAdmin}
              dismiss={() => setProviderReport(undefined)}
              update={async (result) => {
                setProviderReport({ result, name: providerReport.name });
                await refresh();
              }}
            />
          )}
          {state && live ? (
            <AdminContext.Provider
              value={{
                state,
                preview: validation.preview,
                live,
                request: requestAdmin,
                draft,
                put,
                stage,
                refreshProvider,
              }}
            >
              <Routes>
                <Route index element={<Navigate to="/clients" replace />} />
                <Route path="clients" element={<ClientsPage />} />
                <Route
                  path="clients/actions/new"
                  element={<ClientPage creating />}
                />
                <Route
                  path="clients/:id"
                  element={<ClientPage key={location.pathname} />}
                />
                <Route path="subscription" element={<SettingsPage />} />
                <Route
                  path="catalog"
                  element={
                    <Suspense
                      fallback={<Loader aria-label="Загружаем каталог" />}
                    >
                      <CatalogPage />
                    </Suspense>
                  }
                />
                <Route
                  path="history"
                  element={<HistoryPage key={location.search} />}
                />
                <Route
                  path="*"
                  element={
                    <Alert title="Страница не найдена">
                      <Button component={Link} to="/clients" variant="light">
                        К списку клиентов
                      </Button>
                    </Alert>
                  }
                />
              </Routes>
            </AdminContext.Provider>
          ) : (
            !error && <Loader aria-label="Загружаем конфигурацию" />
          )}
        </div>
      </AppShell.Main>
      {draft && (
        <aside className="draft-bar" aria-label="Черновик изменений">
          <Stack gap={4}>
            <Text size="sm" fw={650}>
              Черновик · {items.length}
            </Text>
            {issues.length > 0 && (
              <Text size="xs" c="dimmed">
                {issues.join(" ")}
              </Text>
            )}
            {validation.preview?.changes.length === 0 && !issues.length && (
              <Text size="xs" c="dimmed">
                Конфигурация уже совпадает с черновиком.
              </Text>
            )}
            {(validation.error !== undefined || commitError) && (
              <Text size="xs" c="red">
                {commitError || errorMessage(validation.error)}
              </Text>
            )}
          </Stack>
          <Group gap="xs">
            <Button variant="default" onClick={() => setDiscardOpen(true)}>
              Сбросить
            </Button>
            {validation.retryable && (
              <Button variant="default" onClick={validation.retry}>
                Повторить проверку
              </Button>
            )}
            {(validation.conflict || commitError) && (
              <Button variant="default" onClick={() => void rebase()}>
                Обновить данные
              </Button>
            )}
            <Button
              leftSection={<Save size={16} />}
              onClick={() => setCommitOpen(true)}
              disabled={
                issues.length > 0 ||
                !validation.preview ||
                validation.preview.changes.length === 0
              }
              loading={validation.pending}
            >
              Сохранить изменения
            </Button>
          </Group>
        </aside>
      )}
      {commitOpen && validation.preview && state && live && (
        <SaveDraftDialog
          preview={validation.preview}
          busy={committing}
          error={commitError}
          names={{
            ...validation.preview.previousNames,
            ...Object.fromEntries(
              [...inboundOptions(live.config), ...inboundOptions(state.config)]
                .map((option) => [option.value, option.name]),
            ),
          }}
          previousTypeLabels={
            validation.preview.previousTypeLabels ??
            subscriptionTypeLabels(live.config.subscriptionTypes)
          }
          close={() => {
            setCommitOpen(false);
            setCommitError("");
          }}
          save={() => void commit()}
        />
      )}
      {operation && (
        <Modal
          opened
          onClose={() => setOperation(undefined)}
          title={operation.title}
          closeButtonProps={{ "aria-label": "Закрыть" }}
        >
          {operation.note && <Text size="sm">{operation.note}</Text>}
          <Group justify="end" mt="md">
            <Button variant="default" onClick={() => setOperation(undefined)}>
              Отмена
            </Button>
            <Button
              onClick={() => {
                stage(operation.change);
                setOperation(undefined);
              }}
            >
              Добавить в черновик
            </Button>
          </Group>
        </Modal>
      )}
      <Modal
        opened={discardOpen}
        onClose={() => setDiscardOpen(false)}
        title="Сбросить черновик?"
        closeButtonProps={{ "aria-label": "Закрыть" }}
      >
        <Text size="sm">
          Несохранённые изменения во всех разделах будут сброшены.
        </Text>
        <Group justify="end" mt="md">
          <Button variant="default" onClick={() => setDiscardOpen(false)}>
            Отмена
          </Button>
          <Button
            color="red"
            onClick={() => {
              setDraft(undefined);
              setCommitError("");
              setDiscardOpen(false);
            }}
          >
            Сбросить черновик
          </Button>
        </Group>
      </Modal>
      <Modal
        opened={logoutAll}
        onClose={() => setLogoutAll(false)}
        title="Завершить все сеансы?"
        closeButtonProps={{ "aria-label": "Закрыть" }}
      >
        <Text size="sm">
          Для доступа к панели на каждом устройстве потребуется заново ввести
          пароль.
        </Text>
        {error && (
          <Alert mt="md" color="red" role="alert">
            {error}
          </Alert>
        )}
        <Group mt="lg" justify="end">
          <Button variant="default" onClick={() => setLogoutAll(false)}>
            Отмена
          </Button>
          <Button
            color="red"
            loading={signingOut}
            onClick={() => void signOut(true)}
          >
            Завершить все сеансы
          </Button>
        </Group>
      </Modal>
    </AppShell>
  );
}

function applicationFromResponse(result: Application): ApplicationState {
  const results = result.application;
  const status =
    result.applicationStatus ??
    (results.some((row) => !row.ok)
      ? "partial"
      : results.length
        ? "complete"
        : "not_requested");
  return { results, status };
}

function publishedApplication(
  live: State | undefined,
  recent: Application | undefined,
) {
  if (recent && (!live || recent.revision > live.revision))
    return { revision: recent.revision, ...applicationFromResponse(recent) };
  if (!live?.application) return undefined;
  return { revision: live.revision, ...live.application };
}
