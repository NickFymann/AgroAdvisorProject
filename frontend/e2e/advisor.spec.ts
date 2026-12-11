import { expect, test } from '@playwright/test';
import type {
  AdvisorResult, ChatDetail, ChatRun, ChatSummary,
  Forecast, Point, ResultSnapshot, SourceStatus,
} from '../src/types';

const chatId = '00000000-0000-4000-8000-000000000001';
const runIds = [
  '00000000-0000-4000-8000-000000000011',
  '00000000-0000-4000-8000-000000000012',
];
const now = '2026-12-01T10:00:00Z';

const crops = [
  { id: '1232', name: 'Ячмень обыкновенный', form: 'яровая',
    optimal: { temperature: [15, 20], annual_precipitation: [500, 1000], soil_ph: [6.5, 7.5] },
    care: 'Регулярно осматривайте молодые всходы.' },
  { id: '1191', name: 'Подсолнечник', form: 'яровая',
    optimal: { temperature: [17, 34], annual_precipitation: [600, 1000], soil_ph: [6, 7.5] },
    care: 'Следите за сорняками в междурядьях.' },
  { id: '2114', name: 'Пшеница мягкая', form: 'озимая',
    optimal: { temperature: [15, 23], annual_precipitation: [750, 900], soil_ph: [6, 7] },
    care: 'После зимы оцените густоту посева.' },
];
const barleyAdvice = 'Осматривайте посев ячменя с начала кущения.';
const sunflowerAdvice = 'Следите за влажностью почвы при формировании корзинки.';

const region = {
  type: 'Feature',
  properties: { shapeName: 'Ростовская область', attribution: '© OpenStreetMap contributors; geoBoundaries' },
  geometry: {
    type: 'Polygon',
    coordinates: [[[39, 46.6], [41, 46.6], [41, 48.2], [39, 48.2], [39, 46.6]]],
  },
};

const transparentTile = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL/nwAAAABJRU5ErkJggg==',
  'base64',
);

function forecast(unavailable: boolean): Forecast {
  return {
    source: 'Open-Meteo',
    available: !unavailable, timezone: 'Europe/Moscow', retrieved_at: now,
    days: unavailable ? [] : [
      { date: '2026-12-02', temperature_max_c: 9, temperature_min_c: 2, precipitation_mm: 0.4 },
      { date: '2026-12-03', temperature_max_c: 7, temperature_min_c: 1, precipitation_mm: 1.2 },
      { date: '2026-12-04', temperature_max_c: 8, temperature_min_c: 0, precipitation_mm: 0 },
    ],
    temperature_unit: '°C', precipitation_unit: 'mm',
    reason: unavailable ? 'provider_error:ReadTimeout' : null, partial: false,
  };
}

function sourceStatuses(unavailable: boolean): Record<string, SourceStatus> {
  return {
    climate: { name: 'climate', source: 'NASA POWER', available: true, partial: false, reason: null },
    forecast: { name: 'forecast', source: 'Open-Meteo', available: !unavailable,
      partial: false, reason: unavailable ? 'provider_error:ReadTimeout' : null },
    soil: { name: 'soil', source: 'SoilGrids', available: !unavailable,
      partial: false, reason: unavailable ? 'no_data_at_point' : null },
    crop_search: { name: 'crop_search', source: 'pgvector / ECOCROP', available: true, reason: null },
    model: { name: 'model', source: 'demo', available: true, reason: null },
  };
}

function snapshot(question: string, point: Point, unavailable: boolean): ResultSnapshot {
  const result: AdvisorResult = {
    kind: 'analysis', point, question, recommendation_ids: unavailable ? [] : ['1232', '1191'],
    care_advice: unavailable ? {} : { '1232': barleyAdvice, '1191': sunflowerAdvice },
    forecast: forecast(unavailable),
    sources: sourceStatuses(unavailable),
    answer: unavailable
      ? 'Часть данных недоступна; сравнение по известным критериям сохранено.'
      : 'Для участка подходят ячмень и подсолнечник.',
    model: { name: 'demo', available: true, reason: null },
  };
  return { result };
}

function sse(kind: string, runId: string, data: object): string {
  return `event: ${kind}\ndata: ${JSON.stringify({ run_id: runId, ...data })}\n\n`;
}

test('a farmer can request a new comparison and see which field data is missing', async ({ page }) => {
  const session = {
    id: '00000000-0000-4000-8000-000000000099',
    username: 'farmer', csrf_token: 'csrf-demo',
  };
  const summary: ChatSummary = {
    id: chatId, owner_id: session.id, adk_session_id: chatId, point: null,
    created_at: now, updated_at: now,
  };
  const detail: ChatDetail = { ...summary, messages: [], runs: [] };
  const submissions: { question: string; point: Point; csrf: string | undefined; key: string | undefined }[] = [];
  let created = false;

  await page.route(/^https:\/\/[abc]\.tile\.openstreetmap\.org\//, (route) =>
    route.fulfill({ status: 200, contentType: 'image/png', body: transparentTile }));
  await page.route('**/api/**', async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const method = request.method();
    const authenticated = request.headers().cookie?.includes('agronom_session=demo') ?? false;
    if (path === '/api/auth/me' && method === 'GET') {
      await route.fulfill(authenticated ? { json: session } : { status: 401, json: { detail: 'Authentication required' } });
      return;
    }
    if (path === '/api/auth/login' && method === 'POST') {
      const credentials = request.postDataJSON() as { email?: string; password?: string };
      if (credentials.email !== 'farmer@example.test' || credentials.password !== 'demo') {
        await route.fulfill({ status: 401, json: { detail: 'Invalid credentials' } });
        return;
      }
      await route.fulfill({
        json: session,
        headers: { 'set-cookie': 'agronom_session=demo; Path=/api; HttpOnly; SameSite=Lax' },
      });
      return;
    }
    if (path === '/api/region' && method === 'GET') {
      await route.fulfill({ json: region });
      return;
    }
    if (path === '/api/crops' && method === 'GET' && authenticated) {
      await route.fulfill({ json: crops });
      return;
    }
    if (path.startsWith('/api/chats') && !authenticated) {
      await route.fulfill({ status: 401, json: { detail: 'Authentication required' } });
      return;
    }
    if (path === '/api/chats' && method === 'GET') {
      await route.fulfill({ json: created ? [summary] : [] });
      return;
    }
    if (path === '/api/chats' && method === 'POST') {
      created = true;
      await route.fulfill({ status: 201, json: summary });
      return;
    }
    if (path === `/api/chats/${chatId}` && method === 'GET') {
      await route.fulfill({ json: detail });
      return;
    }
    if (path.startsWith(`/api/chats/${chatId}/runs/`) && method === 'GET') {
      const run = detail.runs.find((item) => path.endsWith(item.id));
      await route.fulfill(run ? { json: run } : { status: 404, json: { detail: 'run not found' } });
      return;
    }
    if (path === `/api/chats/${chatId}/messages` && method === 'POST') {
      const body = request.postDataJSON() as { question: string; point: Point };
      const headers = request.headers();
      submissions.push({ question: body.question, point: body.point,
        csrf: headers['x-csrf-token'], key: headers['idempotency-key'] });
      const unavailable = submissions.length === 2;
      const runId = runIds[submissions.length - 1];
      const saved = snapshot(body.question, body.point, unavailable);
      const run: ChatRun = {
        id: runId, chat_id: chatId, question: body.question,
        idempotency_key: headers['idempotency-key'], point: body.point,
        status: 'completed', result_snapshot: saved,
        created_at: now, updated_at: now, finished_at: now,
      };
      summary.point = body.point;
      detail.point = body.point;
      detail.runs.unshift(run);
      detail.messages.push({ role: 'user', text: body.question, run_id: runId },
        { role: 'assistant', text: saved.result.answer ?? '', run_id: runId });
      const stream = [
        sse('started', runId, { point: body.point }),
        ...Object.values(saved.result.sources).map((status) => sse('source_status', runId, status)),
        sse('comparison_ready', runId, { recommendation_ids: saved.result.recommendation_ids }),
        sse('completed', runId, saved),
      ].join('');
      await route.fulfill({ status: 200, contentType: 'text/event-stream', body: stream });
      return;
    }
    await route.fulfill({ status: 404, json: { detail: `Unexpected API request: ${method} ${path}` } });
  });

  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'Добро пожаловать' })).toBeVisible();
  await page.getByLabel('Почта').fill('farmer@example.test');
  await page.getByLabel('Пароль').fill('demo');
  await page.getByRole('button', { name: 'Войти' }).click();
  await page.getByRole('button', { name: 'Новый диалог' }).click();
  await expect(page.getByText(/Граница:.*geoBoundaries/)).toBeVisible();
  await page.locator('.leaflet-container').click();
  await expect(page.locator('.map-picker__marker')).toHaveCount(1);

  await page.getByLabel('Вопрос', { exact: true }).fill('Что посеять на участке?');
  await page.getByRole('button', { name: 'Отправить' }).click();
  const first = page.locator('.saved-runs .run-card').first();
  await expect(first.locator('.results-card')).toHaveCount(0);
  await expect(first.locator('.results-forecast__day')).toHaveCount(3);
  const cards = page.locator('.message-assistant').first().locator('.crop-card');
  await expect(cards.getByRole('heading', { level: 3 })).toHaveText(['Ячмень обыкновенный', 'Подсолнечник']);
  await expect(cards.nth(0)).toContainText(barleyAdvice);
  await expect(cards.nth(1)).toContainText(sunflowerAdvice);
  await expect(cards.getByRole('link')).toHaveCount(0);
  await expect(first.getByRole('link')).toHaveCount(0);
  expect(submissions).toHaveLength(1);
  expect(submissions[0].csrf).toBe('csrf-demo');
  expect(submissions[0].key).toBeTruthy();
  expect(submissions[0].point.lat).toBeGreaterThan(46.6);
  expect(submissions[0].point.lon).toBeGreaterThan(39);

  await page.reload();
  await expect(page.locator('.saved-runs .run-card')).toHaveCount(1);
  await expect(cards.nth(1)).toContainText(sunflowerAdvice);
  await expect(page.locator('.map-picker__marker')).toHaveCount(1);
  await page.getByLabel('Вопрос', { exact: true }).fill('Сравни культуры для участка заново по свежим данным.');
  await page.getByRole('button', { name: 'Отправить' }).click();

  const latest = page.locator('.saved-runs .run-card').first();
  await expect(page.locator('.saved-runs .run-card')).toHaveCount(2);
  await expect(latest.locator('.results-card')).toHaveCount(0);
  await expect(latest).toContainText('Прогноз недоступен.');
  await expect(page.locator('.message-assistant').last()).toContainText('Часть данных недоступна');
  await expect(page.locator('.message-assistant').last().locator('.crop-card')).toHaveCount(0);
  expect(submissions).toHaveLength(2);
  expect(submissions[1].point).toEqual(submissions[0].point);
  expect(submissions[1].key).not.toBe(submissions[0].key);
});
