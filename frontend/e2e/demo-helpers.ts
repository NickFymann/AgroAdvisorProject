import { expect, type APIResponse, type Page, type Request, type Response } from '@playwright/test';
import type { Point } from '../src/types';

export type DemoUser = { username: string; password: string };

export function requireDemoUser(index: 1 | 2): DemoUser {
  if (process.env.DEMO_MODE !== '1') {
    throw new Error('Live E2E requires DEMO_MODE=1 on the Compose demo stack; no analysis was sent.');
  }
  const username = process.env[`E2E_USER_${index}`];
  const password = process.env[`E2E_PASSWORD_${index}`];
  if (!username || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(username) || !password || password.length < 8) {
    throw new Error(`Set E2E_USER_${index} to a test email and E2E_PASSWORD_${index} to a password of at least eight characters.`);
  }
  return { username, password };
}

export async function assertDemoApi(page: Page): Promise<void> {
  const deadline = Date.now() + 45_000;
  while (true) {
    let response: APIResponse | null = null;
    try {
      response = await page.context().request.get('/api/demo', { timeout: 3_000 });
    } catch {
      // Compose may have started the API container before Uvicorn opened its port.
    }
    if (response?.status() === 200) {
      const state = await response.json() as { enabled?: boolean; as_of?: string };
      if (state.enabled !== true || state.as_of !== '2026-12-01') {
        throw new Error('The API is not in the dated demo mode; no analysis was sent.');
      }
      return;
    }
    if (response && ![502, 503, 504].includes(response.status())) {
      throw new Error(`The API is not the demo build (/api/demo returned ${response.status()}); no analysis was sent.`);
    }
    if (Date.now() >= deadline) {
      throw new Error('The demo API did not become ready within 45 seconds; no analysis was sent.');
    }
    await new Promise((resolve) => setTimeout(resolve, 1_000));
  }
}

export async function login(page: Page, user: DemoUser): Promise<void> {
  await page.goto('/');
  const origin = new URL(page.url()).origin;
  const registration = await page.context().request.post('/api/auth/register', {
    data: { email: user.username, password: user.password },
    headers: { Origin: origin },
  });
  if (registration.status() === 201) {
    await page.reload();
    await expect(page.locator('.app-sidebar__username')).toContainText(user.username);
    return;
  }
  expect(registration.status()).toBe(409);
  await expect(page.getByRole('heading', { name: 'Добро пожаловать' })).toBeVisible();
  await page.getByLabel('Почта').fill(user.username);
  await page.getByLabel('Пароль').fill(user.password);
  await page.getByRole('button', { name: 'Войти' }).click();
  await expect(page.locator('.app-sidebar__username')).toContainText(user.username);
}

export async function createChat(page: Page): Promise<string> {
  const created = page.waitForResponse((response) =>
    new URL(response.url()).pathname === '/api/chats' && response.request().method() === 'POST');
  await page.getByRole('button', { name: 'Новый диалог' }).click();
  const response = await created;
  expect(response.status()).toBe(201);
  const chat = await response.json() as { id: string };
  await expect(page.locator('.app-map-section')).toBeVisible();
  return chat.id;
}

// Recreate the map's fitBounds calculation at the same viewport size, then use a real click.
// This keeps the fixture coordinate stable across browser sizes and display scaling.
export async function clickMapPoint(page: Page, target: Point): Promise<Point> {
  await expect(page.locator('.map-picker__credit')).toBeVisible();
  await page.addScriptTag({ path: 'node_modules/leaflet/dist/leaflet.js' });
  const position = await page.evaluate(async ({ lat, lon }) => {
    const leaflet = (window as typeof window & { L?: typeof import('leaflet') }).L;
    if (!leaflet) throw new Error('Leaflet script was not loaded');
    const regionResponse = await fetch('/api/region', { credentials: 'same-origin' });
    if (!regionResponse.ok) throw new Error(`Region request failed: ${regionResponse.status}`);
    const region = await regionResponse.json();
    const canvas = document.querySelector<HTMLElement>('.map-picker__canvas');
    if (!canvas) throw new Error('Map canvas is missing');
    const { width, height } = canvas.getBoundingClientRect();
    const clone = document.createElement('div');
    clone.style.cssText = `position:fixed;left:-10000px;top:0;width:${width}px;height:${height}px`;
    document.body.append(clone);
    const map = leaflet.map(clone, { zoomControl: false, attributionControl: false });
    try {
      map.setView([47.5, 40.1], 7);
      map.fitBounds(leaflet.geoJSON(region).getBounds(), { padding: [20, 20], animate: false });
      const { x, y } = map.latLngToContainerPoint([lat, lon]);
      if (x < 0 || y < 0 || x > width || y > height) {
        throw new Error(`Demo point (${lat}, ${lon}) is outside the visible map`);
      }
      return { x, y };
    } finally {
      map.remove();
      clone.remove();
    }
  }, target);

  await page.locator('.map-picker__canvas').click({ position });
  await expect(page.locator('.map-picker__marker')).toHaveCount(1);
  const coordinateText = await page.locator('.map-picker__coordinates').textContent();
  const match = coordinateText?.match(/Широта (-?\d+(?:\.\d+)?)°, долгота (-?\d+(?:\.\d+)?)°/);
  if (!match) throw new Error(`Selected map coordinates are missing: ${coordinateText}`);
  const selected = { lat: Number(match[1]), lon: Number(match[2]) };
  // Leaflet rounds the projected pixel; the demo fixtures accept clicks within 0.08°.
  expect(Math.abs(selected.lat - target.lat)).toBeLessThan(0.07);
  expect(Math.abs(selected.lon - target.lon)).toBeLessThan(0.07);
  return selected;
}

export async function submitQuestion(page: Page, question: string): Promise<{ request: Request; response: Response }> {
  const requestPromise = page.waitForRequest((request) =>
    new URL(request.url()).pathname.endsWith('/messages') && request.method() === 'POST');
  const responsePromise = page.waitForResponse((response) =>
    new URL(response.url()).pathname.endsWith('/messages') && response.request().method() === 'POST');
  await page.getByLabel('Вопрос', { exact: true }).fill(question);
  await page.getByRole('button', { name: 'Отправить' }).click();
  const [request, response] = await Promise.all([requestPromise, responsePromise]);
  expect(response.status()).toBe(200);
  expect(response.headers()['content-type']).toContain('text/event-stream');
  return { request, response };
}
