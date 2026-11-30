import assert from 'node:assert/strict';
import { after, afterEach, before, test } from 'node:test';
import { setTimeout } from 'node:timers/promises';
import { JSDOM } from 'jsdom';
import { createServer } from 'vite';

const clientId = '8f4037b8-2451-4dbd-83e0-92d6c63e53fe';
const inboundA = '48646f3f-d5de-4bec-95a2-91406ed373bb';
const inboundB = 'cee40fd1-6b25-4e89-a883-d8c58baea1df';
const mainProfileId = 'abba9f05-84c8-44e0-8199-b4c3fa181e43';
const abroadProfileId = '3ab2c5f4-37d2-480c-9ee7-718c608a8ed8';
const travelProfileId = '07128489-b0ff-4213-ad10-9c381b8d2dc8';
const archivedProfileId = 'a2bd9055-4b25-49c3-a3f3-93574a6813f1';
const feedId = 'ede07733-1919-42e0-ad2c-d065a2f6e6fc';

function effective({ clients, subscriptionTypes }) {
  return Object.fromEntries(clients.map(client => [client.id,
    Object.fromEntries(Object.entries(subscriptionTypes).map(([profileId, type]) => [profileId, client.subscriptionInbounds?.[profileId] ?? type.inboundIds]))]));
}

function state({ revision = 1, mainInbounds = [inboundA], abroadInbounds = [inboundA], travelInbounds = [inboundB], announce = 'Текущее объявление', title = 'Профиль', client = {}, application } = {}) {
  const result = {
    revision,
    config: {
      nodes: [], externalSubscriptions: [],
      externalInbounds: [{ id: inboundA, label: 'Узел А' }, { id: inboundB, label: 'Узел Б' }],
      clients: [{ id: clientId, xuiEmail: 'device', comment: 'Устройство', ...client }],
      subscriptionTypes: {
        [mainProfileId]: { code: 'default', label: 'Основная', inboundIds: mainInbounds, profileTitle: title, announce },
        [abroadProfileId]: { code: 'abroad', label: 'Abroad', inboundIds: abroadInbounds },
        [travelProfileId]: { code: 'travel', label: 'В поездку', inboundIds: travelInbounds },
      },
    },
    links: {}, resolved: {}, matches: {},
    application: application ?? { status: 'complete', results: [] },
  };
  return { ...result, effective: effective(result.config) };
}

function preview(published, affected = []) {
  return { ...published, changes: [{ path: ['subscriptionTypes', mainProfileId, 'announce'], before: 'Было', after: 'Стало' }], affected };
}

let dom, vite, react, router, mantine, createRoot, App, SaveDraftDialog, SettingsPage, ClientPage, CatalogPage, AdminContext, root;
const transport = globalThis.fetch;

before(async () => {
  dom = new JSDOM('<!doctype html><html lang="ru"><head><base href="/admin/"></head><body></body></html>', { url: 'https://admin.example.test/' });
  const { window } = dom;
  for (const name of ['window', 'document', 'navigator', 'HTMLElement', 'HTMLInputElement', 'Element', 'Node', 'Document', 'ShadowRoot', 'AbortController', 'AbortSignal', 'CustomEvent', 'FormData', 'MutationObserver', 'getComputedStyle']) {
    Object.defineProperty(globalThis, name, { configurable: true, value: name === 'window' ? window : window[name] });
  }
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  window.scrollTo = () => {};
  window.HTMLElement.prototype.scrollIntoView = () => {};
  window.matchMedia = query => ({ matches: false, media: query, addEventListener() {}, removeEventListener() {} });
  globalThis.ResizeObserver = window.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };
  globalThis.requestAnimationFrame = window.requestAnimationFrame = callback => window.setTimeout(callback, 0);
  globalThis.cancelAnimationFrame = window.cancelAnimationFrame = id => window.clearTimeout(id);

  [react, router, mantine, { createRoot }] = await Promise.all([
    import('react'), import('react-router-dom'), import('@mantine/core'), import('react-dom/client'),
  ]);
  vite = await createServer({ configFile: false, server: { middlewareMode: true, ws: false }, appType: 'custom' });
  ({ App } = await vite.ssrLoadModule('/src/app.tsx'));
  ({ SaveDraftDialog } = await vite.ssrLoadModule('/src/changes.tsx'));
  ({ SettingsPage } = await vite.ssrLoadModule('/src/settings.tsx'));
  ({ ClientPage } = await vite.ssrLoadModule('/src/clients.tsx'));
  ({ CatalogPage } = await vite.ssrLoadModule('/src/catalog.tsx'));
  ({ AdminContext } = await vite.ssrLoadModule('/src/admin.ts'));
});

afterEach(async () => {
  if (root) await react.act(async () => root.unmount());
  root = undefined;
  document.body.replaceChildren();
  delete navigator.clipboard;
  globalThis.fetch = transport;
});

after(async () => {
  await vite?.close();
  dom?.window.close();
});

async function render(component, pathname = '/subscription') {
  const container = document.createElement('div');
  document.body.append(container);
  root = createRoot(container);
  await react.act(async () => root.render(react.createElement(mantine.MantineProvider, {},
    react.createElement(router.MemoryRouter, { initialEntries: [pathname] }, component),
  )));
}

function field(label) {
  const element = [...document.querySelectorAll('label')].find(item => item.textContent.trim().replace(/\s*\*$/, '') === label);
  assert.ok(element?.control, `Field ${label} not found`);
  return element.control;
}

function button(label, scope = document) {
  const element = [...scope.querySelectorAll('button')].find(item => item.textContent.trim() === label);
  assert.ok(element, `Button ${label} not found`);
  return element;
}

async function fill(label, value) {
  const element = field(label);
  await react.act(async () => {
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(element), 'value').set.call(element, value);
    element.dispatchEvent(new dom.window.Event('input', { bubbles: true }));
  });
}

function typeSelect() {
  return document.querySelector('select[aria-label="Профиль"]');
}

async function chooseType(profileId) {
  const select = typeSelect();
  assert.ok(select.querySelector(`option[value="${profileId}"]`));
  await react.act(async () => {
    select.value = profileId;
    select.dispatchEvent(new dom.window.Event('change', { bubbles: true }));
  });
}

async function clickLabel(label) {
  const element = document.querySelector(`[aria-label="${label}"]`);
  assert.ok(element, `Control ${label} not found`);
  await react.act(async () => element.click());
}

async function chooseMode(typeLabel, mode) {
  await clickLabel(`Режим: ${typeLabel}`);
  const option = await waitFor(() => {
    const item = [...document.querySelectorAll('[role="option"]')].find(element => element.textContent === mode);
    assert.ok(item, `Mode ${mode} not found`);
    return item;
  });
  await react.act(async () => option.click());
}

async function waitFor(assertion) {
  const deadline = Date.now() + 3000;
  for (;;) {
    try { return assertion(); } catch (error) {
      if (Date.now() >= deadline) throw error;
      await react.act(async () => setTimeout(25));
    }
  }
}

function mockApi(handler) {
  globalThis.fetch = async (url, options) => {
    const endpoint = new URL(url, 'https://admin.example.test');
    const path = endpoint.pathname.replace(/^\/admin\/api/, '');
    const data = options.body === undefined ? undefined : JSON.parse(options.body);
    if (path === '/session') return Response.json({ csrfToken: 'test-token' });
    return handler(path, data, endpoint.searchParams, options.signal);
  };
}

test('after a conflict, the draft keeps edits for one type and follows the new defaults for untouched fields', async () => {
  let published = state();
  let submitted;
  let conflicting = false;
  mockApi((path, data) => {
    if (path === '/state') return Response.json(published);
    assert.equal(path, '/draft/preview');
    submitted = data;
    if (conflicting && data.revision === 1) return Response.json({}, { status: 409 });
    return Response.json(projectDraft(published, data.changes));
  });
  await render(react.createElement(App));
  await waitFor(() => assert.equal(field('Объявление').value, 'Текущее объявление'));
  await fill('Объявление', 'Моя локальная правка');
  await waitFor(() => assert.equal(submitted?.revision, 1));
  await chooseType(travelProfileId);
  await fill('Название профиля', 'Моё название поездки');
  await chooseType(mainProfileId);
  published = state({ revision: 2, mainInbounds: [inboundB], travelInbounds: [inboundA, inboundB], title: 'Чужое новое название' });
  conflicting = true;
  await fill('Объявление', 'Вторая локальная правка');
  await waitFor(() => button('Обновить данные'));
  await react.act(async () => button('Обновить данные').click());
  await waitFor(() => assert.equal(submitted.revision, 2));
  assert.equal(field('Объявление').value, 'Вторая локальная правка');
  assert.equal(field('Название профиля').value, 'Чужое новое название');
  assert.match(document.body.textContent, /Узел Б/);
  await chooseType(travelProfileId);
  assert.equal(field('Название профиля').value, 'Моё название поездки');
  assert.deepEqual([...document.querySelectorAll('ol[aria-label="В поездку"] li .order-name p')].map(item => item.textContent), ['Узел А', 'Узел Б']);
  await chooseType(mainProfileId);
  await fill('Объявление', 'Правка после конфликта');
  await waitFor(() => assert.deepEqual(submitted.changes, [{
    kind: 'settings', data: {
      subscriptionTypes: {
        [mainProfileId]: { announce: 'Правка после конфликта' },
        [travelProfileId]: { profileTitle: 'Моё название поездки' },
      },
    },
  }]));
  assert.doesNotMatch(document.body.textContent, /Сохранить изменения\?/);
});

test('a second conflict during rebase retains the draft and requires review before the next commit', async () => {
  let published = state();
  let latestPreview;
  mockApi((path, data) => {
    if (path === '/state') return Response.json(published);
    assert.equal(path, '/draft/preview');
    latestPreview = data;
    return Response.json({}, { status: 409 });
  });
  await render(react.createElement(App));
  await waitFor(() => field('Объявление'));
  await fill('Объявление', 'Мой черновик');
  await waitFor(() => button('Обновить данные'));
  published = state({ revision: 2, announce: 'Другая правка' });
  await react.act(async () => button('Обновить данные').click());
  await waitFor(() => {
    assert.equal(latestPreview.revision, 2);
    button('Обновить данные');
  });
  assert.equal(field('Объявление').value, 'Мой черновик');
  assert.equal(button('Сохранить изменения').disabled, true);
  assert.doesNotMatch(document.body.textContent, /Сохранить изменения\?/);
});

function draftScreen(Component, projected, draft = undefined, pathname) {
  const context = {
    state: projected,
    preview: preview(projected),
    live: state(),
    draft,
    put() {}, stage() {}, refreshProvider: async () => {},
  };
  const content = pathname ? react.createElement(router.Routes, {},
    react.createElement(router.Route, { path: '/clients/:id', element: react.createElement(Component) })) : react.createElement(Component);
  return react.createElement(AdminContext.Provider, { value: context }, content);
}

test('settings show the projected restore and an explicitly edited list rewritten by a cascade', async () => {
  const restore = state({ mainInbounds: [inboundB], announce: 'Объявление из восстановления' });
  const draft = { revision: 1, items: { settings: { fields: { subscriptionTypes: { [mainProfileId]: { inboundIds: [inboundA, inboundB] } } } } } };
  await render(draftScreen(SettingsPage, restore, draft));
  assert.equal(field('Объявление').value, 'Объявление из восстановления');
  const ordered = document.querySelector('ol[aria-label="Основная"]');
  assert.match(ordered.textContent, /Узел Б/);
  assert.doesNotMatch(ordered.textContent, /Узел А/);
});

test('the complete profile follows the selected subscription type', async () => {
  const published = state();
  Object.assign(published.config.subscriptionTypes[mainProfileId], {
    profileWebPageUrl: 'https://vpn.test/main', supportUrl: 'https://vpn.test/support',
    subscriptionUserinfo: 'total=100', happProviderId: 'main-provider', profileUpdateInterval: 15,
  });
  Object.assign(published.config.subscriptionTypes[travelProfileId], {
    profileTitle: 'Поездка', announce: 'Информация для поездки', profileWebPageUrl: 'https://vpn.test/travel',
    supportUrl: 'https://vpn.test/help-travel', subscriptionUserinfo: 'total=200', happProviderId: 'travel-provider', profileUpdateInterval: 30,
  });
  let submitted;
  mockApi((path, data) => {
    if (path === '/state') return Response.json(published);
    assert.equal(path, '/draft/preview');
    submitted = data.changes;
    return Response.json(projectDraft(published, submitted));
  });
  await render(react.createElement(App));
  await waitFor(() => assert.equal(field('Интервал обновления профиля').value, '15'));
  await chooseType(travelProfileId);
  assert.deepEqual(['Название профиля', 'Объявление', 'Страница профиля', 'Ссылка поддержки', 'Заголовок Subscription-Userinfo',
    'ID провайдера Happ', 'Интервал обновления профиля'].map(label => field(label).value), [
    'Поездка', 'Информация для поездки', 'https://vpn.test/travel', 'https://vpn.test/help-travel',
    'total=200', 'travel-provider', '30',
  ]);
  assert.doesNotMatch(document.body.textContent, /Общие настройки подписок/);
  await fill('Страница профиля', 'https://vpn.test/new-travel');
  await fill('Интервал обновления профиля', '40');
  await chooseType(mainProfileId);
  assert.equal(field('Страница профиля').value, 'https://vpn.test/main');
  assert.equal(field('Интервал обновления профиля').value, '15');
  await waitFor(() => assert.deepEqual(submitted, [{ kind: 'settings', data: { subscriptionTypes: {
    [travelProfileId]: { profileWebPageUrl: 'https://vpn.test/new-travel', profileUpdateInterval: 40 },
  } } }]));
});

test('clearing routing also clears its dependent switch in the same edit', async () => {
  const published = state();
  const routing = 'happ://routing/add/example';
  published.config.subscriptionTypes[mainProfileId].routing = routing;
  Object.assign(published.config.subscriptionTypes[travelProfileId], { routing, routingEnable: false });
  published.config.subscriptionTypes[abroadProfileId].routingEnable = false;
  let submitted;
  mockApi((path, data) => {
    if (path === '/state') return Response.json(published);
    assert.equal(path, '/draft/preview');
    submitted = data.changes;
    return Response.json(projectDraft(published, submitted));
  });
  await render(react.createElement(App));
  await waitFor(() => assert.equal(field('Включать правила в Happ').checked, true));
  await chooseType(travelProfileId);
  assert.equal(field('Включать правила в Happ').checked, false);
  await fill('Маршрутизация', '');
  assert.doesNotMatch(document.body.textContent, /Включать правила в Happ/);
  await waitFor(() => assert.equal(submitted?.[0].data.subscriptionTypes[travelProfileId].routingEnable, null));
  await fill('Маршрутизация', routing);
  assert.equal(field('Включать правила в Happ').checked, false);
  await waitFor(() => assert.deepEqual(submitted[0].data.subscriptionTypes[travelProfileId], { routing }));
  await fill('Маршрутизация', '');
  await chooseType(abroadProfileId);
  assert.doesNotMatch(document.body.textContent, /Включать правила в Happ/);
  await fill('ID провайдера Happ', 'abroad-provider');
  await waitFor(() => assert.deepEqual(submitted, [{ kind: 'settings', data: { subscriptionTypes: {
    [travelProfileId]: { routing: null, routingEnable: null }, [abroadProfileId]: { happProviderId: 'abroad-provider' },
  } } }]));
});

test('client inputs show comment and ordered connections from the restoration draft', async () => {
  const restore = state({ client: { comment: 'Восстановленный комментарий', subscriptionInbounds: { [mainProfileId]: [inboundB], [abroadProfileId]: [] } } });
  await render(draftScreen(ClientPage, restore, undefined, `/clients/${clientId}`), `/clients/${clientId}`);
  assert.equal(field('Название клиента').value, 'Восстановленный комментарий');
  const ordered = document.querySelector('ol[aria-label="Основная"]');
  assert.match(ordered.textContent, /Узел Б/);
  assert.doesNotMatch(ordered.textContent, /Узел А/);
  assert.doesNotMatch(document.body.textContent, /Набор пуст/);
  await chooseType(abroadProfileId);
  assert.match(document.body.textContent, /Набор пуст/);
  assert.equal(field('Название клиента').value, 'Восстановленный комментарий');
});

test('the confirmation distinguishes empty and non-empty affected subscription profiles', async () => {
  const projected = state({ mainInbounds: [], travelInbounds: [inboundA, inboundB] });
  await render(react.createElement(SaveDraftDialog, {
    preview: preview(projected, [{ id: clientId, profiles: [mainProfileId, travelProfileId] }]),
    names: {}, busy: false, close() {}, save() {},
  }));
  await waitFor(() => {
    assert.match(document.body.textContent, /Основная · 0 подключений · пусто/);
    assert.match(document.body.textContent, /В поездку · подключений: 2/);
    assert.doesNotMatch(document.body.textContent, /Abroad/);
  });
});

test('the selected type controls the list, card link and delivery check', async () => {
  const published = state({ client: { subscriptionInbounds: { [travelProfileId]: [] } } });
  published.links[clientId] = { [mainProfileId]: 'https://vpn.test/main', [abroadProfileId]: 'https://vpn.test/abroad', [travelProfileId]: 'https://vpn.test/travel' };
  const checks = [];
  let copied;
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: async text => { copied = text; } } });
  mockApi((path, _, params) => {
    if (path === '/state') return Response.json(published);
    assert.equal(path, `/clients/${clientId}/delivery`);
    checks.push(params.get('profileId'));
    return Response.json({ url: published.links[clientId][travelProfileId], labels: ['Доставленное подключение'], missing: [] });
  });
  await render(react.createElement(App), '/clients');
  await waitFor(() => assert.equal(typeSelect()?.selectedOptions[0].textContent, 'Основная'));
  assert.deepEqual([...document.querySelectorAll('thead th')].map(cell => cell.textContent), ['Клиент', 'Подключения', '']);
  await chooseType(travelProfileId);
  assert.match(document.querySelector('tbody').textContent, /0Настроен для клиента/);
  await clickLabel('Открыть Устройство');
  assert.equal(typeSelect().value, travelProfileId);
  assert.deepEqual([...document.querySelectorAll('.copy-link code')].map(item => item.textContent), [published.links[clientId][travelProfileId]]);
  await clickLabel('Скопировать ссылку');
  assert.equal(copied, published.links[clientId][travelProfileId]);
  await react.act(async () => button('Проверить подписку').click());
  await waitFor(() => assert.match(document.body.textContent, /Доставленное подключение/));
  assert.deepEqual(checks, [travelProfileId]);
  await chooseType(abroadProfileId);
  assert.deepEqual([...document.querySelectorAll('.copy-link code')].map(item => item.textContent), [published.links[clientId][abroadProfileId]]);
  assert.doesNotMatch(document.body.textContent, /Доставленное подключение/);
  const back = document.querySelector('.heading-back a');
  await react.act(async () => back.click());
  assert.equal(typeSelect().value, abroadProfileId);
});

test('a delayed copy and delivery check stay with their original type when switching the card', async () => {
  const published = state();
  published.links[clientId] = { [mainProfileId]: 'https://vpn.test/main', [travelProfileId]: 'https://vpn.test/travel' };
  let completeCopy, completeDelivery;
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: () => new Promise(resolve => { completeCopy = resolve; }) } });
  mockApi((path, _, params) => {
    if (path === '/state') return Response.json(published);
    assert.equal(path, `/clients/${clientId}/delivery`);
    assert.equal(params.get('profileId'), travelProfileId);
    return new Promise(resolve => { completeDelivery = resolve; });
  });
  await render(react.createElement(App), `/clients/${clientId}?profileId=${travelProfileId}`);
  await waitFor(() => assert.ok(document.querySelector('.copy-link code')));
  await clickLabel('Скопировать ссылку');
  await react.act(async () => button('Проверить подписку').click());
  await chooseType(mainProfileId);
  assert.deepEqual([...document.querySelectorAll('.copy-link code')].map(item => item.textContent), [published.links[clientId][mainProfileId]]);
  await react.act(async () => {
    completeCopy();
    completeDelivery(Response.json({ url: published.links[clientId][travelProfileId], labels: ['Запоздалый результат'], missing: [] }));
  });
  assert.doesNotMatch(document.body.textContent, /Ссылка скопирована|Запоздалый результат/);
});

function projectDraft(published, changes) {
  const projected = structuredClone(published);
  for (const { kind, data, id } of changes) {
    if (kind === 'settings') {
      for (const [profileId, fields] of Object.entries(data.subscriptionTypes ?? {})) Object.assign(projected.config.subscriptionTypes[profileId], fields);
    }
    if (kind === 'client' || kind === 'create-client') {
      let client = projected.config.clients.find(item => item.id === id);
      if (kind === 'create-client') {
        client = { id, xuiEmail: id };
        projected.config.clients.push(client);
      }
      if (data.comment !== undefined) client.comment = data.comment;
      client.subscriptionInbounds ??= {};
      for (const [profileId, tags] of Object.entries(data.subscriptionInbounds ?? {})) {
        if (tags === null) delete client.subscriptionInbounds[profileId];
        else client.subscriptionInbounds[profileId] = tags;
      }
    }
  }
  projected.effective = effective(projected.config);
  return preview(projected);
}

test('creating a client keeps the selected type and merges changes before and after adding it to the draft', async () => {
  const published = state();
  let latest;
  mockApi((path, data, params) => {
    if (path === '/state') {
      assert.equal(params.get('clientId'), null);
      return Response.json(published);
    }
    assert.equal(path, '/draft/preview');
    latest = data.changes;
    return Response.json(projectDraft(published, latest));
  });
  function CurrentPath() {
    return react.createElement('output', { hidden: true, id: 'current-path' }, router.useLocation().pathname);
  }
  await render(react.createElement(react.Fragment, {}, react.createElement(App), react.createElement(CurrentPath)), `/clients?profileId=${travelProfileId}`);
  const add = await waitFor(() => {
    const link = document.querySelector('a[href^="/clients/actions/new"]');
    assert.ok(link);
    return link;
  });
  await react.act(async () => add.click());
  assert.equal(typeSelect().value, travelProfileId);
  await chooseMode('В поездку', 'Настроить для клиента');
  await react.act(async () => button('Добавить клиента в черновик').click());
  assert.equal(typeSelect().value, travelProfileId);
  await chooseType(abroadProfileId);
  await chooseMode('Abroad', 'Настроить для клиента');
  const idInCard = document.getElementById('current-path').textContent.split('/').at(-1);
  await waitFor(() => {
    assert.equal(latest?.length, 1);
    assert.equal(latest[0].kind, 'create-client');
    assert.match(idInCard, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
    assert.equal(latest[0].id, idInCard);
    assert.deepEqual(latest[0].data, { subscriptionInbounds: { [travelProfileId]: [inboundB], [abroadProfileId]: [inboundA] } });
  });
});

test('navigation requests only the selected state and ignores a late response from another screen', async () => {
  const initial = state({ revision: 4 });
  let delayed;
  let delayedSignal;
  const scopes = [];
  mockApi((endpoint, _, params, signal) => {
    assert.equal(endpoint, '/state');
    const screen = params.get('screen');
    scopes.push([screen, params.get('clientId')]);
    if (screen === 'clients') {
      delayedSignal = signal;
      return new Promise(resolve => { delayed = resolve; });
    }
    return Response.json(initial);
  });

  await render(react.createElement(App), `/clients/${clientId}?profileId=${travelProfileId}`);
  await waitFor(() => assert.equal(typeSelect()?.value, travelProfileId));
  await react.act(async () => document.querySelector('nav a[href="/clients"]').click());
  await waitFor(() => assert.ok(delayed));
  await react.act(async () => document.querySelector('nav a[href="/subscription"]').click());
  await waitFor(() => assert.equal(field('Объявление').value, 'Текущее объявление'));
  assert.equal(delayedSignal.aborted, true);
  await react.act(async () => delayed(Response.json(state({ revision: 2, announce: 'Запоздалый ответ' }))));

  assert.deepEqual(scopes, [['client', clientId], ['clients', null], ['subscription', null]]);
  assert.equal(field('Объявление').value, 'Текущее объявление');
  assert.match(document.body.textContent, /Версия 4/);
});

test('one save includes changes across screens and keeps empty, inherited and untouched assignments distinct', async () => {
  let published = state({ client: { subscriptionInbounds: { [abroadProfileId]: [inboundA] } } });
  published.links[clientId] = { [mainProfileId]: 'main', [abroadProfileId]: abroadProfileId, [travelProfileId]: travelProfileId };
  let submitted;
  mockApi((path, data) => {
    if (path === '/state') return Response.json(published);
    if (path === '/draft/preview') return Response.json(projectDraft(published, data.changes));
    assert.equal(path, '/draft/commit');
    submitted = data;
    published = { ...projectDraft(published, data.changes), revision: 2 };
    return Response.json({ revision: 2, application: [], applicationStatus: 'complete' });
  });
  await render(react.createElement(App), `/clients/${clientId}?profileId=${travelProfileId}`);
  await waitFor(() => assert.equal(typeSelect()?.value, travelProfileId));
  await chooseMode('В поездку', 'Настроить для клиента');
  await clickLabel('Убрать Узел Б');
  assert.match(document.body.textContent, /Набор пуст/);
  await chooseType(abroadProfileId);
  await chooseMode('Abroad', 'Как в профиле');
  await fill('Название клиента', 'Новый комментарий');
  await chooseType(travelProfileId);
  assert.match(document.body.textContent, /Набор пуст/);
  await react.act(async () => document.querySelector('nav a[href="/subscription"]').click());
  await chooseType(travelProfileId);
  await fill('Название профиля', 'Поездка');
  await chooseType(mainProfileId);
  await fill('Название профиля', 'Повседневный');
  await fill('Объявление', 'Объявление для основной');
  await chooseType(travelProfileId);
  assert.equal(field('Название профиля').value, 'Поездка');
  assert.equal(field('Объявление').value, '');
  await waitFor(() => assert.equal(button('Сохранить изменения').disabled, false));
  await react.act(async () => button('Сохранить изменения').click());
  const confirm = await waitFor(() => button('Подтвердить сохранение'));
  await react.act(async () => confirm.click());
  assert.deepEqual(submitted, { revision: 1, changes: [
    { kind: 'client', id: clientId, data: { comment: 'Новый комментарий', subscriptionInbounds: { [travelProfileId]: [], [abroadProfileId]: null } } },
    { kind: 'settings', data: { subscriptionTypes: {
      [travelProfileId]: { profileTitle: 'Поездка' }, [mainProfileId]: { profileTitle: 'Повседневный', announce: 'Объявление для основной' },
    } } },
  ] });
});

test('a freshly loaded partial application can retry the current revision', async () => {
  let published = state({ revision: 7, application: {
    status: 'partial', results: [{ name: 'Узел Б', ok: false, detail: 'Узел недоступен' }],
  } });
  mockApi((path, data) => {
    if (path === '/state') return Response.json(published);
    assert.equal(path, '/apply');
    assert.deepEqual(data, {});
    published = state({ revision: 7 });
    return Response.json({ revision: 7, application: [], applicationStatus: 'complete' });
  });
  await render(react.createElement(App));
  await waitFor(() => assert.match(document.body.textContent, /Узел недоступен/));
  await react.act(async () => button('Повторить применение текущей версии').click());
  await waitFor(() => assert.match(document.body.textContent, /Версия 7 применена/));
  assert.doesNotMatch(document.body.textContent, /Узел недоступен/);
});

test('opening an imported configuration shows neither an application warning nor a retry', async () => {
  mockApi(path => {
    assert.equal(path, '/state');
    return Response.json(state({ application: { status: 'not_requested', results: [] } }));
  });
  await render(react.createElement(App));
  await waitFor(() => assert.match(document.body.textContent, /Профиль подписки/));
  assert.doesNotMatch(document.body.textContent, /повторить применение|применение завершилось|применение не проверено|Версия 1 применена/i);
});

test('an unverified revision retains the retry action without implying success', async () => {
  const published = state({ revision: 8, application: { status: 'unverified', results: [] } });
  mockApi(path => {
    assert.equal(path, '/state');
    return Response.json(published);
  });
  await render(react.createElement(App));
  await waitFor(() => button('Повторить применение текущей версии'));
  assert.match(document.body.textContent, /Версия 8 · применение не проверено/);
  assert.doesNotMatch(document.body.textContent, /Версия 8 применена/);
});

test('history loads the older page with the same record filter', async () => {
  const item = revision => ({ revision, actor: 'Владелец', description: `Изменение ${revision}`, createdAt: '2026-11-28T00:00:00Z' });
  mockApi((path, _, params) => {
    if (path === '/state') return Response.json(state({ revision: 6 }));
    assert.equal(path, '/history');
    assert.equal(params.get('clientId'), clientId);
    assert.equal(params.get('limit'), '30');
    const before = params.get('before');
    if (before === null) return Response.json({ items: [item(6), item(5)], nextBefore: 5 });
    assert.equal(before, '5');
    return Response.json({ items: [item(4)], nextBefore: null });
  });
  await render(react.createElement(App), `/history?clientId=${clientId}`);
  await waitFor(() => assert.match(document.body.textContent, /Изменение 5/));
  await react.act(async () => button('Загрузить ещё версии').click());
  await waitFor(() => assert.match(document.body.textContent, /Изменение 4/));
  assert.match(document.body.textContent, /Изменение 5/);
  assert.doesNotMatch(document.body.textContent, /Загрузить ещё версии/);
});

test('history renders a retired type by its snapshot label and distinguishes inherited and empty sets', async () => {
  mockApi(path => {
    if (path === '/state') return Response.json(state({ revision: 2 }));
    if (path === '/history') return Response.json({ items: [{ revision: 2, actor: 'Владелец', description: 'Изменение', createdAt: '2026-11-28T00:00:00Z' }], nextBefore: null });
    assert.equal(path, '/history/2');
    return Response.json({
      changes: [{ path: ['clients', clientId, 'subscriptionInbounds', archivedProfileId], before: null, after: [] }],
      typeLabels: { [archivedProfileId]: 'Архивная подписка' },
    });
  });
  await render(react.createElement(App), '/history');
  await waitFor(() => assert.ok(document.querySelector('[aria-label="Изменения версии 2"]')));
  await clickLabel('Изменения версии 2');
  await waitFor(() => {
    const cells = [...document.querySelectorAll('.diff-table tbody td')].map(cell => cell.textContent);
    assert.deepEqual(cells, ['Клиенты / Устройство / Подключения в подписке / Архивная подписка', 'Как в профиле', 'Пустой набор']);
  });
});

test('the catalog groups a connection by the configured types that use it', async () => {
  await render(draftScreen(CatalogPage, state()), '/catalog');
  const useButtons = [...document.querySelectorAll('button')].filter(item => item.textContent === 'Кто использует');
  await react.act(async () => useButtons[1].click());
  const expanded = document.querySelector('.catalog-expanded');
  assert.match(expanded.textContent, /В поездку/);
  assert.doesNotMatch(expanded.textContent, /Основная|Abroad/);
  assert.equal(expanded.querySelector('a').getAttribute('href'), `/clients/${clientId}?profileId=${travelProfileId}`);
});

test('static connections describe the catalog name and preserve source labels', async () => {
  await render(draftScreen(CatalogPage, state()), '/catalog');
  await react.act(async () => button('Изменить').click());
  assert.equal(field('Название в каталоге').value, 'Узел А');
  assert.match(document.body.textContent, /подпись, она сохранится/);
  assert.match(document.body.textContent, /vpn:\/\/ передаются без изменений/);
});

test('provider connections distinguish the feed label from the published name', async () => {
  const view = state();
  Object.assign(view.config.externalInbounds[0], { feedId, selectorKind: 'slug', selector: 'upstream' });
  view.config.externalSubscriptions = [{ id: feedId, name: 'demo', updateInterval: 60 }];
  await render(draftScreen(CatalogPage, view), '/catalog');
  await react.act(async () => button('Изменить').click());
  assert.equal(field('Название в подписке').value, 'Узел А');
  assert.match(document.body.textContent, /Название у провайдера используется для поиска/);
});

test('feed connections show the source and match together, including an unresolved selector', async () => {
  const view = state();
  view.config.externalSubscriptions = [{ id: feedId, name: 'blanc', updateInterval: 60 }];
  for (const inbound of view.config.externalInbounds) {
    Object.assign(inbound, { feedId, selectorKind: 'slug', selector: inbound.label });
  }
  view.matches[inboundA] = { label: '🇨🇿 Прага, Чехия, Extra', slug: 'prague' };
  view.matches[inboundB] = null;

  await render(draftScreen(CatalogPage, view), '/catalog');
  const tab = document.querySelector('[role="tab"][aria-selected="true"]');
  const panel = document.getElementById(tab.getAttribute('aria-controls'));
  const captions = [...panel.querySelectorAll('p')].map(p => p.textContent);
  assert.ok(captions.includes('blanc · 🇨🇿 Прага, Чехия, Extra'));
  assert.ok(captions.includes('blanc · Совпадение не найдено'));
});

test('removing one of two connections leaves the last remove button accessible', async () => {
  const { SortableConnections } = await vite.ssrLoadModule('/src/SortableConnections.tsx');
  function EditableList() {
    const [ids, setIds] = react.useState([inboundA, inboundB]);
    return react.createElement(SortableConnections, {
      title: 'Основная', editable: true, items: ids.map(id => ({ id, name: id === inboundA ? 'one' : 'two' })), onChange: setIds,
    });
  }
  await render(react.createElement(EditableList));
  await react.act(async () => document.querySelector('button[aria-label="Убрать one"]').click());
  const last = document.querySelector('button[aria-label="Убрать two"]');
  assert.ok(last);
  assert.equal(last.closest('[aria-disabled="true"]'), null);
  assert.equal(document.querySelector('button[aria-label^="Переместить"]'), null);
  await react.act(async () => last.click());
  assert.equal(document.querySelectorAll('.order-item').length, 0);
});

test('a configured type named constructor still uses its own global list', async () => {
  const projected = state({ client: { subscriptionInbounds: { [abroadProfileId]: [] } } });
  projected.config.subscriptionTypes[archivedProfileId] = { code: 'constructor', label: 'Лаборатория', inboundIds: [inboundA] };
  projected.effective[clientId][archivedProfileId] = [inboundA];
  await render(draftScreen(ClientPage, projected, undefined, `/clients/${clientId}`), `/clients/${clientId}?profileId=${archivedProfileId}`);
  assert.equal(document.querySelector('input[aria-label="Режим: Лаборатория"]').value, 'Как в профиле');
  assert.ok(document.querySelector('ol[aria-label="Лаборатория"]'));
});


test('a filtered history keeps its scope when expanding changes', async () => {
  const requested = [];
  mockApi((path, _, params) => {
    requested.push([path, params.get('inboundId')]);
    if (path === '/state') return Response.json(state({ revision: 3 }));
    if (path === '/history') return Response.json({
      items: [{ revision: 2, actor: 'Владелец', description: 'Настройки подключения', createdAt: '2026-11-28T00:00:00Z' }],
      nextBefore: null,
    });
    assert.equal(path, '/history/2');
    return Response.json({ changes: [{ path: ['externalInbounds', inboundA, 'outage'], before: null, after: true }] });
  });
  await render(react.createElement(App), `/history?inboundId=${inboundA}`);
  await waitFor(() => assert.ok(document.querySelector('[aria-label="Изменения версии 2"]')));
  await clickLabel('Изменения версии 2');
  await waitFor(() => assert.match(document.querySelector('.diff-table').textContent, /Объявлен недоступным.*Да/));
  assert.deepEqual(requested, [['/state', inboundA], ['/history', inboundA], ['/history/2', inboundA]]);
  assert.doesNotMatch(document.body.textContent, /Восстановить всю конфигурацию/);
});

test('an unsuccessful feed refresh can retry the same UUID without applying a revision', async () => {
  const published = state({ revision: 6, application: { status: 'not_requested', results: [] } });
  published.config.externalSubscriptions = [{ id: feedId, name: 'Переименованный источник', updateInterval: 60 }];
  let refreshes = 0;
  mockApi((path, body) => {
    if (path === '/state') return Response.json(published);
    assert.equal(path, `/feeds/${feedId}/refresh`);
    assert.deepEqual(body, {});
    refreshes += 1;
    const ok = refreshes === 2;
    return Response.json({
      revision: 6,
      applicationStatus: ok ? 'complete' : 'partial',
      application: [{ name: 'Переименованный источник', ok, detail: '' }],
    });
  });
  await render(react.createElement(App), '/catalog?tab=providers');
  const update = await waitFor(() => button('Обновить источник'));
  await react.act(async () => update.click());
  const retry = await waitFor(() => button('Повторить обновление источника'));
  await react.act(async () => retry.click());
  await waitFor(() => assert.match(document.body.textContent, /Источник обновлён/));
  assert.equal(refreshes, 2);
  assert.doesNotMatch(document.body.textContent, /Версия 6 применена/);
});

test('a node connection check precedes allocation of its permanent draft UUID', async () => {
  const published = state();
  let changes;
  let probe;
  mockApi((path, body) => {
    if (path === '/state') return Response.json(published);
    if (path === '/discover/node') {
      probe = body;
      return Response.json({ inbounds: [{ id: 1, remark: 'Main', protocol: 'vless' }] });
    }
    assert.equal(path, '/draft/preview');
    changes = body.changes;
    const projected = structuredClone(published);
    projected.config.nodes = changes.map(({ id, data: { host, port, label } }) => ({ id, host, port, label, inbounds: [] }));
    return Response.json(preview(projected));
  });
  await render(react.createElement(App), '/catalog?tab=nodes');
  const add = await waitFor(() => button('Добавить узел'));
  await react.act(async () => add.click());
  await fill('Хост', 'example.test');
  await fill('Токен API 3x-ui', 'test-token');
  await react.act(async () => button('Проверить доступ к панели').click());
  await waitFor(() => assert.match(document.body.textContent, /Панель доступна/));
  assert.deepEqual(probe, { data: { host: 'example.test', port: 443, apiToken: 'test-token' } });
  await react.act(async () => button('Добавить в черновик').click());
  await waitFor(() => assert.equal(changes?.[0].kind, 'create-node'));
  const id = changes[0].id;
  assert.match(id, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  const activeTab = document.querySelector('[role="tab"][aria-selected="true"]');
  const panel = document.getElementById(activeTab.getAttribute('aria-controls'));
  await react.act(async () => button('Изменить', panel).click());
  await fill('Название', 'Узел из черновика');
  await waitFor(() => assert.equal(changes[0].data.label, 'Узел из черновика'));
  assert.deepEqual(changes, [{
    kind: 'create-node', id, data: { host: 'example.test', port: 443, apiToken: 'test-token', label: 'Узел из черновика' },
  }]);
});

async function chooseOption(label, value) {
  await react.act(async () => field(label).click());
  const option = await waitFor(() => {
    const item = [...document.querySelectorAll('[role="option"]')].find(element => element.textContent === value);
    assert.ok(item, `Option ${value} not found`);
    return item;
  });
  await react.act(async () => option.click());
}

for (const [initialSource, replacement] of [['static', 'feed'], ['feed', 'static']]) {
  test(`a staged inbound can switch from ${initialSource} to ${replacement} without retaining the previous source`, async () => {
    const published = state();
    published.config.externalSubscriptions = [{ id: feedId, name: 'Источник для поездок', updateInterval: 60 }];
    published.resolved[feedId] = [{ label: 'Европа', slug: 'europe' }];
    const uri = 'vless://example.test';
    const sources = {
      static: {
        name: 'Статическая ссылка',
        field: 'Название в каталоге',
        patch: { uri },
        edit: () => fill('Ссылка подключения', uri),
      },
      feed: {
        name: 'Внешний источник',
        field: 'Название в подписке',
        patch: { feedId, selectorKind: 'slug', selector: 'europe' },
        edit: async () => {
          await chooseOption('Внешний источник', 'Источник для поездок');
          await chooseOption('Запись источника', 'Европа · europe');
        },
      },
    };
    let latest, finishFeedPreview;
    mockApi((path, data) => {
      if (path === '/state') return Response.json(published);
      assert.equal(path, '/draft/preview');
      [latest] = data.changes;
      const projected = structuredClone(published);
      const { nodeId: _, ...publicFields } = latest.data;
      projected.config.externalInbounds.push({ id: latest.id, ...publicFields });
      if (replacement === 'feed' && latest.data.feedId) {
        return new Promise(resolve => { finishFeedPreview = () => resolve(Response.json(preview(projected))); });
      }
      return Response.json(preview(projected));
    });
    await render(react.createElement(App), '/catalog');
    const add = await waitFor(() => button('Добавить подключение'));
    await react.act(async () => add.click());
    await chooseOption('Источник подключения', sources[initialSource].name);
    await fill(sources[initialSource].field, 'Тестовое подключение');
    await sources[initialSource].edit();
    await react.act(async () => button('Добавить в черновик').click());
    await waitFor(() => assert.deepEqual(latest?.data, {
      label: 'Тестовое подключение', nodeId: null, ...sources[initialSource].patch,
    }));
    const id = latest.id;
    const row = [...document.querySelectorAll('.catalog-row')].find(element => element.textContent.includes('Тестовое подключение'));
    await react.act(async () => button('Изменить', row).click());
    await chooseOption('Источник подключения', sources[replacement].name);
    await sources[replacement].edit();
    await waitFor(() => assert.deepEqual(latest, {
      kind: 'create-inbound', id, data: {
        label: 'Тестовое подключение', nodeId: null, ...sources[replacement].patch,
      },
    }));
    if (finishFeedPreview) {
      await chooseOption('Источник подключения', sources.static.name);
      assert.equal(field('Ссылка подключения').value, '');
      await react.act(async () => finishFeedPreview());
    }
  });
}

for (const { kind, section, id, link, alias, before, after, edit } of [
  {
    kind: 'provider', section: 'externalSubscriptions', id: feedId, link: 'Ссылка подписки',
    alias: 'url', before: 'https://upstream.example/old?token=demo', after: 'https://upstream.example/new?token=demo',
    edit: { field: 'Имя источника', value: 'Новое имя', patch: { name: 'Новое имя' } },
  },
  {
    kind: 'inbound', section: 'externalInbounds', id: inboundA, link: 'Ссылка подключения',
    alias: 'uri', before: 'vless://old@example.test?type=tcp#demo', after: 'vpn://new-data',
    edit: { field: 'Название в каталоге', value: 'Новое имя', patch: { label: 'Новое имя' } },
  },
]) {
  test(`the saved ${kind} link is visible and is only sent on edit`, async () => {
    const published = state();
    published.config.externalSubscriptions = [{ id: feedId, name: 'Провайдер', updateInterval: 60 }];
    Object.assign(published.config[section][0], { [alias]: before });
    let latest;
    mockApi((path, data) => {
      if (path === '/state') return Response.json(published);
      assert.equal(path, '/draft/preview');
      [latest] = data.changes;
      const projected = structuredClone(published);
      Object.assign(projected.config[section][0], latest.data);
      return Response.json(preview(projected));
    });

    await render(react.createElement(App), kind === 'provider' ? '/catalog?tab=providers' : '/catalog');
    const row = await waitFor(() => {
      const title = kind === 'provider' ? 'Провайдер' : 'Узел А';
      const element = [...document.querySelectorAll('.catalog-row')].find(item => item.textContent.includes(title));
      assert.ok(element);
      return element;
    });
    await react.act(async () => button('Изменить', row).click());
    assert.notEqual(field(link).type, 'password');
    assert.equal(field(link).value, before);
    await fill(edit.field, edit.value);
    await waitFor(() => assert.deepEqual(latest, { kind, id, data: edit.patch }));
    await fill(link, after);
    await waitFor(() => assert.deepEqual(latest, { kind, id, data: { ...edit.patch, [alias]: after } }));
    await react.act(async () => button('Готово').click());
    await react.act(async () => {
      const edited = [...document.querySelectorAll('.catalog-row')].find(item => item.textContent.includes(edit.value));
      button('Изменить', edited).click();
    });
    assert.equal(field(link).value, after);
  });
}
