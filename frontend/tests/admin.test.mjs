import assert from 'node:assert/strict';
import { after, afterEach, before, test } from 'node:test';
import { setTimeout } from 'node:timers/promises';
import { JSDOM } from 'jsdom';
import { createServer } from 'vite';

function effective({ clients, subscriptionTypes }) {
  return Object.fromEntries(clients.map(client => [client.id,
    Object.fromEntries(Object.entries(subscriptionTypes).map(([typeId, type]) => [typeId, client.subscriptionInbounds?.[typeId] ?? type.inboundTags]))]));
}

function state({ revision = 1, defaultTags = ['a'], abroad = ['a'], travel = ['b'], announce = 'Текущее объявление', title = 'Профиль', client = {}, application } = {}) {
  const result = {
    revision,
    config: {
      nodes: [], externalSubscriptions: [],
      externalInbounds: [{ tag: 'a', label: 'Узел А' }, { tag: 'b', label: 'Узел Б' }],
      clients: [{ id: 'device', comment: 'Устройство', ...client }],
      subscriptionTypes: {
        default: { label: 'Основная', inboundTags: defaultTags, profileTitle: title, announce },
        abroad: { label: 'Abroad', inboundTags: abroad },
        travel: { label: 'В поездку', inboundTags: travel },
      },
    },
    links: {}, resolved: {}, matches: {},
    application: application ?? { status: 'complete', results: [] },
  };
  return { ...result, effective: effective(result.config) };
}

function preview(published, affected = []) {
  return { ...published, changes: [{ path: 'subscriptionTypes/default/announce', before: 'Было', after: 'Стало' }], affected };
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

function button(label) {
  const element = [...document.querySelectorAll('button')].find(item => item.textContent.trim() === label);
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
  return document.querySelector('select[aria-label="Тип подписки"]');
}

async function chooseType(typeId) {
  const select = typeSelect();
  assert.ok(select.querySelector(`option[value="${typeId}"]`));
  await react.act(async () => {
    select.value = typeId;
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
  await chooseType('travel');
  await fill('Название профиля', 'Моё название поездки');
  await chooseType('default');
  published = state({ revision: 2, defaultTags: ['b'], travel: ['a', 'b'], title: 'Чужое новое название' });
  conflicting = true;
  await fill('Объявление', 'Вторая локальная правка');
  await waitFor(() => button('Обновить данные'));
  await react.act(async () => button('Обновить данные').click());
  await waitFor(() => assert.equal(submitted.revision, 2));
  assert.equal(field('Объявление').value, 'Вторая локальная правка');
  assert.equal(field('Название профиля').value, 'Чужое новое название');
  assert.match(document.body.textContent, /Узел Б/);
  await chooseType('travel');
  assert.equal(field('Название профиля').value, 'Моё название поездки');
  assert.deepEqual([...document.querySelectorAll('ol[aria-label="В поездку"] li .order-name p')].map(item => item.textContent), ['Узел А', 'Узел Б']);
  await chooseType('default');
  await fill('Объявление', 'Правка после конфликта');
  await waitFor(() => assert.deepEqual(submitted.changes, [{
    kind: 'settings', data: {
      subscriptionTypes: {
        default: { announce: 'Правка после конфликта' },
        travel: { profileTitle: 'Моё название поездки' },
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
  const restore = state({ defaultTags: ['b'], announce: 'Объявление из восстановления' });
  const draft = { revision: 1, items: { settings: { fields: { subscriptionTypes: { default: { inboundTags: ['a', 'b'] } } } } } };
  await render(draftScreen(SettingsPage, restore, draft));
  assert.equal(field('Объявление').value, 'Объявление из восстановления');
  const ordered = document.querySelector('ol[aria-label="Основная"]');
  assert.match(ordered.textContent, /Узел Б/);
  assert.doesNotMatch(ordered.textContent, /Узел А/);
});

test('the complete profile follows the selected subscription type', async () => {
  const published = state();
  Object.assign(published.config.subscriptionTypes.default, {
    profileWebPageUrl: 'https://vpn.test/main', supportUrl: 'https://vpn.test/support',
    subscriptionUserinfo: 'total=100', happProviderId: 'main-provider', profileUpdateInterval: 15,
  });
  Object.assign(published.config.subscriptionTypes.travel, {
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
  await chooseType('travel');
  assert.deepEqual(['Название профиля', 'Объявление', 'Страница профиля', 'Ссылка поддержки', 'Заголовок Subscription-Userinfo',
    'ID провайдера Happ', 'Интервал обновления профиля'].map(label => field(label).value), [
    'Поездка', 'Информация для поездки', 'https://vpn.test/travel', 'https://vpn.test/help-travel',
    'total=200', 'travel-provider', '30',
  ]);
  assert.doesNotMatch(document.body.textContent, /Общие настройки подписок/);
  await fill('Страница профиля', 'https://vpn.test/new-travel');
  await fill('Интервал обновления профиля', '40');
  await chooseType('default');
  assert.equal(field('Страница профиля').value, 'https://vpn.test/main');
  assert.equal(field('Интервал обновления профиля').value, '15');
  await waitFor(() => assert.deepEqual(submitted, [{ kind: 'settings', data: { subscriptionTypes: {
    travel: { profileWebPageUrl: 'https://vpn.test/new-travel', profileUpdateInterval: 40 },
  } } }]));
});

test('clearing routing also clears its dependent switch in the same edit', async () => {
  const published = state();
  const routing = 'happ://routing/add/example';
  published.config.subscriptionTypes.default.routing = routing;
  Object.assign(published.config.subscriptionTypes.travel, { routing, routingEnable: false });
  published.config.subscriptionTypes.abroad.routingEnable = false;
  let submitted;
  mockApi((path, data) => {
    if (path === '/state') return Response.json(published);
    assert.equal(path, '/draft/preview');
    submitted = data.changes;
    return Response.json(projectDraft(published, submitted));
  });
  await render(react.createElement(App));
  await waitFor(() => assert.equal(field('Включать правила в Happ').checked, true));
  await chooseType('travel');
  assert.equal(field('Включать правила в Happ').checked, false);
  await fill('Маршрутизация', '');
  assert.doesNotMatch(document.body.textContent, /Включать правила в Happ/);
  await waitFor(() => assert.equal(submitted?.[0].data.subscriptionTypes.travel.routingEnable, null));
  await fill('Маршрутизация', routing);
  assert.equal(field('Включать правила в Happ').checked, false);
  await waitFor(() => assert.deepEqual(submitted[0].data.subscriptionTypes.travel, { routing }));
  await fill('Маршрутизация', '');
  await chooseType('abroad');
  assert.doesNotMatch(document.body.textContent, /Включать правила в Happ/);
  await fill('ID провайдера Happ', 'abroad-provider');
  await waitFor(() => assert.deepEqual(submitted, [{ kind: 'settings', data: { subscriptionTypes: {
    travel: { routing: null, routingEnable: null }, abroad: { happProviderId: 'abroad-provider' },
  } } }]));
});

test('client inputs show comment and ordered connections from the restoration draft', async () => {
  const restore = state({ client: { comment: 'Восстановленный комментарий', subscriptionInbounds: { default: ['b'], abroad: [] } } });
  await render(draftScreen(ClientPage, restore, undefined, '/clients/device'), '/clients/device');
  assert.equal(field('Комментарий').value, 'Восстановленный комментарий');
  const ordered = document.querySelector('ol[aria-label="Основная"]');
  assert.match(ordered.textContent, /Узел Б/);
  assert.doesNotMatch(ordered.textContent, /Узел А/);
  assert.doesNotMatch(document.body.textContent, /Набор пуст/);
  await chooseType('abroad');
  assert.match(document.body.textContent, /Набор пуст/);
  assert.equal(field('Комментарий').value, 'Восстановленный комментарий');
});

test('the confirmation distinguishes empty and non-empty affected subscription profiles', async () => {
  const projected = state({ defaultTags: [], travel: ['a', 'b'] });
  await render(react.createElement(SaveDraftDialog, {
    preview: preview(projected, [{ id: 'device', profiles: ['default', 'travel'] }]),
    names: {}, busy: false, close() {}, save() {},
  }));
  await waitFor(() => {
    assert.match(document.body.textContent, /Основная · 0 подключений · пусто/);
    assert.match(document.body.textContent, /В поездку · подключений: 2/);
    assert.doesNotMatch(document.body.textContent, /Abroad/);
  });
});

test('the selected type controls the list, card link and delivery check', async () => {
  const published = state({ client: { subscriptionInbounds: { travel: [] } } });
  published.links.device = { default: 'https://vpn.test/main', abroad: 'https://vpn.test/abroad', travel: 'https://vpn.test/travel' };
  const checks = [];
  let copied;
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: async text => { copied = text; } } });
  mockApi((path, _, params) => {
    if (path === '/state') return Response.json(published);
    assert.equal(path, '/clients/device/delivery');
    checks.push(params.get('typeId'));
    return Response.json({ url: published.links.device.travel, labels: ['Доставленное подключение'], missing: [] });
  });
  await render(react.createElement(App), '/clients');
  await waitFor(() => assert.equal(typeSelect()?.selectedOptions[0].textContent, 'Основная'));
  assert.deepEqual([...document.querySelectorAll('thead th')].map(cell => cell.textContent), ['Клиент', 'Подключения', '']);
  await chooseType('travel');
  assert.match(document.querySelector('tbody').textContent, /0Свой набор/);
  await clickLabel('Открыть Устройство');
  assert.equal(typeSelect().value, 'travel');
  assert.deepEqual([...document.querySelectorAll('.copy-link code')].map(item => item.textContent), [published.links.device.travel]);
  await clickLabel('Скопировать ссылку');
  assert.equal(copied, published.links.device.travel);
  await react.act(async () => button('Проверить подписку').click());
  await waitFor(() => assert.match(document.body.textContent, /Доставленное подключение/));
  assert.deepEqual(checks, ['travel']);
  await chooseType('abroad');
  assert.deepEqual([...document.querySelectorAll('.copy-link code')].map(item => item.textContent), [published.links.device.abroad]);
  assert.doesNotMatch(document.body.textContent, /Доставленное подключение/);
  const back = document.querySelector('.heading-back a');
  await react.act(async () => back.click());
  assert.equal(typeSelect().value, 'abroad');
});

test('a delayed copy and delivery check stay with their original type when switching the card', async () => {
  const published = state();
  published.links.device = { default: 'https://vpn.test/main', travel: 'https://vpn.test/travel' };
  let completeCopy, completeDelivery;
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: () => new Promise(resolve => { completeCopy = resolve; }) } });
  mockApi((path, _, params) => {
    if (path === '/state') return Response.json(published);
    assert.equal(path, '/clients/device/delivery');
    assert.equal(params.get('typeId'), 'travel');
    return new Promise(resolve => { completeDelivery = resolve; });
  });
  await render(react.createElement(App), '/clients/device?typeId=travel');
  await waitFor(() => assert.ok(document.querySelector('.copy-link code')));
  await clickLabel('Скопировать ссылку');
  await react.act(async () => button('Проверить подписку').click());
  await chooseType('default');
  assert.deepEqual([...document.querySelectorAll('.copy-link code')].map(item => item.textContent), [published.links.device.default]);
  await react.act(async () => {
    completeCopy();
    completeDelivery(Response.json({ url: published.links.device.travel, labels: ['Запоздалый результат'], missing: [] }));
  });
  assert.doesNotMatch(document.body.textContent, /Ссылка скопирована|Запоздалый результат/);
});

function projectDraft(published, changes) {
  const projected = structuredClone(published);
  for (const { kind, data, key, requestId } of changes) {
    if (kind === 'settings') {
      for (const [typeId, fields] of Object.entries(data.subscriptionTypes ?? {})) Object.assign(projected.config.subscriptionTypes[typeId], fields);
    }
    if (kind === 'client') {
      const id = key ?? requestId.replaceAll('-', '');
      let client = projected.config.clients.find(item => item.id === id);
      if (!client) {
        client = { id };
        projected.config.clients.push(client);
      }
      if (data.comment !== undefined) client.comment = data.comment;
      client.subscriptionInbounds ??= {};
      for (const [typeId, tags] of Object.entries(data.subscriptionInbounds ?? {})) {
        if (tags === null) delete client.subscriptionInbounds[typeId];
        else client.subscriptionInbounds[typeId] = tags;
      }
    }
  }
  projected.effective = effective(projected.config);
  return preview(projected);
}

test('creating a client keeps the selected type and merges changes before and after adding it to the draft', async () => {
  const published = state();
  let latest;
  mockApi((path, data) => {
    if (path === '/state') return Response.json(published);
    assert.equal(path, '/draft/preview');
    latest = data.changes;
    return Response.json(projectDraft(published, latest));
  });
  await render(react.createElement(App), '/clients?typeId=travel');
  const add = await waitFor(() => {
    const link = document.querySelector('a[href^="/clients/actions/new"]');
    assert.ok(link);
    return link;
  });
  await react.act(async () => add.click());
  assert.equal(typeSelect().value, 'travel');
  await chooseMode('В поездку', 'Свой набор');
  await react.act(async () => button('Добавить клиента в черновик').click());
  assert.equal(typeSelect().value, 'travel');
  await chooseType('abroad');
  await chooseMode('Abroad', 'Свой набор');
  await waitFor(() => {
    assert.equal(latest?.length, 1);
    assert.ok(latest[0].requestId);
    assert.equal(latest[0].key, undefined);
    assert.deepEqual(latest[0].data, { subscriptionInbounds: { travel: ['b'], abroad: ['a'] } });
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

  await render(react.createElement(App), '/clients/device?typeId=travel');
  await waitFor(() => assert.equal(typeSelect()?.value, 'travel'));
  await react.act(async () => document.querySelector('nav a[href="/clients"]').click());
  await waitFor(() => assert.ok(delayed));
  await react.act(async () => document.querySelector('nav a[href="/subscription"]').click());
  await waitFor(() => assert.equal(field('Объявление').value, 'Текущее объявление'));
  assert.equal(delayedSignal.aborted, true);
  await react.act(async () => delayed(Response.json(state({ revision: 2, announce: 'Запоздалый ответ' }))));

  assert.deepEqual(scopes, [['client', 'device'], ['clients', null], ['subscription', null]]);
  assert.equal(field('Объявление').value, 'Текущее объявление');
  assert.match(document.body.textContent, /Версия 4/);
});

test('one save includes changes across screens and keeps empty, inherited and untouched assignments distinct', async () => {
  let published = state({ client: { subscriptionInbounds: { abroad: ['a'] } } });
  published.links.device = { default: 'main', abroad: 'abroad', travel: 'travel' };
  let submitted;
  mockApi((path, data) => {
    if (path === '/state') return Response.json(published);
    if (path === '/draft/preview') return Response.json(projectDraft(published, data.changes));
    assert.equal(path, '/draft/commit');
    submitted = data;
    published = { ...projectDraft(published, data.changes), revision: 2 };
    return Response.json({ revision: 2, application: [], applicationStatus: 'complete' });
  });
  await render(react.createElement(App), '/clients/device?typeId=travel');
  await waitFor(() => assert.equal(typeSelect()?.value, 'travel'));
  await chooseMode('В поездку', 'Свой набор');
  await clickLabel('Убрать Узел Б');
  assert.match(document.body.textContent, /Набор пуст/);
  await chooseType('abroad');
  await chooseMode('Abroad', 'Общий набор');
  await fill('Комментарий', 'Новый комментарий');
  await chooseType('travel');
  assert.match(document.body.textContent, /Набор пуст/);
  await react.act(async () => document.querySelector('nav a[href="/subscription"]').click());
  await chooseType('travel');
  await fill('Название профиля', 'Поездка');
  await chooseType('default');
  await fill('Название профиля', 'Повседневный');
  await fill('Объявление', 'Объявление для основной');
  await chooseType('travel');
  assert.equal(field('Название профиля').value, 'Поездка');
  assert.equal(field('Объявление').value, '');
  await waitFor(() => assert.equal(button('Сохранить изменения').disabled, false));
  await react.act(async () => button('Сохранить изменения').click());
  const confirm = await waitFor(() => button('Подтвердить сохранение'));
  await react.act(async () => confirm.click());
  assert.deepEqual(submitted, { revision: 1, changes: [
    { kind: 'client', key: 'device', data: { comment: 'Новый комментарий', subscriptionInbounds: { travel: [], abroad: null } } },
    { kind: 'settings', data: { subscriptionTypes: {
      travel: { profileTitle: 'Поездка' }, default: { profileTitle: 'Повседневный', announce: 'Объявление для основной' },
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
    assert.equal(params.get('clientId'), 'device');
    assert.equal(params.get('limit'), '30');
    const before = params.get('before');
    if (before === null) return Response.json({ items: [item(6), item(5)], nextBefore: 5 });
    assert.equal(before, '5');
    return Response.json({ items: [item(4)], nextBefore: null });
  });
  await render(react.createElement(App), '/history?clientId=device');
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
      changes: [{ path: 'clients/device/subscriptionInbounds/archive', before: '—', after: '[]' }],
      typeLabels: { archive: 'Архивная подписка' },
    });
  });
  await render(react.createElement(App), '/history');
  await waitFor(() => assert.ok(document.querySelector('[aria-label="Изменения версии 2"]')));
  await clickLabel('Изменения версии 2');
  await waitFor(() => {
    const cells = [...document.querySelectorAll('.diff-table tbody td')].map(cell => cell.textContent);
    assert.deepEqual(cells, ['Клиенты / device / Подключения в подписке / Архивная подписка', 'Общий набор', 'Пустой набор']);
  });
});

test('the catalog groups a connection by the configured types that use it', async () => {
  await render(draftScreen(CatalogPage, state()), '/catalog');
  const useButtons = [...document.querySelectorAll('button')].filter(item => item.textContent === 'Кто использует');
  await react.act(async () => useButtons[1].click());
  const expanded = document.querySelector('.catalog-expanded');
  assert.match(expanded.textContent, /В поездку/);
  assert.doesNotMatch(expanded.textContent, /Основная|Abroad/);
  assert.equal(expanded.querySelector('a').getAttribute('href'), '/clients/device?typeId=travel');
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
  view.config.externalInbounds[0].uri = '@demo:upstream';
  view.config.externalSubscriptions = [{ name: 'demo', updateInterval: 60 }];
  await render(draftScreen(CatalogPage, view), '/catalog');
  await react.act(async () => button('Изменить').click());
  assert.equal(field('Название в подписке').value, 'Узел А');
  assert.match(document.body.textContent, /Название у провайдера используется для поиска/);
});

test('removing one of two connections leaves the last remove button accessible', async () => {
  const { SortableConnections } = await vite.ssrLoadModule('/src/SortableConnections.tsx');
  function EditableList() {
    const [tags, setTags] = react.useState(['one', 'two']);
    return react.createElement(SortableConnections, {
      title: 'Основная', editable: true, items: tags.map(tag => ({ tag, name: tag })), onChange: setTags,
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
  const projected = state({ client: { subscriptionInbounds: { abroad: [] } } });
  projected.config.subscriptionTypes.constructor = { label: 'Лаборатория', inboundTags: ['a'] };
  projected.effective.device.constructor = ['a'];
  await render(draftScreen(ClientPage, projected, undefined, '/clients/device'), '/clients/device?typeId=constructor');
  assert.equal(document.querySelector('input[aria-label="Режим: Лаборатория"]').value, 'Общий набор');
  assert.ok(document.querySelector('ol[aria-label="Лаборатория"]'));
});
