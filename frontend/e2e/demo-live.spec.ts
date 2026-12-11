import { randomUUID } from 'node:crypto';
import { expect, test, type Page, type Request } from '@playwright/test';
import type { ChatDetail, ChatRun, Point } from '../src/types';
import { assertDemoApi, clickMapPoint, createChat, login, requireDemoUser, submitQuestion } from './demo-helpers';

const westField: Point = { lat: 47.25, lon: 38.5 };
const northField: Point = { lat: 49.1, lon: 41.0 };
const rostovUrban: Point = { lat: 47.2357, lon: 39.7015 };

type StreamWindow = Window & { chatResponses: Map<string, Promise<string>> };

// Chromium's network inspector does not retain fetch-stream response bodies.
// Read a second branch of the real browser response without intercepting it.
async function observeChatStreams(page: Page) {
  await page.addInitScript(() => {
    const responses = new Map<string, Promise<string>>();
    (window as StreamWindow).chatResponses = responses;
    const fetch = window.fetch.bind(window);
    window.fetch = async (input, init) => {
      const response = await fetch(input, init);
      if (new URL(response.url).pathname.endsWith('/messages')) {
        const key = new Headers(init?.headers).get('Idempotency-Key');
        if (key) responses.set(key, response.clone().text());
      }
      return response;
    };
  });
}

async function chatStream(page: Page, request: Request): Promise<string> {
  const key = request.headers()['idempotency-key'];
  await page.waitForFunction((id) => (window as StreamWindow).chatResponses.has(id), key);
  return page.evaluate((id) => (window as StreamWindow).chatResponses.get(id)!, key);
}

async function savedRun(page: Page, chatId: string, question: string): Promise<ChatRun> {
  const response = await page.context().request.get(`/api/chats/${chatId}`);
  expect(response.status()).toBe(200);
  const detail = await response.json() as ChatDetail;
  const run = detail.runs.find((item) => item.question === question);
  expect(run, `The database should contain the run for ${question}`).toBeDefined();
  return run!;
}

test('chat answers without a field and starts analysis only when a field is selected and requested', async ({ page }) => {
  test.setTimeout(180_000);
  await observeChatStreams(page);
  await assertDemoApi(page);
  await login(page, requireDemoUser(1));
  const chatId = await createChat(page);
  const conversation = [
    { question: 'Привет!', reply: /здравств|привет|добрый/i },
    { question: 'Что ты умеешь?', reply: /культур|растен|посев|сеять/i },
    { question: 'Напиши скрипт на Python для сортировки списка.', reply: /агроном|культур|растен|посев|участк/i },
    { question: 'Что посеять на моём участке?', reply: /карт|точк/i },
  ];
  const replies = page.locator('.messages .message-assistant > p');
  let greetingRequest: Request | undefined;
  for (const [index, turn] of conversation.entries()) {
    const submission = await submitQuestion(page, turn.question);
    greetingRequest ??= submission.request;
    expect(submission.request.postDataJSON().point ?? null).toBeNull();
    const frames = await chatStream(page, submission.request);
    expect(frames.match(/^event: .+$/gm)).toEqual(['event: started', 'event: completed']);
    await expect(replies).toHaveCount(index + 1);
    await expect(replies.last()).toContainText(turn.reply);
    await expect(replies.last()).not.toContainText(/https?:\/\/|\bdef\s+|\bprint\s*\(/i);
    const saved = await savedRun(page, chatId, turn.question);
    expect(saved.point).toBeNull();
    expect(saved.result_snapshot?.result).toMatchObject({ kind: 'conversation', point: null });
    expect(saved.result_snapshot?.result).not.toHaveProperty('assessments');
    expect(saved.result_snapshot?.result.forecast).toBeUndefined();
  }
  await expect(page.locator('.saved-runs, .results-forecast, .crop-card')).toHaveCount(0);
  const priorReplies = await replies.allTextContents();
  await page.reload();
  await expect(replies).toHaveText(priorReplies);
  await expect(page.locator('.map-picker__marker')).toHaveCount(0);

  await clickMapPoint(page, westField);
  const thanks = await submitQuestion(page, 'Спасибо!');
  expect((await chatStream(page, thanks.request)).match(/^event: .+$/gm)).toEqual(['event: started', 'event: completed']);
  await expect(replies).toHaveCount(5);
  await expect(replies.last()).toContainText(/пожалуйста|обращайтесь/i);
  await expect(page.locator('.saved-runs')).toHaveCount(0);
  const recommendation = 'Теперь подбери культуры для выбранного участка.';
  const analysis = await submitQuestion(page, recommendation);
  const frames = await chatStream(page, analysis.request);
  expect(frames).toContain('event: source_status');
  expect(frames).toContain('event: comparison_ready');
  await expect(replies).toHaveCount(6);
  await expect(replies.last()).toContainText(/ячмен|пшениц|посев/i);
  await expect(replies.last()).not.toContainText(/https?:\/\//i);
  await expect(page.locator('.saved-runs .run-card')).toHaveCount(1);
  await expect(page.locator('.results-card')).toHaveCount(0);
  const saved = await savedRun(page, chatId, recommendation);
  expect(saved.result_snapshot?.result.kind).toBe('analysis');
  expect(saved.result_snapshot?.result.recommendation_ids?.length).toBeGreaterThan(0);
  const advice = saved.result_snapshot?.result.care_advice ?? {};
  const selectedIds = saved.result_snapshot?.result.recommendation_ids ?? [];
  expect(Object.keys(advice).sort()).toEqual([...selectedIds].sort());
  const selectedCards = page.locator('.message-assistant').last().locator('.crop-card');
  await expect(selectedCards).toHaveCount(selectedIds.length);
  for (const [index, id] of selectedIds.entries()) {
    await expect(selectedCards.nth(index)).toContainText(advice[id]);
    await expect(selectedCards.nth(index)).not.toContainText(/https?:\/\/|data_version|source_url/);
  }
  expect(saved.result_snapshot?.result).not.toHaveProperty('assessments');
  expect(saved.result_snapshot).not.toHaveProperty('growth_windows');
  expect(frames).not.toMatch(/"(assessments|source_url|data_versions|snippets)"/);

  const replay = await page.request.fetch(greetingRequest!);
  expect(replay.status()).toBe(200);
  expect((await replay.text()).match(/^event: .+$/gm)).toEqual(['event: started', 'event: completed']);
  await page.reload();
  await expect(replies).toHaveCount(6);
  await expect(replies.first()).toHaveText(priorReplies[0]);
  await expect(selectedCards).toHaveCount(selectedIds.length);
  await expect(selectedCards.first()).toContainText(advice[selectedIds[0]]);
  await expect(page.locator('.map-picker__marker')).toHaveCount(1);

  const sowingQuestion = 'Когда сеять рекомендованный ячмень?';
  const sowing = await submitQuestion(page, sowingQuestion);
  expect((await chatStream(page, sowing.request)).match(/^event: .+$/gm)).toEqual(['event: started', 'event: completed']);
  await expect(replies).toHaveCount(7);
  await expect(replies.last()).toContainText(/се[яв]|посев|весн|почв/i);
  await expect(replies.last()).not.toContainText(/pH|кислотност|годов.{0,6} осадк/i);
  const sowingReply = await replies.last().innerText();
  await page.reload();
  await expect(replies.last()).toHaveText(sowingReply);
  await expect(page.locator('.message-assistant').last().locator('.crop-card')).toHaveCount(0);
  await expect(page.locator('.message-assistant .crop-card')).toHaveCount(selectedIds.length);
});

test('real demo API streams progress, saves the recommendation and forecast, and isolates accounts', async ({ page, browser }) => {
  test.setTimeout(180_000);
  const firstUser = requireDemoUser(1);
  const secondUser = requireDemoUser(2);
  const marker = randomUUID().slice(0, 8);
  const firstQuestion = `Что посеять на западном участке? Проверка ${marker}`;
  const followupQuestion = `Оцени пригодность рапса для этого участка. Проверка ${marker}`;
  const otherQuestion = `Что посеять на моём участке? Проверка ${marker}`;

  await assertDemoApi(page);
  await login(page, firstUser);
  const firstChatId = await createChat(page);
  const selectedPoint = await clickMapPoint(page, westField);
  const firstSubmission = await submitQuestion(page, firstQuestion);
  const sentPoint = (firstSubmission.request.postDataJSON() as { point: Point }).point;
  expect(Math.abs(sentPoint.lat - selectedPoint.lat)).toBeLessThan(0.001);
  expect(Math.abs(sentPoint.lon - selectedPoint.lon)).toBeLessThan(0.001);

  // The source status must appear while the server's SSE response is still open.
  await expect(page.locator('.live-demo')).toContainText('DEMO');
  await expect(page.locator('.live-demo')).toContainText('01.12.2026');
  await expect(page.locator('.live-accepted')).toHaveText('Сервер принял запрос');
  await expect(page.locator('.live-panel .source-steps .step-done').first()).toBeVisible();
  await expect(page.locator('.saved-runs .run-card')).toHaveCount(0);
  const firstRun = page.locator('.saved-runs .run-card').first();
  await expect(firstRun).toContainText(firstQuestion, { timeout: 90_000 });
  await expect(firstRun.locator('.run-badge')).toHaveText('Готово');
  await expect(page.locator('.live-accepted')).toHaveCount(0);
  await expect(firstRun.locator('.results-card')).toHaveCount(0);
  await expect(firstRun.locator('.results-forecast__day')).toHaveCount(3);
  await expect(firstRun.locator('.results-demo')).toContainText('Демонстрационные сохранённые данные');
  await expect(firstRun.locator('.results-demo')).toContainText('DEMO');
  await expect(firstRun.locator('.results-demo')).toContainText('01.12.2026');
  await expect(firstRun.locator('.results-demo')).toContainText('Ответ демонстрационной модели');
  await expect(page.locator('.message-assistant').last()).not.toContainText('https://');
  await expect(firstRun).toContainText('29.11.2026');

  const saved = await savedRun(page, firstChatId, firstQuestion);
  expect(saved.status).toBe('completed');
  expect(saved.result_snapshot?.result.recommendation_ids?.length).toBeGreaterThan(0);
  expect(saved.result_snapshot?.result.demo?.enabled).toBe(true);
  expect(saved.result_snapshot?.result.model?.name).toBe('demo-fixture-model');

  await page.reload();
  await expect(page.locator('.saved-runs .run-card')).toHaveCount(1);
  await expect(page.locator('.saved-runs .run-card').first()).toContainText(firstQuestion);
  await expect(page.locator('.saved-runs .run-card').first().locator('.results-demo')).toContainText('01.12.2026');
  await expect(page.locator('.map-picker__marker')).toHaveCount(1);
  const followupSubmission = await submitQuestion(page, followupQuestion);
  const followupPoint = (followupSubmission.request.postDataJSON() as { point: Point }).point;
  expect(Math.abs(followupPoint.lat - sentPoint.lat)).toBeLessThan(0.001);
  expect(Math.abs(followupPoint.lon - sentPoint.lon)).toBeLessThan(0.001);
  await expect(page.locator('.saved-runs .run-card')).toHaveCount(2, { timeout: 90_000 });
  await expect(page.locator('.saved-runs .run-card').first()).toContainText(followupQuestion);
  await expect(page.locator('.messages .message-user')).toHaveCount(2);

  const otherContext = await browser.newContext({ baseURL: new URL(page.url()).origin });
  try {
    const otherPage = await otherContext.newPage();
    await login(otherPage, secondUser);
    const otherList = await otherContext.request.get('/api/chats');
    expect(otherList.status()).toBe(200);
    expect((await otherList.json() as Array<{ id: string }>).map((chat) => chat.id)).not.toContain(firstChatId);
    expect((await otherContext.request.get(`/api/chats/${firstChatId}`)).status()).toBe(404);
    await expect(otherPage.locator('.app-shell')).not.toContainText(firstQuestion);

    const secondChatId = await createChat(otherPage);
    await clickMapPoint(otherPage, westField);
    await submitQuestion(otherPage, otherQuestion);
    await expect(otherPage.locator('.saved-runs .run-card').first()).toContainText(otherQuestion, { timeout: 90_000 });
    await expect(otherPage.locator('.saved-runs .run-card').first().locator('.results-card')).toHaveCount(0);
    expect((await page.context().request.get(`/api/chats/${secondChatId}`)).status()).toBe(404);
    const firstList = await page.context().request.get('/api/chats');
    expect((await firstList.json() as Array<{ id: string }>).map((chat) => chat.id)).not.toContain(secondChatId);
  } finally {
    await otherContext.close();
  }
});

test('real demo API explains field limitations with an unknown window or missing soil', async ({ page }) => {
  test.setTimeout(180_000);
  const user = requireDemoUser(1);
  await assertDemoApi(page);
  await login(page, user);

  const northChatId = await createChat(page);
  await clickMapPoint(page, northField);
  const northQuestion = `Подходит ли подсолнечник по температуре на северном участке? ${randomUUID().slice(0, 8)}`;
  await submitQuestion(page, northQuestion);
  const northRun = page.locator('.saved-runs .run-card').first();
  await expect(northRun).toContainText(northQuestion, { timeout: 90_000 });
  await expect(northRun.locator('.results-card')).toHaveCount(0);
  const northSaved = await savedRun(page, northChatId, northQuestion);
  expect(northSaved.result_snapshot?.result.demo?.scenario).toBe('north_field');
  expect(northSaved.result_snapshot?.result.model?.available).toBe(true);
  expect(northSaved.result_snapshot?.result.recommendation_ids).toContain('1191');
  await expect(page.locator('.message-assistant').last()).toContainText(/подсолнечник/i);
  await expect(page.locator('.message-assistant').last()).toContainText(/нет регионального окна|не задан|нельзя|недостат/i);

  const urbanChatId = await createChat(page);
  await clickMapPoint(page, rostovUrban);
  const urbanQuestion = `Что посеять возле Ростова? ${randomUUID().slice(0, 8)}`;
  await submitQuestion(page, urbanQuestion);
  const urbanRun = page.locator('.saved-runs .run-card').first();
  await expect(urbanRun).toContainText(urbanQuestion, { timeout: 90_000 });
  await expect(urbanRun.locator('.results-card')).toHaveCount(0);
  await expect(urbanRun.locator('.results-forecast__day')).toHaveCount(3);
  await expect(urbanRun).not.toContainText(/nodata/i);
  const urbanSaved = await savedRun(page, urbanChatId, urbanQuestion);
  expect(urbanSaved.result_snapshot?.result.demo?.scenario).toBe('rostov_urban');
  expect(urbanSaved.result_snapshot?.result.model?.available).toBe(true);
  expect(urbanSaved.result_snapshot?.result.sources?.soil.available).toBe(false);
  expect(urbanSaved.result_snapshot?.result.sources?.soil.reason).toBe('nodata');
  expect(urbanSaved.result_snapshot?.result.sources?.forecast.available).toBe(true);
  await expect(page.locator('.message-assistant').last()).toContainText(/почв|кислотност|pH/i);
  await expect(page.locator('.message-assistant').last()).not.toContainText(/nodata|https?:\/\//i);
});

test('a page reload interrupts live SSE, restores its saved status, and allows a retry', async ({ page }) => {
  test.setTimeout(180_000);
  const user = requireDemoUser(1);
  await assertDemoApi(page);
  await login(page, user);
  const chatId = await createChat(page);
  await clickMapPoint(page, westField);
  const question = `Что посеять на участке? Проверка обрыва потока ${randomUUID().slice(0, 8)}`;
  await submitQuestion(page, question);
  await expect(page.locator('.live-panel .source-steps .step-done').first()).toBeVisible();
  await expect(page.locator('.saved-runs .run-card')).toHaveCount(0);
  await page.reload();
  await expect.poll(async () => (await savedRun(page, chatId, question)).status, { timeout: 20_000 }).toBe('cancelled');
  await page.reload();
  const interruptedRun = page.locator('.saved-runs .run-card').first();
  await expect(interruptedRun.locator('.run-badge')).toHaveText('Прервано');
  await page.getByRole('button', { name: `Повторить: ${question}` }).click();
  await expect(page.locator('.saved-runs .run-card')).toHaveCount(2, { timeout: 90_000 });
  const retryRun = page.locator('.saved-runs .run-card').first();
  await expect(retryRun.locator('.run-badge')).toHaveText('Готово');
  await expect(retryRun.locator('.results-card')).toHaveCount(0);
});
