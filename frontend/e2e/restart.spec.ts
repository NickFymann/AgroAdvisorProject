import { expect, test, type Page } from '@playwright/test';
import type { ChatDetail, ChatSummary, Point } from '../src/types';
import { assertDemoApi, clickMapPoint, createChat, login, requireDemoUser, submitQuestion } from './demo-helpers';

const westField: Point = { lat: 47.25, lon: 38.5 };
const stage = process.env.E2E_STAGE;
if (stage && stage !== 'before-restart' && stage !== 'after-restart') {
  throw new Error('E2E_STAGE must be before-restart or after-restart.');
}

function restartToken(): string {
  const token = process.env.E2E_RESTART_TOKEN;
  if (!token || !/^[a-zA-Z0-9_-]{8,64}$/.test(token)) {
    throw new Error('Set the same unique E2E_RESTART_TOKEN (8–64 letters, digits, _ or -) in both stages.');
  }
  return token;
}

async function findChatWithQuestion(page: Page, question: string): Promise<{ chatId: string; index: number } | null> {
  const listResponse = await page.context().request.get('/api/chats');
  expect(listResponse.status()).toBe(200);
  const list = await listResponse.json() as ChatSummary[];
  const matches: Array<{ chatId: string; index: number }> = [];
  for (const [index, chat] of list.entries()) {
    const detailResponse = await page.context().request.get(`/api/chats/${chat.id}`);
    expect(detailResponse.status()).toBe(200);
    const detail = await detailResponse.json() as ChatDetail;
    if (detail.runs.some((run) => run.question === question)) {
      matches.push({ chatId: chat.id, index });
    }
  }
  if (matches.length > 1) throw new Error(`Restart token matched ${matches.length} chats; use a new token.`);
  return matches[0] ?? null;
}

test.describe('persistent conversation across an API container restart', () => {
  test.skip(!stage, 'Set E2E_STAGE=before-restart or after-restart to run a restart stage.');

  test('stage one saves an analysis before restarting the API', async ({ page }) => {
    test.skip(stage !== 'before-restart');
    test.setTimeout(180_000);
    const user = requireDemoUser(1);
    const token = restartToken();
    const question = `Проверка рестарта ${token}: что посеять?`;
    await assertDemoApi(page);
    await login(page, user);
    expect(await findChatWithQuestion(page, question)).toBeNull();
    const chatId = await createChat(page);
    await clickMapPoint(page, westField);
    await submitQuestion(page, question);
    const run = page.locator('.saved-runs .run-card').first();
    await expect(run).toContainText(question, { timeout: 90_000 });
    await expect(run.locator('.run-badge')).toHaveText('Готово');
    await expect(run.locator('.results-card')).toHaveCount(0);
    expect((await findChatWithQuestion(page, question))?.chatId).toBe(chatId);
    console.log(`Restart stage one saved chat ${chatId}; now run docker compose restart api.`);
  });

  test('stage two restores the saved chat and continues it after restarting the API', async ({ page }) => {
    test.skip(stage !== 'after-restart');
    test.setTimeout(180_000);
    const user = requireDemoUser(1);
    const token = restartToken();
    const originalQuestion = `Проверка рестарта ${token}: что посеять?`;
    const followupQuestion = 'Когда сеять рекомендованный ячмень?';
    await assertDemoApi(page);
    await login(page, user);
    const found = await findChatWithQuestion(page, originalQuestion);
    expect(found, 'Stage one must have persisted its analysis in the same database volume.').not.toBeNull();
    const { chatId, index } = found!;
    await expect(page.locator('.app-chat-list li button').nth(index)).toBeVisible();
    await page.locator('.app-chat-list li button').nth(index).click();
    await expect(page.locator('.saved-runs .run-card').first()).toContainText(originalQuestion);
    await expect(page.locator('.saved-runs .run-card').first().locator('.results-card')).toHaveCount(0);
    await expect(page.locator('.map-picker__marker')).toHaveCount(1);
    await submitQuestion(page, followupQuestion);
    await expect(page.locator('.message-assistant')).toHaveCount(2, { timeout: 90_000 });
    await expect(page.locator('.message-assistant').last().locator('.crop-card')).toHaveCount(0);
    await expect(page.locator('.saved-runs .run-card')).toHaveCount(1);
    await expect(page.locator('.messages .message-user')).toHaveCount(2);
    const detailResponse = await page.context().request.get(`/api/chats/${chatId}`);
    expect(detailResponse.status()).toBe(200);
    const detail = await detailResponse.json() as ChatDetail;
    expect(detail.runs.map((run) => run.question)).toEqual(expect.arrayContaining([originalQuestion, followupQuestion]));
    expect(detail.runs.every((run) => run.status === 'completed')).toBe(true);
  });
});
