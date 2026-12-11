import { expect, test, type Page } from '@playwright/test';
import type { ChatDetail, ChatRun, ChatSummary, Point, ResultSnapshot } from '../src/types';

const now = '2026-12-01T10:00:00Z';
const session = { id: '00000000-0000-4000-8000-000000000099', username: 'farmer', csrf_token: 'csrf-demo' };
const region = {
  type: 'Feature', properties: { shapeName: 'Ростовская область', attribution: 'geoBoundaries' },
  geometry: { type: 'Polygon', coordinates: [[[38.5, 46], [44, 46], [44, 50.5], [38.5, 50.5], [38.5, 46]]] },
};
const transparentTile = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL/nwAAAABJRU5ErkJggg==',
  'base64',
);

function summary(id: string, point: Point | null): ChatSummary {
  return { id, owner_id: session.id, adk_session_id: id, point, created_at: now, updated_at: now };
}

function snapshot(question: string, point: Point, timestamp = now): ResultSnapshot {
  return {
    result: {
      point, question, recommendation_ids: [], sources: {}, answer: `Ответ: ${question}`,
      forecast: {
        source: 'Open-Meteo',
        available: false, timezone: 'Europe/Moscow', retrieved_at: timestamp,
        days: [], temperature_unit: '°C', precipitation_unit: 'mm',
        reason: 'нет данных', partial: false,
      },
    },
  };
}

function completedRun(id: string, chatId: string, question: string, point: Point, minute: string): ChatRun {
  const timestamp = `2026-12-01T10:${minute}:00Z`;
  return {
    id, chat_id: chatId, question, idempotency_key: `key-${id}`, point,
    status: 'completed', result_snapshot: snapshot(question, point, timestamp),
    created_at: timestamp, updated_at: timestamp, finished_at: timestamp,
  };
}

function event(kind: string, runId: string, payload: object): string {
  return `event: ${kind}\ndata: ${JSON.stringify({ run_id: runId, ...payload })}\n\n`;
}

async function mockTiles(page: Page) {
  await page.route(/^https:\/\/[abc]\.tile\.openstreetmap\.org\//, (route) =>
    route.fulfill({ status: 200, contentType: 'image/png', body: transparentTile }));
}

async function markerWithinMap(page: Page): Promise<boolean> {
  const marker = await page.locator('.map-picker__marker').boundingBox();
  const map = await page.locator('.leaflet-container').boundingBox();
  return Boolean(marker && map && marker.x >= map.x && marker.y >= map.y &&
    marker.x + marker.width <= map.x + map.width && marker.y + marker.height <= map.y + map.height);
}

async function regionWithinMap(page: Page): Promise<boolean> {
  const outline = await page.locator('.leaflet-overlay-pane path').first().boundingBox();
  const map = await page.locator('.leaflet-container').boundingBox();
  return Boolean(outline && map && outline.x < map.x + map.width &&
    outline.x + outline.width > map.x && outline.y < map.y + map.height &&
    outline.y + outline.height > map.y);
}

async function panMapAway(page: Page) {
  const bounds = await page.locator('.leaflet-container').boundingBox();
  expect(bounds).not.toBeNull();
  for (let index = 0; index < 3; index += 1) {
    const x = bounds!.x + bounds!.width / 2;
    const y = bounds!.y + bounds!.height / 2;
    await page.mouse.move(x, y);
    await page.mouse.down();
    await page.mouse.move(x + bounds!.width * 0.35, y, { steps: 10 });
    await page.mouse.up();
  }
}

test('outside clicks warn immediately and a server-rejected question can be sent from a corrected point', async ({ page }) => {
  await mockTiles(page);
  const chat = summary('chat-draft', null);
  const detail: ChatDetail = { ...chat, messages: [], runs: [] };
  const submissions: { question: string; point: Point }[] = [];
  let created = false;
  await page.route('**/api/**', async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const method = request.method();
    if (path === '/api/auth/me') return route.fulfill({ json: session });
    if (path === '/api/region') return route.fulfill({ json: region });
    if (path === '/api/chats' && method === 'GET') return route.fulfill({ json: created ? [chat] : [] });
    if (path === '/api/chats' && method === 'POST') {
      created = true;
      return route.fulfill({ status: 201, json: chat });
    }
    if (path === `/api/chats/${chat.id}` && method === 'GET') return route.fulfill({ json: detail });
    if (path === `/api/chats/${chat.id}/messages` && method === 'POST') {
      submissions.push(request.postDataJSON() as { question: string; point: Point });
      return route.fulfill({ status: 422, json: { detail: 'point outside Rostov Oblast' } });
    }
    return route.fulfill({ status: 404, json: { detail: `Unexpected ${method} ${path}` } });
  });

  await page.goto('/');
  await page.getByRole('button', { name: 'Новый диалог' }).click();
  const map = page.locator('.leaflet-container');
  await expect(map).toBeVisible();
  await expect(page.locator('.leaflet-overlay-pane path')).not.toHaveCount(0);
  const bounds = await map.boundingBox();
  expect(bounds).not.toBeNull();
  const outside = { x: bounds!.width - 16, y: bounds!.height / 2 };
  const warning = page.getByRole('alertdialog', { name: /Ростовской области/ });
  await map.click({ position: outside });
  await expect(warning).toBeVisible();
  await warning.getByRole('button', { name: 'Закрыть' }).click();
  await expect(page.locator('.map-picker__marker')).toHaveCount(0);
  await map.click({ position: { x: bounds!.width / 2, y: bounds!.height / 2 } });
  await expect(page.locator('.map-picker__marker')).toHaveCount(1);
  const selected = await page.locator('.map-picker__coordinates').textContent();
  await map.click({ position: outside });
  await expect(warning).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(warning).toBeHidden();
  await expect(page.locator('.map-picker__coordinates')).toHaveText(selected!);
  await expect(page.locator('.map-picker__marker')).toHaveCount(1);
  expect(submissions).toHaveLength(0);
  await page.getByRole('textbox', { name: 'Вопрос' }).fill('Что посеять на участке?');
  await page.getByRole('button', { name: 'Отправить' }).click();
  await expect(page.getByRole('alert')).toContainText('Точка вне Ростовской области');
  await expect(page.getByRole('textbox', { name: 'Вопрос' })).toHaveValue('Что посеять на участке?');

  await map.click({ position: { x: bounds!.width / 2 + 12, y: bounds!.height / 2 } });
  await page.getByRole('button', { name: 'Отправить' }).click();
  await expect.poll(() => submissions.length).toBe(2);
  expect(submissions[1].question).toBe('Что посеять на участке?');
  expect(submissions[1].point).not.toEqual(submissions[0].point);
});

test('a delayed old chat response cannot erase a newly completed analysis', async ({ page }) => {
  await mockTiles(page);
  const point = { lat: 47.2, lon: 39.7 };
  const chat = summary('chat-history', point);
  const oldRuns = [
    completedRun('run-2', chat.id, 'Второй анализ', point, '01'),
    completedRun('run-1', chat.id, 'Первый анализ', point, '00'),
  ];
  const latest = completedRun('run-3', chat.id, 'Новый анализ', point, '02');
  const oldDetail: ChatDetail = {
    ...chat, updated_at: '2026-12-01T10:01:00Z',
    messages: [{ role: 'user', text: 'Первый анализ' }, { role: 'assistant', text: 'Ответ 1' },
      { role: 'user', text: 'Второй анализ' }, { role: 'assistant', text: 'Ответ 2' }],
    runs: oldRuns,
  };
  const newDetail: ChatDetail = {
    ...oldDetail, updated_at: '2026-12-01T10:02:00Z',
    messages: [...oldDetail.messages, { role: 'user', text: 'Новый анализ' },
      { role: 'assistant', text: 'Ответ: Новый анализ' }],
    runs: [latest, ...oldRuns],
  };
  let detailGets = 0;
  let releaseOld!: () => void;
  const oldGate = new Promise<void>((resolve) => { releaseOld = resolve; });
  let releasePost!: () => void;
  const postGate = new Promise<void>((resolve) => { releasePost = resolve; });
  let postStarted = false;
  await page.route('**/api/**', async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const method = request.method();
    if (path === '/api/auth/me') return route.fulfill({ json: session });
    if (path === '/api/region') return route.fulfill({ json: region });
    if (path === '/api/chats' && method === 'GET') return route.fulfill({ json: [chat] });
    if (path === `/api/chats/${chat.id}` && method === 'GET') {
      detailGets += 1;
      if (detailGets === 2) {
        await oldGate;
        await route.fulfill({ json: oldDetail });
        return;
      }
      return route.fulfill({ json: detailGets >= 3 ? newDetail : oldDetail });
    }
    if (path === `/api/chats/${chat.id}/messages` && method === 'POST') {
      postStarted = true;
      await postGate;
      return route.fulfill({ status: 200, contentType: 'text/event-stream',
        body: event('started', latest.id, { point }) + event('completed', latest.id, latest.result_snapshot!) });
    }
    return route.fulfill({ status: 404, json: { detail: `Unexpected ${method} ${path}` } });
  });

  await page.goto('/');
  const archive = page.getByRole('region', { name: 'Сохранённые анализы' });
  await expect(archive.locator('.run-card')).toHaveCount(2);
  await page.getByRole('textbox', { name: 'Вопрос' }).fill('Новый анализ');
  await page.getByRole('button', { name: 'Отправить' }).click();
  await expect.poll(() => postStarted).toBe(true);
  await page.getByRole('button', { name: /Диалог 1/ }).click();
  await expect.poll(() => detailGets).toBe(2);
  releasePost();
  await expect(archive.locator('.run-card')).toHaveCount(3);

  const staleResponse = page.waitForResponse((response) =>
    new URL(response.url()).pathname === `/api/chats/${chat.id}` && response.request().method() === 'GET');
  releaseOld();
  await (await staleResponse).finished();
  await page.evaluate(() => new Promise<void>((resolve) =>
    requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
  await expect(archive.locator('.run-card')).toHaveCount(3);
  await expect(archive).toContainText('Новый анализ');
});

test('a completed stream stays visible when chat details return 503', async ({ page }) => {
  await mockTiles(page);
  const point = { lat: 47.2, lon: 39.7 };
  const chat = summary('chat-completed-stream', point);
  const saved = snapshot('Что посеять?', point);
  const posts: string[] = [];
  let detailGets = 0;
  await page.route('**/api/**', async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === '/api/auth/me') return route.fulfill({ json: session });
    if (path === '/api/region') return route.fulfill({ json: region });
    if (path === '/api/chats' && request.method() === 'GET') return route.fulfill({ json: [chat] });
    if (path === `/api/chats/${chat.id}` && request.method() === 'GET') {
      detailGets += 1;
      return detailGets === 1
        ? route.fulfill({ json: { ...chat, messages: [], runs: [] } })
        : route.fulfill({ status: 503, json: { detail: 'Детали временно недоступны' } });
    }
    if (path === `/api/chats/${chat.id}/messages` && request.method() === 'POST') {
      posts.push(request.headers()['idempotency-key']);
      return route.fulfill({ status: 200, contentType: 'text/event-stream',
        body: event('started', 'run-stream', { point }) + event('completed', 'run-stream', saved) });
    }
    return route.fulfill({ status: 404, json: { detail: `Unexpected ${path}` } });
  });

  await page.goto('/');
  await page.getByRole('textbox', { name: 'Вопрос' }).fill('Что посеять?');
  await page.getByRole('button', { name: 'Отправить' }).click();

  const archive = page.getByRole('region', { name: 'Сохранённые анализы' });
  await expect(archive.locator('.run-card')).toHaveCount(1);
  await expect(archive).toContainText('Готово');
  await expect(page.locator('.messages')).toContainText('Ответ: Что посеять?');
  await expect(page.getByRole('textbox', { name: 'Вопрос' })).toHaveValue('');
  expect(posts).toHaveLength(1);
});

test('a recovered completion updates the conversation messages', async ({ page }) => {
  await mockTiles(page);
  const point = { lat: 47.2, lon: 39.7 };
  const chat = summary('chat-recovered', point);
  const completed = completedRun('run-recovered', chat.id, 'Что посеять?', point, '02');
  const running: ChatRun = { ...completed, status: 'running', result_snapshot: null,
    updated_at: now, finished_at: null };
  let detailGets = 0;
  let posts = 0;
  await page.route('**/api/**', async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === '/api/auth/me') return route.fulfill({ json: session });
    if (path === '/api/region') return route.fulfill({ json: region });
    if (path === '/api/chats' && request.method() === 'GET') return route.fulfill({ json: [chat] });
    if (path === `/api/chats/${chat.id}` && request.method() === 'GET') {
      detailGets += 1;
      if (detailGets === 1) return route.fulfill({ json: { ...chat, messages: [], runs: [] } });
      if (detailGets === 2) return route.fulfill({ json: { ...chat, messages: [], runs: [running] } });
      return route.fulfill({ json: { ...chat, updated_at: completed.updated_at,
        messages: [{ role: 'user', text: completed.question },
          { role: 'assistant', text: 'Финальный ответ из истории' }], runs: [completed] } });
    }
    if (path === `/api/chats/${chat.id}/runs/${completed.id}`) return route.fulfill({ json: completed });
    if (path === `/api/chats/${chat.id}/messages` && request.method() === 'POST') {
      posts += 1;
      return route.fulfill({ status: 200, contentType: 'text/event-stream',
        body: event('started', completed.id, { point }) });
    }
    return route.fulfill({ status: 404, json: { detail: `Unexpected ${path}` } });
  });

  await page.goto('/');
  await page.getByRole('textbox', { name: 'Вопрос' }).fill('Что посеять?');
  await page.getByRole('button', { name: 'Отправить' }).click();

  await expect(page.locator('.messages')).toContainText('Финальный ответ из истории');
  await expect(page.getByRole('region', { name: 'Сохранённые анализы' })).toContainText('Готово');
  expect(detailGets).toBe(3);
  expect(posts).toBe(1);
});

test('an archived retry stays disabled until a recovered running stream terminates', async ({ page }) => {
  await mockTiles(page);
  const point = { lat: 47.2, lon: 39.7 };
  const chat = summary('chat-retry-recovery', point);
  const failed: ChatRun = { ...completedRun('old-failed', chat.id, 'Старый вопрос', point, '01'),
    status: 'failed', result_snapshot: null };
  const running: ChatRun = { ...completedRun('new-running', chat.id, 'Новый вопрос', point, '03'),
    status: 'running', result_snapshot: null, finished_at: null };
  let detailGets = 0;
  let runGets = 0;
  let posts = 0;
  let activeStatus: ChatRun['status'] = 'running';
  const requestKeys: string[] = [];
  await page.route('**/api/**', async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === '/api/auth/me') return route.fulfill({ json: session });
    if (path === '/api/demo') return route.fulfill({ json: { enabled: false } });
    if (path === '/api/region') return route.fulfill({ json: region });
    if (path === '/api/chats' && request.method() === 'GET') return route.fulfill({ json: [chat] });
    if (path === `/api/chats/${chat.id}` && request.method() === 'GET') {
      detailGets += 1;
      return route.fulfill({ json: { ...chat,
        updated_at: detailGets === 1 ? now : running.updated_at,
        messages: [{ role: 'user', text: failed.question }],
        runs: detailGets === 1 ? [failed] : [running, failed] } satisfies ChatDetail });
    }
    if (path === `/api/chats/${chat.id}/runs/${running.id}`) {
      runGets += 1;
      return route.fulfill({ json: { ...running, status: activeStatus } });
    }
    if (path === `/api/chats/${chat.id}/messages` && request.method() === 'POST') {
      posts += 1;
      requestKeys.push(request.headers()['idempotency-key']);
      if (posts > 1) return route.fulfill({ status: 422, json: { detail: 'point outside Rostov Oblast' } });
      return route.fulfill({ status: 200, contentType: 'text/event-stream',
        body: event('started', running.id, { point }) });
    }
    return route.fulfill({ status: 404, json: { detail: `Unexpected ${path}` } });
  });

  await page.goto('/');
  await page.getByRole('textbox', { name: 'Вопрос' }).fill(running.question);
  await page.getByRole('button', { name: 'Отправить' }).click();
  await expect(page.locator('.live-panel')).toContainText('Связь прервалась');
  await expect(page.locator('.run-card .run-badge').first()).toHaveText('Выполняется');
  await expect(page.locator('.run-card')).toHaveCount(2);
  const oldCard = page.locator('.run-card').filter({ hasText: failed.question });
  await oldCard.locator('summary').click();
  const retry = oldCard.getByRole('button', { name: `Повторить: ${failed.question}` });
  await expect(retry).toBeDisabled();
  const activeCard = page.locator('.run-card').filter({ hasText: running.question });
  await expect(activeCard.getByRole('button', { name: 'Проверить статус' })).toBeEnabled();
  expect(runGets).toBe(1);
  expect(posts).toBe(1);
  await expect(page.locator('.run-card .run-badge').first()).toHaveText('Выполняется');
  activeStatus = 'failed';
  await activeCard.getByRole('button', { name: 'Проверить статус' }).click();
  await expect(activeCard.locator('.run-badge')).toHaveText('Ошибка');
  await expect(retry).toBeEnabled();
  await retry.click();
  await expect(page.getByRole('textbox', { name: 'Вопрос' })).toHaveValue(failed.question);
  expect(posts).toBe(2);
  expect(requestKeys[1]).not.toBe(requestKeys[0]);
});

test('a delayed list preserves the new chat and its selection', async ({ page }) => {
  await mockTiles(page);
  const old = summary('chat-old', null);
  const created = summary('chat-created', null);
  let releaseList!: () => void;
  const listGate = new Promise<void>((resolve) => { releaseList = resolve; });
  await page.route('**/api/**', async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === '/api/auth/me') return route.fulfill({ json: session });
    if (path === '/api/region') return route.fulfill({ json: region });
    if (path === '/api/chats' && request.method() === 'GET') {
      await listGate;
      return route.fulfill({ json: [old] });
    }
    if (path === '/api/chats' && request.method() === 'POST') return route.fulfill({ status: 201, json: created });
    if (path === `/api/chats/${created.id}`) return route.fulfill({ json: { ...created, messages: [], runs: [] } });
    if (path === `/api/chats/${old.id}`) return route.fulfill({ json: { ...old, messages: [], runs: [] } });
    return route.fulfill({ status: 404, json: { detail: `Unexpected ${path}` } });
  });

  await page.goto('/');
  await page.getByRole('button', { name: 'Новый диалог' }).click();
  await expect(page.locator('.app-chat-list li')).toHaveCount(1);
  releaseList();

  await expect(page.locator('.app-chat-list li')).toHaveCount(2);
  await expect(page.locator('.app-chat-list button.is-selected')).toContainText('Диалог 2');
});

test('switching chats keeps a distant selected marker inside the map viewport', async ({ page }) => {
  await mockTiles(page);
  const pointA = { lat: 47.2, lon: 39.7 };
  const pointB = { lat: 49.4, lon: 43.1 };
  const chatA = summary('chat-a', pointA);
  const chatB = summary('chat-b', pointB);
  const details: Record<string, ChatDetail> = {
    [chatA.id]: { ...chatA, messages: [], runs: [] },
    [chatB.id]: { ...chatB, messages: [], runs: [] },
  };
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/auth/me') return route.fulfill({ json: session });
    if (path === '/api/region') return route.fulfill({ json: region });
    if (path === '/api/chats') return route.fulfill({ json: [chatA, chatB] });
    if (path === `/api/chats/${chatA.id}`) return route.fulfill({ json: details[chatA.id] });
    if (path === `/api/chats/${chatB.id}`) return route.fulfill({ json: details[chatB.id] });
    return route.fulfill({ status: 404, json: { detail: `Unexpected ${path}` } });
  });

  await page.goto('/');
  await expect(page.locator('.map-picker__marker')).toHaveCount(1);
  await expect(page.locator('.leaflet-overlay-pane path')).not.toHaveCount(0);
  const markerA = await page.locator('.map-picker__marker').boundingBox();
  expect(markerA).not.toBeNull();
  await page.mouse.move(markerA!.x + markerA!.width / 2, markerA!.y + markerA!.height / 2);
  await page.mouse.wheel(0, -900);
  await expect.poll(() => markerWithinMap(page)).toBe(true);

  await page.getByRole('button', { name: /Диалог 1/ }).click();
  await expect(page.locator('.map-picker__coordinates')).toContainText('49.4000');
  await expect.poll(() => markerWithinMap(page)).toBe(true);
});

test('switching to the same point or an empty chat restores the map viewport', async ({ page }) => {
  await mockTiles(page);
  const point = { lat: 47.2, lon: 39.7 };
  const chatA = summary('chat-same-a', point);
  const chatB = summary('chat-same-b', point);
  const empty = summary('chat-empty', null);
  const chats = [chatA, chatB, empty];
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/auth/me') return route.fulfill({ json: session });
    if (path === '/api/region') return route.fulfill({ json: region });
    if (path === '/api/chats') return route.fulfill({ json: chats });
    const selected = chats.find((chat) => path === `/api/chats/${chat.id}`);
    if (selected) return route.fulfill({ json: { ...selected, messages: [], runs: [] } });
    return route.fulfill({ status: 404, json: { detail: `Unexpected ${path}` } });
  });

  await page.goto('/');
  await expect(page.locator('.map-picker__marker')).toHaveCount(1);
  await expect.poll(() => markerWithinMap(page)).toBe(true);
  await panMapAway(page);
  await expect.poll(() => markerWithinMap(page)).toBe(false);

  await page.getByRole('button', { name: /Диалог 2/ }).click();
  await expect.poll(() => markerWithinMap(page)).toBe(true);
  await panMapAway(page);
  await expect.poll(() => regionWithinMap(page)).toBe(false);

  await page.getByRole('button', { name: /Диалог 1/ }).click();
  await expect(page.locator('.map-picker__marker')).toHaveCount(0);
  await expect.poll(() => regionWithinMap(page)).toBe(true);
});

test('dialog navigation, map, and conversation keep their layout across viewport sizes', async ({ page }) => {
  await mockTiles(page);
  const first = summary('chat-layout-first', { lat: 47.2, lon: 39.7 });
  const second = summary('chat-layout-second', null);
  const detail: ChatDetail = {
    ...first,
    messages: [
      { role: 'user', text: 'Что посеять?' },
      { role: 'assistant', text: 'Посейте ячмень.' },
    ],
    runs: [],
  };
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/demo') return route.fulfill({ json: { enabled: false } });
    if (path === '/api/auth/me') return route.fulfill({ json: session });
    if (path === '/api/region') return route.fulfill({ json: region });
    if (path === '/api/chats') return route.fulfill({ json: [first, second] });
    if (path === `/api/chats/${first.id}`) return route.fulfill({ json: detail });
    return route.fulfill({ status: 404, json: { detail: `Unexpected ${path}` } });
  });

  const dialogNavigation = page.getByRole('navigation', { name: 'История диалогов' });
  const mapSection = page.getByRole('region', { name: 'Участок' });
  const conversation = page.getByRole('region', { name: 'Диалог и результаты' });
  const bounds = async () => {
    const [navigation, map, chat] = await Promise.all([
      dialogNavigation.boundingBox(), mapSection.boundingBox(), conversation.boundingBox(),
    ]);
    if (!navigation || !map || !chat) throw new Error('A layout section has no visible bounds');
    return { navigation, map, chat };
  };
  const expectNoHorizontalOverflow = async () => {
    await expect.poll(() => page.evaluate(() =>
      document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(1);
  };

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/');
  await expect(dialogNavigation).toBeVisible();
  await expect(page.locator('.leaflet-container')).toBeVisible();
  await expect(conversation).toContainText('Посейте ячмень.');
  const desktop = await bounds();
  expect(desktop.navigation.x + desktop.navigation.width).toBeLessThanOrEqual(desktop.chat.x);
  expect(desktop.chat.x + desktop.chat.width).toBeLessThanOrEqual(desktop.map.x);
  await expectNoHorizontalOverflow();
  expect(await page.evaluate(() => window.scrollY)).toBe(0);
  const chatPanel = page.getByRole('region', { name: 'Чат с советником' });
  const chatPanelBox = await chatPanel.boundingBox();
  if (!chatPanelBox) throw new Error('Chat panel has no visible bounds');
  for (const control of [
    chatPanel.getByRole('textbox', { name: 'Вопрос' }),
    chatPanel.getByRole('button', { name: 'Отправить' }),
  ]) {
    const box = await control.boundingBox();
    if (!box) throw new Error('Chat composer control has no visible bounds');
    expect(box.x).toBeGreaterThanOrEqual(chatPanelBox.x);
    expect(box.y).toBeGreaterThanOrEqual(chatPanelBox.y);
    expect(box.x + box.width).toBeLessThanOrEqual(chatPanelBox.x + chatPanelBox.width);
    expect(box.y + box.height).toBeLessThanOrEqual(chatPanelBox.y + chatPanelBox.height);
    await expect(control).toBeInViewport({ ratio: 1 });
  }

  await page.setViewportSize({ width: 390, height: 844 });
  const menuButton = page.getByRole('button', { name: 'Открыть меню' });
  await expect(menuButton).toBeVisible();
  await expect(dialogNavigation).not.toBeInViewport();
  await menuButton.click();
  await expect(page.locator('.app-sidebar__close')).toBeFocused();
  await expect(dialogNavigation).toBeInViewport();
  await page.keyboard.press('Tab');
  await expect(page.getByRole('button', { name: 'Новый диалог' })).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(menuButton).toBeFocused();
  await menuButton.click();
  await page.getByRole('button', { name: 'Закрыть меню' }).last().click();
  await expect(menuButton).toBeFocused();
  await page.getByRole('link', { name: /Перейти к карте участка/ }).click();
  await expect(mapSection).toBeInViewport();
  await expect(mapSection).toBeVisible();
  await expect(conversation).toBeVisible();
  const [mobileMap, mobileChat] = await Promise.all([mapSection.boundingBox(), conversation.boundingBox()]);
  if (!mobileMap || !mobileChat) throw new Error('A mobile layout section has no visible bounds');
  expect(mobileChat.y + mobileChat.height).toBeLessThanOrEqual(mobileMap.y);
  for (const section of [conversation, mapSection]) {
    await section.scrollIntoViewIfNeeded();
    await expect(section).toBeInViewport();
  }
  const mobileChatPanel = page.getByRole('region', { name: 'Чат с советником' });
  await mobileChatPanel.scrollIntoViewIfNeeded();
  await expect(mobileChatPanel.getByRole('textbox', { name: 'Вопрос' })).toBeInViewport({ ratio: 1 });
  await expect(mobileChatPanel.getByRole('button', { name: 'Отправить' })).toBeInViewport({ ratio: 1 });
  await expectNoHorizontalOverflow();
});

test('send button stays fully visible when the question field grows', async ({ page }) => {
  await mockTiles(page);
  const chat = summary('chat-tall-composer', { lat: 47.2, lon: 39.7 });
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/demo') return route.fulfill({ json: { enabled: false } });
    if (path === '/api/auth/me') return route.fulfill({ json: session });
    if (path === '/api/region') return route.fulfill({ json: region });
    if (path === '/api/chats') return route.fulfill({ json: [chat] });
    if (path === `/api/chats/${chat.id}`) return route.fulfill({ json: { ...chat, messages: [], runs: [] } });
    return route.fulfill({ status: 404, json: { detail: `Unexpected ${path}` } });
  });

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/');
  const panel = page.getByRole('region', { name: 'Чат с советником' });
  const question = panel.getByRole('textbox', { name: 'Вопрос' });
  const send = panel.getByRole('button', { name: 'Отправить' });
  await expect(question).toBeVisible();
  await question.evaluate((element) => { element.style.height = '600px'; });
  const panelBox = await panel.boundingBox();
  const sendBox = await send.boundingBox();
  if (!panelBox || !sendBox) throw new Error('Chat panel or send button has no visible bounds');
  expect(await page.evaluate(() => window.scrollY)).toBe(0);
  expect(sendBox.y).toBeGreaterThanOrEqual(panelBox.y);
  expect(sendBox.y + sendBox.height).toBeLessThanOrEqual(panelBox.y + panelBox.height);
  await expect(send).toBeInViewport({ ratio: 1 });
});

test('opening a long chat and starting analysis keep the newest content in view', async ({ page }) => {
  await mockTiles(page);
  const point = { lat: 47.2, lon: 39.7 };
  const shortChat = summary('chat-short-history', point);
  const longChat = summary('chat-long-history', point);
  const lastText = 'Последний ответ длинного диалога';
  const messages: ChatDetail['messages'] = Array.from({ length: 40 }, (_, index) => ({
    role: index % 2 === 0 ? 'user' : 'assistant',
    text: `Старое сообщение ${index + 1}`,
  }));
  messages.push({ role: 'assistant', text: lastText });
  const longDetail: ChatDetail = { ...longChat, messages, runs: [] };
  let releasePost!: () => void;
  const postGate = new Promise<void>((resolve) => { releasePost = resolve; });
  await page.route('**/api/**', async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === '/api/demo') return route.fulfill({ json: { enabled: false } });
    if (path === '/api/auth/me') return route.fulfill({ json: session });
    if (path === '/api/region') return route.fulfill({ json: region });
    if (path === '/api/chats' && request.method() === 'GET') return route.fulfill({ json: [shortChat, longChat] });
    if (path === `/api/chats/${shortChat.id}`) return route.fulfill({ json: { ...shortChat, messages: [], runs: [] } });
    if (path === `/api/chats/${longChat.id}`) return route.fulfill({ json: longDetail });
    if (path === `/api/chats/${longChat.id}/messages` && request.method() === 'POST') {
      await postGate;
      return route.fulfill({ status: 422, json: { detail: 'test request released' } });
    }
    return route.fulfill({ status: 404, json: { detail: `Unexpected ${path}` } });
  });

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/');
  await page.getByRole('button', { name: /Диалог 1/ }).click();
  const conversation = page.getByRole('region', { name: 'Диалог и результаты' });
  const latest = conversation.getByText(lastText, { exact: true });
  await expect(latest).toHaveCount(1);
  await expect.poll(() => conversation.evaluate((element) => element.scrollHeight - element.clientHeight))
    .toBeGreaterThan(0);
  const conversationBox = await conversation.boundingBox();
  const latestBox = await latest.boundingBox();
  if (!conversationBox || !latestBox) throw new Error('Conversation or latest message has no visible bounds');
  expect.soft(latestBox.y, 'last message starts inside the conversation viewport')
    .toBeGreaterThanOrEqual(conversationBox.y);
  expect.soft(latestBox.y + latestBox.height, 'last message ends inside the conversation viewport')
    .toBeLessThanOrEqual(conversationBox.y + conversationBox.height);

  try {
    await page.getByRole('textbox', { name: 'Вопрос' }).fill('Новый вопрос');
    await page.getByRole('button', { name: 'Отправить' }).click();
    const liveHeading = conversation.getByText('Готовлю ответ…', { exact: true });
    await expect(liveHeading).toHaveCount(1);
    const liveBox = await liveHeading.boundingBox();
    const viewport = await conversation.boundingBox();
    if (!liveBox || !viewport) throw new Error('Conversation or live analysis has no visible bounds');
    expect.soft(liveBox.y, 'live analysis starts inside the conversation viewport')
      .toBeGreaterThanOrEqual(viewport.y);
    expect.soft(liveBox.y + liveBox.height, 'live analysis heading ends inside the conversation viewport')
      .toBeLessThanOrEqual(viewport.y + viewport.height);
  } finally {
    releasePost();
  }
});

