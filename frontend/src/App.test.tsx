import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import App from './App';
import * as api from './api';
import type { ChatDetail, ChatRun, ChatSummary, Session, WorkflowEvent } from './types';

vi.mock('./api', () => ({
  getSession: vi.fn(), signIn: vi.fn(), signUp: vi.fn(), signOut: vi.fn(),
  listChats: vi.fn(), createChat: vi.fn(), getChat: vi.fn(),
  getRun: vi.fn(), sendMessage: vi.fn(), rollbackChat: vi.fn(), getDemo: vi.fn(), getCrops: vi.fn(),
  getEconomicsBaselines: vi.fn(), getEconomicsContext: vi.fn(),
}));
vi.mock('./MapPicker', () => ({
  default: ({ onChange, point }: { onChange: (point: { lat: number; lon: number }) => void; point: { lat: number; lon: number } | null }) => (
    <div><span>Точка на карте: {point ? `${point.lat}, ${point.lon}` : 'нет'}</span>
      <button onClick={() => onChange({ lat: 47.2, lon: 39.7 })}>Выбрать точку на карте</button>
      <button onClick={() => onChange({ lat: 48.1, lon: 41.2 })}>Выбрать другую точку</button></div>
  ),
}));
const chat: ChatSummary = {
  id: 'chat-1', owner_id: 'owner-1', adk_session_id: 'chat-1', point: null,
  created_at: '2026-12-01T10:00:00Z', updated_at: '2026-12-01T10:00:00Z',
};
const detail: ChatDetail = { ...chat, messages: [], runs: [] };
const sessionA: Session = { id: 'owner-1', username: 'farmer1', csrf_token: 'csrf-1' };
const sessionB: Session = { id: 'owner-2', username: 'farmer2', csrf_token: 'csrf-2' };

function savedCompletedRun(id: string, question: string, answer: string): ChatRun {
  const point = { lat: 47.2, lon: 39.7 };
  const timestamp = '2026-12-01T10:01:00Z';
  return {
    id, chat_id: chat.id, question, idempotency_key: 'key-1', point,
    status: 'completed', created_at: timestamp, updated_at: timestamp, finished_at: timestamp,
    result_snapshot: {
      result: {
        point, question, recommendation_ids: [], sources: {}, answer,
        forecast: {
          source: 'Open-Meteo',
          available: false, timezone: 'Europe/Moscow', retrieved_at: timestamp,
          days: [], temperature_unit: '°C', precipitation_unit: 'mm',
          reason: 'нет данных', partial: false,
        },
      },
    },
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((settle) => { resolve = settle; });
  return { promise, resolve };
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(api.getDemo).mockResolvedValue({ enabled: false });
  vi.mocked(api.getSession).mockResolvedValue(null);
  vi.mocked(api.signIn).mockResolvedValue({ id: 'owner-1', username: 'farmer1', csrf_token: 'csrf-1' });
  vi.mocked(api.signUp).mockResolvedValue({ id: 'owner-1', username: 'farmer@example.test', csrf_token: 'csrf-1' });
  vi.mocked(api.listChats).mockResolvedValue([]);
  vi.mocked(api.createChat).mockResolvedValue(chat);
  vi.mocked(api.getChat).mockResolvedValue(detail);
});
afterEach(cleanup);

describe('App', () => {
  const history: ChatDetail = {
    ...detail, history_version: 3, point: { lat: 47.2, lon: 39.7 },
    messages: [
      { id: 'm1', role: 'user', text: 'Что посеять?' },
      { id: 'm2', role: 'assistant', text: 'Старый ответ' },
      { id: 'm3', role: 'user', text: 'А когда сеять?' },
    ],
  };

  it('offers only chats and economics in the workspace navigation', async () => {
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([history]);
    vi.mocked(api.getChat).mockResolvedValue(history);
    render(<App />);

    const navigation = await screen.findByRole('navigation', { name: 'Разделы рабочего пространства' });
    const buttons = within(navigation).getAllByRole('button');
    expect(buttons.map((button) => button.textContent)).toEqual(['Диалоги', 'Экономика']);
  });

  it('keeps the selected message after rollback while an older history request is still in flight', async () => {
    const stale = deferred<ChatDetail>();
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([history]);
    vi.mocked(api.getChat).mockResolvedValueOnce(history).mockReturnValueOnce(stale.promise);
    vi.mocked(api.rollbackChat).mockResolvedValue({
      ...history, history_version: 4, point: null, messages: history.messages.slice(0, 1),
    });
    render(<App />);

    await screen.findByText('Старый ответ');
    fireEvent.click(screen.getByRole('button', { name: /Диалог 1/ }));
    fireEvent.click(screen.getAllByRole('button', { name: 'Откатиться к сообщению' })[0]);
    fireEvent.click(screen.getByRole('button', { name: 'Подтвердить откат' }));

    await waitFor(() => expect(screen.queryByText('Старый ответ')).toBeNull());
    await act(async () => stale.resolve(history));
    expect(api.rollbackChat).toHaveBeenCalledWith(chat.id, 'm1', 3, sessionA.csrf_token, history.updated_at);
    expect(screen.queryByText('А когда сеять?')).toBeNull();
    expect(screen.getByText('Что посеять?')).toBeTruthy();
    expect(screen.getByText('Точка на карте: нет')).toBeTruthy();
    expect(api.sendMessage).not.toHaveBeenCalled();
  });

  it.each([
    ['перегенерация', 'Что посеять?'],
    ['редактирование', 'Какие есть варианты для ячменя?'],
  ])('replaces a turn and its continuation on %s', async (action, text) => {
    const completed = savedCompletedRun('replacement-run', text, 'Обновлённый ответ');
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([history]);
    vi.mocked(api.getChat).mockResolvedValueOnce(history).mockResolvedValue({
      ...history, history_version: 4, runs: [completed],
      messages: [
        { id: 'm4', role: 'user', text, run_id: completed.id },
        { id: 'm5', role: 'assistant', text: 'Обновлённый ответ', run_id: completed.id },
      ],
    });
    vi.mocked(api.sendMessage).mockImplementation(async (_id, _text, _point, _csrf, _key, onEvent) => {
      onEvent({ kind: 'started', run_id: completed.id, point: completed.point, history_version: 4 });
      return { kind: 'completed', run_id: completed.id, result: completed.result_snapshot!.result };
    });
    render(<App />);

    await screen.findByText('Старый ответ');
    if (action === 'редактирование') {
      fireEvent.click(screen.getAllByRole('button', { name: 'Редактировать' })[0]);
      fireEvent.change(screen.getByRole('textbox', { name: 'Текст сообщения' }), { target: { value: text } });
      fireEvent.click(screen.getByRole('button', { name: 'Сохранить и отправить' }));
    } else {
      fireEvent.click(screen.getAllByRole('button', { name: 'Перегенерировать ответ' })[0]);
      fireEvent.click(screen.getByRole('button', { name: 'Подтвердить перегенерацию' }));
    }

    await screen.findByText('Обновлённый ответ');
    expect(api.sendMessage).toHaveBeenCalledWith(chat.id, text, null, sessionA.csrf_token,
      expect.any(String), expect.any(Function), expect.any(AbortSignal), {
        messageId: 'm1', historyVersion: 3, expectedUpdatedAt: history.updated_at,
      });
    expect(screen.getAllByText(text).filter(node => node.closest('.message-user'))).toHaveLength(1);
    expect(screen.queryByText('Старый ответ')).toBeNull();
    expect(screen.queryByText('А когда сеять?')).toBeNull();
  });

  it('unblocks the composer when a status check finds a run removed in another tab', async () => {
    const active: ChatRun = {
      ...savedCompletedRun('late-run', 'А когда сеять?', ''),
      status: 'running', result_snapshot: null, finished_at: null,
    };
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([history]);
    vi.mocked(api.getChat).mockResolvedValueOnce({ ...history, runs: [active] }).mockResolvedValue({
      ...history, history_version: 4, messages: history.messages.slice(0, 1),
    });
    vi.mocked(api.getRun).mockRejectedValue(Object.assign(new Error('Запуск больше недоступен'), { status: 404 }));
    render(<App />);

    const check = await screen.findByRole('button', { name: 'Проверить статус' });
    const composer = screen.getByRole('textbox', { name: 'Вопрос' }) as HTMLTextAreaElement;
    expect(composer.disabled).toBe(true);
    fireEvent.click(check);

    await waitFor(() => expect(composer.disabled).toBe(false));
    expect(screen.queryByRole('button', { name: 'Проверить статус' })).toBeNull();
    expect(screen.queryByText('А когда сеять?')).toBeNull();
  });

  it('opens economics on the recommended crop and keeps its inputs across views', async () => {
    const saved = savedCompletedRun('crop-run', 'Что посеять?', 'Рекомендую пшеницу.');
    saved.result_snapshot!.result.recommendation_ids = ['wheat'];
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([chat]);
    vi.mocked(api.getChat).mockResolvedValue({ ...detail, runs: [saved],
      messages: [{ role: 'user', text: saved.question }, { role: 'assistant', text: 'Рекомендую пшеницу.' }] });
    vi.mocked(api.getCrops).mockResolvedValue([{ id: 'wheat', name: 'Пшеница', form: null,
      optimal: { temperature: null, annual_precipitation: null, soil_ph: null }, care: 'Уход' }]);
    vi.mocked(api.getEconomicsBaselines).mockResolvedValue([{
      crop_id: 'wheat', yield_c_ha: 40, yield_estimated: false, price_rub_t: 15_000,
      yield_period: '2024', yield_scope: 'Ростовстат · Ростовская область, все категории хозяйств · пшеница',
      price_period: '2025', price_scope: 'Россия',
      seed_cost_rub_ha: 12_000, fertilizer_cost_rub_ha: 6_000,
    }]);
    vi.mocked(api.getEconomicsContext).mockRejectedValue(new Error('offline'));
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: 'Выбрать точку на карте' }));
    fireEvent.click(await screen.findByRole('button', { name: /Рассчитать экономику.*Пшеница/ }));
    expect((await screen.findByLabelText('Культура') as HTMLSelectElement).value).toBe('wheat');
    await waitFor(() => expect((screen.getByLabelText('Урожайность, ц/га') as HTMLInputElement).value).toBe('40'));
    expect(await screen.findByText('Данные участка недоступны. Расчёт можно продолжить.')).toBeTruthy();
    expect(api.getEconomicsContext).toHaveBeenCalledWith({ lat: 47.2, lon: 39.7 }, expect.any(AbortSignal));
    expect((screen.getByLabelText('Цена продажи, ₽/т') as HTMLInputElement).value).toBe('15000');
    expect((screen.getByLabelText('Семена, ₽/га') as HTMLInputElement).value).toBe('12000');
    expect((screen.getByLabelText('Удобрения, ₽/га') as HTMLInputElement).value).toBe('6000');
    const initialData = screen.getByRole('region', { name: 'Исходные данные' });
    expect(within(initialData).getByLabelText('Культура')).toBeTruthy();
    expect(within(initialData).getByLabelText('Площадь')).toBeTruthy();
    expect(within(initialData).getByLabelText('Единица площади')).toBeTruthy();
    for (const field of ['Урожайность, ц/га', 'Цена продажи, ₽/т', 'Семена, ₽/га', 'Удобрения, ₽/га']) {
      expect(within(initialData).queryByLabelText(field)).toBeNull();
    }
    const indicators = screen.getByRole('region', { name: 'Расчётные показатели' });
    expect(within(indicators).getByText('Ориентировочные данные за 2026 год')).toBeTruthy();
    for (const field of ['Урожайность, ц/га', 'Цена продажи, ₽/т', 'Семена, ₽/га', 'Удобрения, ₽/га']) {
      expect(within(indicators).getByLabelText(field)).toBeTruthy();
    }
    expect(within(indicators).queryByText(/^Ориентир\s/)).toBeNull();
    expect(within(indicators).queryByText('2024 · Ростовская область')).toBeNull();
    expect(within(indicators).queryByText('2025 · Россия')).toBeNull();
    expect(screen.queryByText(/Подставлены приблизительные ориентиры/)).toBeNull();
    expect(screen.queryByText('Климат и pH показаны справочно. Урожайность задаётся в расчёте.')).toBeNull();
    expect(screen.queryByText(/Оцените сбор, выручку и остаток/)).toBeNull();
    expect(screen.queryByText(/^Примерно\s/)).toBeNull();
    expect(screen.queryByText('Допущения «что, если»')).toBeNull();
    expect(screen.queryByText('Сравнение сценариев')).toBeNull();
    for (const removed of ['Защита растений, ₽/га', 'Полевые работы и топливо, ₽/га', 'Труд и аренда, ₽/га', 'Прочие затраты, ₽/га']) {
      expect(screen.queryByLabelText(removed)).toBeNull();
    }
    fireEvent.change(screen.getByLabelText('Площадь'), { target: { value: '10' } });
    expect(screen.getByText('40 т')).toBeTruthy();
    expect(screen.getByText('180 000 ₽')).toBeTruthy();
    expect(screen.getByText('Остаток после затрат на семена и удобрения')).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Семена, ₽/га'), { target: { value: '30000' } });
    expect(screen.getByText('360 000 ₽')).toBeTruthy();
    expect(within(indicators).getByRole('button', { name: 'Подставить ориентиры' })).toBeTruthy();
    expect(within(initialData).queryByRole('button', { name: 'Подставить ориентиры' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Диалоги' }));
    expect(screen.getByLabelText('Вопрос')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Экономика' }));
    expect((screen.getByLabelText('Площадь') as HTMLInputElement).value).toBe('10');
    expect((screen.getByLabelText('Семена, ₽/га') as HTMLInputElement).value).toBe('30000');
  });

  it('prefills synthesized yield and price without extra reference notes', async () => {
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.getCrops).mockResolvedValue([{
      id: '1721', name: 'Горох посевной', form: 'яровая',
      optimal: { temperature: null, annual_precipitation: null, soil_ph: null }, care: 'Уход',
    }]);
    vi.mocked(api.getEconomicsBaselines).mockResolvedValue([{
      crop_id: '1721', yield_c_ha: 12, yield_estimated: true,
      yield_period: '2025', yield_scope: 'Оценка · Ростовская область, все категории хозяйств · горох посевной (прокси: зернобобовые культуры)',
      price_rub_t: 11_979.42, price_period: '2026-08',
      price_scope: 'Росстат · Ростовская область, сельхозорганизации · горох сушёный',
      seed_cost_rub_ha: 9_000, fertilizer_cost_rub_ha: 4_000,
    }]);
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: 'Экономика' }));
    fireEvent.change(await screen.findByLabelText('Культура'), { target: { value: '1721' } });
    await waitFor(() => expect((screen.getByLabelText('Урожайность, ц/га') as HTMLInputElement).value).toBe('12'));
    expect((screen.getByLabelText('Цена продажи, ₽/т') as HTMLInputElement).value).toBe('11979.42');
    const indicators = screen.getByRole('region', { name: 'Расчётные показатели' });
    expect(within(indicators).getByText('Ориентировочные данные за 2026 год')).toBeTruthy();
    expect(within(indicators).queryByText(/^Ориентир\s/)).toBeNull();
    expect(within(indicators).queryByText(/^Оценка по группе/)).toBeNull();
    expect(within(indicators).queryByText(/^По данным:/)).toBeNull();
    expect(within(indicators).queryByText('2025 · Ростовская область')).toBeNull();
  });

  it('converts hectares to sotkas and back without changing the plot area', async () => {
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.getCrops).mockResolvedValue([]);
    vi.mocked(api.getEconomicsBaselines).mockResolvedValue([]);
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: 'Экономика' }));
    fireEvent.change(screen.getByLabelText('Площадь'), { target: { value: '1' } });
    fireEvent.change(screen.getByLabelText('Урожайность, ц/га'), { target: { value: '40' } });
    fireEvent.change(screen.getByLabelText('Цена продажи, ₽/т'), { target: { value: '15000' } });
    expect(screen.getByText('4 т')).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Единица площади'), { target: { value: 'sotka' } });
    expect((screen.getByLabelText('Площадь') as HTMLInputElement).value).toBe('100');
    expect(screen.getByText('4 т')).toBeTruthy();

    fireEvent.change(screen.getByLabelText('Площадь'), { target: { value: '50' } });
    expect(screen.getByText('2 т')).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Единица площади'), { target: { value: 'ha' } });
    expect((screen.getByLabelText('Площадь') as HTMLInputElement).value).toBe('0.5');
    expect(screen.getByText('2 т')).toBeTruthy();
  });

  it('keeps edited seed costs for each crop while changing the selected crop', async () => {
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.getCrops).mockResolvedValue([
      { id: 'wheat', name: 'Пшеница', form: null, optimal: { temperature: null, annual_precipitation: null, soil_ph: null }, care: 'Уход' },
      { id: 'sunflower', name: 'Подсолнечник', form: null, optimal: { temperature: null, annual_precipitation: null, soil_ph: null }, care: 'Уход' },
    ]);
    vi.mocked(api.getEconomicsBaselines).mockResolvedValue([
      { crop_id: 'wheat', yield_c_ha: 40, yield_estimated: false, yield_period: '2025', yield_scope: 'Ростовская область', price_rub_t: 15_000, price_period: '2025', price_scope: 'Ростовская область', seed_cost_rub_ha: 12_000, fertilizer_cost_rub_ha: 6_000 },
      { crop_id: 'sunflower', yield_c_ha: 10, yield_estimated: false, yield_period: '2025', yield_scope: 'Ростовская область', price_rub_t: 30_000, price_period: '2025', price_scope: 'Ростовская область', seed_cost_rub_ha: 9_000, fertilizer_cost_rub_ha: 4_000 },
    ]);
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: 'Экономика' }));
    fireEvent.change(await screen.findByLabelText('Культура'), { target: { value: 'wheat' } });
    await waitFor(() => expect((screen.getByLabelText('Семена, ₽/га') as HTMLInputElement).value).toBe('12000'));
    fireEvent.change(screen.getByLabelText('Семена, ₽/га'), { target: { value: '11000' } });
    fireEvent.change(screen.getByLabelText('Культура'), { target: { value: 'sunflower' } });
    expect((screen.getByLabelText('Семена, ₽/га') as HTMLInputElement).value).toBe('9000');
    fireEvent.change(screen.getByLabelText('Культура'), { target: { value: 'wheat' } });
    expect((screen.getByLabelText('Семена, ₽/га') as HTMLInputElement).value).toBe('11000');
  });

  it('compares crops for the entered plot area after it becomes valid', async () => {
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.getCrops).mockResolvedValue([
      { id: 'wheat', name: 'Пшеница', form: null,
        optimal: { temperature: null, annual_precipitation: null, soil_ph: null }, care: 'Уход' },
      { id: 'sunflower', name: 'Подсолнечник', form: null,
        optimal: { temperature: null, annual_precipitation: null, soil_ph: null }, care: 'Уход' },
    ]);
    vi.mocked(api.getEconomicsBaselines).mockResolvedValue([
      { crop_id: 'wheat', yield_c_ha: 40, yield_estimated: false, yield_period: '2025',
        yield_scope: 'Ростовская область', price_rub_t: 15_000, price_period: '2026',
        price_scope: 'Ростовская область', seed_cost_rub_ha: 12_000, fertilizer_cost_rub_ha: 6_000 },
      { crop_id: 'sunflower', yield_c_ha: 10, yield_estimated: false, yield_period: '2025',
        yield_scope: 'Ростовская область', price_rub_t: 30_000, price_period: '2026',
        price_scope: 'Ростовская область', seed_cost_rub_ha: 9_000, fertilizer_cost_rub_ha: 4_000 },
    ]);
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: 'Экономика' }));
    fireEvent.change(await screen.findByLabelText('Культура'), { target: { value: 'wheat' } });
    const area = screen.getByLabelText('Площадь');
    expect(screen.queryByRole('region', { name: 'Сравнение культур' })).toBeNull();
    fireEvent.change(area, { target: { value: '0' } });
    expect(screen.queryByRole('region', { name: 'Сравнение культур' })).toBeNull();
    fireEvent.change(area, { target: { value: '-2' } });
    expect(screen.queryByRole('region', { name: 'Сравнение культур' })).toBeNull();
    fireEvent.change(area, { target: { value: '10' } });

    const flow = await screen.findByRole('region', { name: 'Структура расчёта' });
    expect(flow.textContent?.replace(/\s/g, ' ')).toContain('420 000 ₽');
    const threshold = screen.getByRole('region', { name: 'Порог покрытия затрат' });
    expect(threshold.textContent).toContain('Урожайность');
    expect(threshold.textContent).toContain('Цена продажи');

    fireEvent.change(screen.getByLabelText('Семена, ₽/га'), { target: { value: '30000' } });
    expect(flow.textContent?.replace(/\s/g, ' ')).toContain('240 000 ₽');

    const comparison = screen.getByRole('region', { name: 'Сравнение культур' });
    expect((within(comparison).getByLabelText('Сравнить с культурой 1') as HTMLSelectElement).value).toBe('sunflower');
    expect(within(comparison).queryByLabelText('Сравнить с культурой 2')).toBeNull();
    expect(comparison.textContent).toContain('Подсолнечник');
    const revenue = within(comparison).getByRole('group', { name: 'Выручка' });
    const balance = within(comparison).getByRole('group', { name: 'Остаток после учтённых затрат' });
    expect(within(revenue).getByText('300 000 ₽')).toBeTruthy();
    expect(within(balance).getByText('170 000 ₽')).toBeTruthy();
    expect(within(balance).getByText('240 000 ₽')).toBeTruthy();

    fireEvent.change(screen.getByLabelText('Единица площади'), { target: { value: 'sotka' } });
    expect(within(balance).getByText('170 000 ₽')).toBeTruthy();
    fireEvent.change(area, { target: { value: '50' } });
    expect(within(revenue).getByText('15 000 ₽')).toBeTruthy();
    expect(within(balance).getByText('8 500 ₽')).toBeTruthy();
    fireEvent.change(area, { target: { value: '' } });
    expect(screen.queryByRole('region', { name: 'Сравнение культур' })).toBeNull();
  });

  it('keeps the unaffected comparison crop when the main crop changes', async () => {
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    const profiles = [
      { id: 'wheat', name: 'Пшеница' },
      { id: 'sunflower', name: 'Подсолнечник' },
      { id: 'barley', name: 'Ячмень' },
    ];
    vi.mocked(api.getCrops).mockResolvedValue(profiles.map(crop => ({ ...crop, form: null,
      optimal: { temperature: null, annual_precipitation: null, soil_ph: null }, care: 'Уход',
    })));
    vi.mocked(api.getEconomicsBaselines).mockResolvedValue(profiles.map(crop => ({
      crop_id: crop.id, yield_c_ha: 20, yield_estimated: false, yield_period: '2025',
      yield_scope: 'Ростовская область', price_rub_t: 15_000, price_period: '2026',
      price_scope: 'Ростовская область', seed_cost_rub_ha: 5_000, fertilizer_cost_rub_ha: 4_000,
    })));
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: 'Экономика' }));
    await screen.findByRole('option', { name: 'Ячмень' });
    fireEvent.change(screen.getByLabelText('Культура'), { target: { value: 'wheat' } });
    fireEvent.change(screen.getByLabelText('Площадь'), { target: { value: '5' } });
    const comparison = screen.getByRole('region', { name: 'Сравнение культур' });
    const first = within(comparison).getByLabelText('Сравнить с культурой 1') as HTMLSelectElement;
    expect(first.value).toBe('sunflower');
    expect(within(comparison).queryByLabelText('Сравнить с культурой 2')).toBeNull();
    fireEvent.click(within(comparison).getByRole('button', { name: 'Добавить культуру для сравнения' }));
    const second = within(comparison).getByLabelText('Сравнить с культурой 2') as HTMLSelectElement;
    fireEvent.change(second, { target: { value: 'barley' } });
    fireEvent.change(screen.getByLabelText('Культура'), { target: { value: 'sunflower' } });

    expect(screen.queryByRole('region', { name: 'Сравнение культур' })).toBeNull();
    fireEvent.change(screen.getByLabelText('Площадь'), { target: { value: '10' } });
    const updated = screen.getByRole('region', { name: 'Сравнение культур' });
    expect((within(updated).getByLabelText('Сравнить с культурой 1') as HTMLSelectElement).value).toBe('wheat');
    expect((within(updated).getByLabelText('Сравнить с культурой 2') as HTMLSelectElement).value).toBe('barley');
  });

  it('compares manually entered crop values when the baseline list is empty', async () => {
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.getCrops).mockResolvedValue([
      { id: 'wheat', name: 'Пшеница', form: null,
        optimal: { temperature: null, annual_precipitation: null, soil_ph: null }, care: 'Уход' },
      { id: 'sunflower', name: 'Подсолнечник', form: null,
        optimal: { temperature: null, annual_precipitation: null, soil_ph: null }, care: 'Уход' },
    ]);
    vi.mocked(api.getEconomicsBaselines).mockResolvedValue([]);
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: 'Экономика' }));
    await screen.findByRole('option', { name: 'Подсолнечник' });
    const selectCrop = (cropId: string) => fireEvent.change(screen.getByLabelText('Культура'), {
      target: { value: cropId },
    });
    const enter = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), {
      target: { value },
    });
    selectCrop('sunflower');
    enter('Площадь', '5');
    enter('Урожайность, ц/га', '10');
    enter('Цена продажи, ₽/т', '30000');
    enter('Семена, ₽/га', '9000');
    enter('Удобрения, ₽/га', '4000');
    selectCrop('wheat');
    enter('Площадь', '2');
    enter('Урожайность, ц/га', '40');
    enter('Цена продажи, ₽/т', '15000');
    enter('Семена, ₽/га', '12000');
    enter('Удобрения, ₽/га', '6000');

    const comparison = screen.getByRole('region', { name: 'Сравнение культур' });
    expect((within(comparison).getByLabelText('Сравнить с культурой 1') as HTMLSelectElement).value).toBe('sunflower');
    expect(comparison.textContent).toContain('Подсолнечник');
    expect(comparison.textContent?.replace(/\s/g, ' ')).toContain('34 000 ₽');
  });

  it('clears manual economics inputs on account switch', async () => {
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.getCrops).mockResolvedValue([]);
    vi.mocked(api.getEconomicsBaselines).mockResolvedValue([]);
    vi.mocked(api.signOut).mockResolvedValue();
    vi.mocked(api.signIn).mockResolvedValue(sessionB);
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: 'Экономика' }));
    fireEvent.change(screen.getByLabelText('Площадь'), { target: { value: '10' } });
    fireEvent.change(screen.getByLabelText('Урожайность, ц/га'), { target: { value: '40' } });
    fireEvent.change(screen.getByLabelText('Цена продажи, ₽/т'), { target: { value: '15000' } });
    expect(screen.getByText('40 т')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Выйти' }));
    fireEvent.change(await screen.findByLabelText('Почта'), { target: { value: 'farmer2@example.test' } });
    fireEvent.change(screen.getByLabelText('Пароль'), { target: { value: 'password' } });
    fireEvent.click(screen.getByRole('button', { name: 'Войти' }));
    expect(await screen.findByText('farmer2')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Экономика' }));
    expect((screen.getByLabelText('Площадь') as HTMLInputElement).value).toBe('');
    expect(screen.queryByText('40 т')).toBeNull();
  });

  it.each([
    ['Выйти', 'Выход недоступен', api.signOut],
    ['Новый диалог', 'Создание недоступно', api.createChat],
  ] as const)('shows failed sidebar action %s while economics stays open', async (action, message, request) => {
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.getCrops).mockResolvedValue([]);
    vi.mocked(api.getEconomicsBaselines).mockResolvedValue([]);
    vi.mocked(request).mockRejectedValue(new Error(message));
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: 'Экономика' }));
    const menuButton = screen.getByLabelText('Открыть меню');
    fireEvent.click(menuButton);
    expect(menuButton.getAttribute('aria-expanded')).toBe('true');
    fireEvent.click(screen.getByRole('button', { name: action }));
    expect((await screen.findByRole('alert')).textContent).toBe(message);
    expect(menuButton.getAttribute('aria-expanded')).toBe('false');
    expect(screen.getByRole('heading', { name: 'Экономика посевов' })).toBeTruthy();
  });

  it('loads reference data only for points opened in economics and reuses loaded data', async () => {
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([chat]);
    vi.mocked(api.getCrops).mockResolvedValue([]);
    vi.mocked(api.getEconomicsBaselines).mockResolvedValue([]);
    vi.mocked(api.getEconomicsContext).mockResolvedValue({
      soil_ph: 6.8, annual_precipitation_mm: null, mean_temperature_c: null, climate_period: null,
    });
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: 'Выбрать точку на карте' }));
    fireEvent.click(screen.getByRole('button', { name: 'Экономика' }));
    expect(await screen.findByText('6,8')).toBeTruthy();
    expect(screen.queryByText('Осадки за год')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Диалоги' }));
    fireEvent.click(screen.getByRole('button', { name: 'Выбрать другую точку' }));
    expect(api.getEconomicsContext).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: 'Экономика' }));
    await waitFor(() => expect(api.getEconomicsContext).toHaveBeenCalledTimes(2));
    fireEvent.click(screen.getByRole('button', { name: 'Диалоги' }));
    fireEvent.click(screen.getByRole('button', { name: 'Выбрать точку на карте' }));
    fireEvent.click(screen.getByRole('button', { name: 'Экономика' }));
    expect(await screen.findByText('6,8')).toBeTruthy();
    expect(api.getEconomicsContext).toHaveBeenCalledTimes(2);
  });

  it('shows historical site data without repeating years in the site block', async () => {
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([chat]);
    vi.mocked(api.getCrops).mockResolvedValue([]);
    vi.mocked(api.getEconomicsBaselines).mockResolvedValue([]);
    vi.mocked(api.getEconomicsContext).mockResolvedValue({
      soil_ph: 6.8, annual_precipitation_mm: 432, mean_temperature_c: 11.2,
      climate_period: '1991-2020', demo_as_of: '2026-11-29',
    });
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: 'Экономика' }));
    const site = screen.getByRole('region', { name: 'Условия участка' });
    expect(within(site).getByText('Исторические данные для указанной координаты')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Диалоги' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Выбрать точку на карте' }));
    fireEvent.click(screen.getByRole('button', { name: 'Экономика' }));

    expect(await within(site).findByText('432 мм')).toBeTruthy();
    expect(within(site).getByText('47.200, 39.700')).toBeTruthy();
    expect(within(site).getByText('6,8')).toBeTruthy();
    expect(within(site).getByText('11,2 °C')).toBeTruthy();
    expect(within(site).getByText('Демонстрационные данные')).toBeTruthy();
    expect(within(site).queryByText('1991-2020')).toBeNull();
    expect(within(site).queryByText(/2026-11-29/)).toBeNull();
  });

  it('registers with email and then opens the account', async () => {
    render(<App />);
    fireEvent.click(await screen.findByRole('button', { name: 'Регистрация' }));
    fireEvent.change(screen.getByLabelText('Почта'), { target: { value: 'farmer@example.test' } });
    fireEvent.change(screen.getByLabelText('Пароль'), { target: { value: 'new-password' } });
    fireEvent.change(screen.getByLabelText('Повторите пароль'), { target: { value: 'new-password' } });
    fireEvent.click(screen.getByRole('button', { name: 'Зарегистрироваться' }));
    await waitFor(() => expect(api.signUp).toHaveBeenCalledWith('farmer@example.test', 'new-password'));
    expect(await screen.findByText('farmer@example.test')).toBeTruthy();
  });

  it('shows a chat navigation list and places the composer inside the chat panel', async () => {
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([chat]);
    render(<App />);

    const navigation = await screen.findByRole('navigation', { name: 'История диалогов' });
    expect(within(navigation).getAllByRole('listitem')).toHaveLength(1);
    expect(within(navigation).getByRole('button', { name: /Диалог 1/ }).getAttribute('aria-current'))
      .toBe('page');

    const panel = screen.getByRole('region', { name: 'Чат с советником' });
    expect(panel.contains(screen.getByRole('region', { name: 'Диалог и результаты' }))).toBe(true);
    expect(panel.contains(screen.getByLabelText('Вопрос'))).toBe(true);
  });

  it('lets a chat list item select its chat and shows its point', async () => {
    const secondChat = { ...chat, id: 'chat-2', adk_session_id: 'chat-2', point: { lat: 48.1, lon: 41.2 } };
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([chat, secondChat]);
    vi.mocked(api.getChat).mockImplementation(async (id) => ({ ...detail, ...(id === secondChat.id ? secondChat : chat) }));
    render(<App />);

    const navigation = await screen.findByRole('navigation', { name: 'История диалогов' });
    const chatButton = within(navigation).getByRole('button', { name: /Диалог 1/ });
    expect(chatButton.textContent).toContain('48.100');
    fireEvent.click(chatButton);
    await waitFor(() => expect(chatButton.getAttribute('aria-current')).toBe('page'));
  });

  it('places a suggested question in the composer and focuses it', async () => {
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([chat]);
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: /Подобрать культуры/ }));
    const composer = screen.getByRole('textbox', { name: 'Вопрос' }) as HTMLTextAreaElement;
    expect(composer.value).toBe('Что лучше посеять на моём участке?');
    expect(document.activeElement).toBe(composer);
  });

  it('shows a historical demo date from its saved run after the server date changes', async () => {
    const saved = savedCompletedRun('old-demo', 'Что посеять?', 'Ответ из фикстуры');
    saved.result_snapshot!.result.demo = { enabled: true, as_of: '2026-11-29', scenario: 'west_field' };
    saved.result_snapshot!.result.model = { name: 'demo-fixture-model', available: true };
    vi.mocked(api.getDemo).mockResolvedValue({ enabled: true, as_of: '2026-12-01', scenarios: {} });
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([chat]);
    vi.mocked(api.getChat).mockResolvedValue({ ...detail, runs: [saved],
      messages: [{ role: 'user', text: saved.question }, { role: 'assistant', text: 'Ответ из фикстуры' }] });

    const mounted = render(<App />);

    const archive = await screen.findByRole('region', { name: 'Сохранённые анализы' });
    expect(screen.getByRole('region', { name: 'Диалог и результаты' }).textContent).toContain('Ответ из фикстуры');
    expect(archive.textContent).toContain('Демонстрационные сохранённые данные');
    expect(archive.textContent).toContain('29.11.2026');
    expect(archive.textContent).toContain('демонстрационной модели');
    expect(archive.textContent).not.toContain('01.12.2026');
    mounted.unmount();
    vi.mocked(api.getDemo).mockResolvedValue({ enabled: false });
    render(<App />);
    const reopened = await screen.findByRole('region', { name: 'Сохранённые анализы' });
    expect(reopened.textContent).toContain('29.11.2026');
    expect(reopened.textContent).toContain('демонстрационной модели');
  });

  it('labels live progress as DEMO before the answer is ready', async () => {
    vi.mocked(api.getDemo).mockResolvedValue({ enabled: true, as_of: '2026-12-01', scenarios: {} });
    vi.mocked(api.sendMessage).mockImplementation((_id, _text, point, _csrf, _key, onEvent) => {
      onEvent({ kind: 'started', run_id: 'live-demo', point });
      return new Promise(() => {});
    });
    render(<App />);

    fireEvent.change(await screen.findByLabelText('Почта'), { target: { value: 'farmer1@example.test' } });
    fireEvent.change(screen.getByLabelText('Пароль'), { target: { value: 'password' } });
    fireEvent.click(screen.getByRole('button', { name: 'Войти' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Новый диалог' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Выбрать точку на карте' }));
    fireEvent.change(screen.getByLabelText('Вопрос'), { target: { value: 'Что посеять?' } });
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));

    const live = await screen.findByText('Готовлю ответ…');
    expect(live.closest('.live-panel')?.textContent).toContain('DEMO');
    expect(live.closest('.live-panel')?.textContent).toContain('01.12.2026');
  });
  it('does not label live progress as DEMO when the server has DEMO_MODE=0', async () => {
    vi.mocked(api.getDemo).mockResolvedValue({ enabled: false });
    vi.mocked(api.sendMessage).mockImplementation((_id, _text, point, _csrf, _key, onEvent) => {
      onEvent({ kind: 'started', run_id: 'live-normal', point });
      return new Promise(() => {});
    });
    render(<App />);
    fireEvent.change(await screen.findByLabelText('Почта'), { target: { value: 'farmer1@example.test' } });
    fireEvent.change(screen.getByLabelText('Пароль'), { target: { value: 'password' } });
    fireEvent.click(screen.getByRole('button', { name: 'Войти' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Новый диалог' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Выбрать точку на карте' }));
    fireEvent.change(screen.getByLabelText('Вопрос'), { target: { value: 'Что посеять?' } });
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));
    const live = await screen.findByText('Готовлю ответ…');
    expect(live.closest('.live-panel')?.textContent).not.toContain('DEMO');
  });
  it('shows server acceptance only after the started SSE event, before source progress', async () => {
    const completed = savedCompletedRun('run-accepted', 'Что посеять?', 'Посейте ячмень.');
    const terminal = deferred<Extract<WorkflowEvent, { kind: 'completed' }>>();
    let deliver!: (event: WorkflowEvent) => void;
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([chat]);
    vi.mocked(api.getChat).mockResolvedValueOnce(detail).mockResolvedValueOnce({
      ...detail, point: completed.point, runs: [completed],
      messages: [{ role: 'user', text: completed.question }, { role: 'assistant', text: 'Посейте ячмень.' }],
    });
    vi.mocked(api.sendMessage).mockImplementation((_id, _text, _point, _csrf, _key, onEvent) => {
      deliver = onEvent;
      return terminal.promise;
    });

    render(<App />);
    fireEvent.click(await screen.findByRole('button', { name: 'Выбрать точку на карте' }));
    fireEvent.change(screen.getByLabelText('Вопрос'), { target: { value: completed.question } });
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));
    await waitFor(() => expect(api.sendMessage).toHaveBeenCalledTimes(1));
    expect(screen.getByText('Готовлю ответ…')).toBeTruthy();
    expect(screen.queryByText('Сервер принял запрос')).toBeNull();

    await act(async () => deliver({ kind: 'started', run_id: completed.id, point: completed.point }));
    expect(screen.getByText('Сервер принял запрос')).toBeTruthy();
    expect(document.querySelectorAll('.live-panel .source-steps .step-done')).toHaveLength(0);

    await act(async () => terminal.resolve({ kind: 'completed', run_id: completed.id,
      ...completed.result_snapshot! }));
    await waitFor(() => expect(screen.queryByText('Сервер принял запрос')).toBeNull());
  });

  it('keeps the completed SSE result and question when loading chat details fails', async () => {
    const completed = savedCompletedRun('run-from-stream', 'Что посеять?', 'Посейте ячмень.');
    const advice = 'Проверьте равномерность всходов ячменя.';
    Object.assign(completed.result_snapshot!.result, { recommendation_ids: ['barley'], care_advice: { barley: advice } });
    vi.mocked(api.getCrops).mockResolvedValue([{ id: 'barley', name: 'Ячмень', form: 'яровая',
      optimal: { temperature: [15, 20], annual_precipitation: null, soil_ph: null }, care: 'Осмотрите поле.' }]);
    const point = completed.point;
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([{ ...chat, point }]);
    vi.mocked(api.getChat)
      .mockResolvedValueOnce({ ...detail, point })
      .mockRejectedValueOnce(Object.assign(new Error('Детали временно недоступны'), { status: 503 }));
    vi.mocked(api.sendMessage).mockImplementation(async (_id, _text, _point, _csrf, _key, onEvent) => {
      const event: Extract<WorkflowEvent, { kind: 'completed' }> = {
        kind: 'completed', run_id: completed.id, ...completed.result_snapshot!,
      };
      onEvent(event);
      return event;
    });
    render(<App />);

    fireEvent.change(await screen.findByLabelText('Вопрос'), { target: { value: completed.question } });
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));

    const archive = await screen.findByRole('region', { name: 'Сохранённые анализы' });
    expect(archive.textContent).toContain(completed.question);
    expect(screen.getByRole('region', { name: 'Диалог и результаты' }).textContent).toContain(completed.result_snapshot!.result.answer);
    expect(archive.textContent).toContain('Готово');
    expect(screen.getByRole('region', { name: 'Диалог и результаты' }).querySelector('.messages')?.textContent)
      .toContain('Посейте ячмень.');
    const cards = await screen.findByRole('list', { name: 'Культуры из ответа' });
    expect(within(cards).getByText(advice)).toBeTruthy();
    expect(archive.querySelector('.crop-cards')).toBeNull();
    expect((screen.getByLabelText('Вопрос') as HTMLTextAreaElement).value).toBe('');
    expect(api.sendMessage).toHaveBeenCalledTimes(1);
  });

  it('keeps a completed SSE result after a newer running detail arrived during the stream', async () => {
    const completed = savedCompletedRun('run-racing', 'Что посеять?', 'Посейте просо.');
    const initial: ChatDetail = { ...detail, point: completed.point };
    const running: ChatDetail = { ...initial, updated_at: '2026-12-01T10:03:00Z', runs: [{
      ...completed, status: 'running', result_snapshot: null, updated_at: '2026-12-01T10:03:00Z',
      finished_at: null,
    }] };
    const terminal = deferred<Extract<WorkflowEvent, { kind: 'completed' }>>();
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([{ ...chat, point: completed.point }]);
    vi.mocked(api.getChat).mockResolvedValueOnce(initial).mockResolvedValueOnce(running)
      .mockRejectedValueOnce(Object.assign(new Error('Детали временно недоступны'), { status: 503 }));
    vi.mocked(api.sendMessage).mockReturnValue(terminal.promise);
    render(<App />);

    fireEvent.change(await screen.findByLabelText('Вопрос'), { target: { value: completed.question } });
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));
    fireEvent.click(screen.getByRole('button', { name: /Диалог 1/ }));
    await screen.findByText('Выполняется');
    await act(async () => terminal.resolve({ kind: 'completed', run_id: completed.id,
      ...completed.result_snapshot! }));

    expect(await screen.findByText('Готово')).toBeTruthy();
    expect(screen.getByRole('region', { name: 'Диалог и результаты' }).querySelector('.messages')?.textContent)
      .toContain('Посейте просо.');
  });

  it('does not duplicate a user message already loaded while the run was active', async () => {
    const completed = savedCompletedRun('run-user-visible', 'Что посеять?', 'Посейте рожь.');
    const initial: ChatDetail = { ...detail, point: completed.point };
    const running: ChatDetail = { ...initial, updated_at: '2026-12-01T10:01:00Z',
      messages: [{ role: 'user', text: completed.question }], runs: [{
        ...completed, status: 'running', result_snapshot: null, finished_at: null,
      }] };
    const finished: ChatDetail = { ...running, updated_at: '2026-12-01T10:02:00Z',
      messages: [...running.messages, { role: 'assistant', text: 'Посейте рожь.' }],
      runs: [completed] };
    const terminal = deferred<Extract<WorkflowEvent, { kind: 'completed' }>>();
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([{ ...chat, point: completed.point }]);
    vi.mocked(api.getChat).mockResolvedValueOnce(initial).mockResolvedValueOnce(running)
      .mockResolvedValueOnce(finished);
    vi.mocked(api.sendMessage).mockReturnValue(terminal.promise);
    render(<App />);

    fireEvent.change(await screen.findByLabelText('Вопрос'), { target: { value: completed.question } });
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));
    fireEvent.click(screen.getByRole('button', { name: /Диалог 1/ }));
    await screen.findByText('Выполняется');
    await act(async () => terminal.resolve({ kind: 'completed', run_id: completed.id,
      ...completed.result_snapshot! }));

    await waitFor(() => expect(screen.getByRole('region', { name: 'Диалог и результаты' })
      .querySelectorAll('.messages .message')).toHaveLength(2));
    expect(screen.getByRole('region', { name: 'Диалог и результаты' }).querySelector('.messages')?.textContent)
      .toContain('Посейте рожь.');
  });

  it('fills a missing answer when chat details show a completed run with stale messages', async () => {
    const completed = savedCompletedRun('run-stale-messages', 'Что посеять?', 'Посейте сою.');
    const initial: ChatDetail = { ...detail, point: completed.point };
    const stale: ChatDetail = { ...initial, updated_at: completed.updated_at,
      messages: [{ role: 'user', text: completed.question }], runs: [completed] };
    const terminal = deferred<Extract<WorkflowEvent, { kind: 'completed' }>>();
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([{ ...chat, point: completed.point }]);
    vi.mocked(api.getChat).mockResolvedValueOnce(initial).mockResolvedValueOnce(stale)
      .mockRejectedValueOnce(Object.assign(new Error('Детали временно недоступны'), { status: 503 }));
    vi.mocked(api.sendMessage).mockReturnValue(terminal.promise);
    render(<App />);

    fireEvent.change(await screen.findByLabelText('Вопрос'), { target: { value: completed.question } });
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));
    fireEvent.click(screen.getByRole('button', { name: /Диалог 1/ }));
    await screen.findByText('Готово');
    await act(async () => terminal.resolve({ kind: 'completed', run_id: completed.id,
      ...completed.result_snapshot! }));

    const messages = screen.getByRole('region', { name: 'Диалог и результаты' })
      .querySelectorAll('.messages .message');
    expect(messages).toHaveLength(2);
    expect(messages[1].textContent).toContain('Посейте сою.');
  });

  it('keeps a repeated question when the new run is visible before its user message', async () => {
    const completed = savedCompletedRun('run-repeat', 'Что посеять?', 'Посейте кукурузу.');
    const failed: ChatRun = { ...completed, id: 'run-previous', status: 'failed',
      result_snapshot: null, finished_at: completed.finished_at };
    const initial: ChatDetail = { ...detail, point: completed.point,
      messages: [{ role: 'user', text: completed.question }], runs: [failed] };
    const running: ChatDetail = { ...initial, runs: [
      { ...completed, status: 'running', result_snapshot: null, finished_at: null }, failed,
    ] };
    const terminal = deferred<Extract<WorkflowEvent, { kind: 'completed' }>>();
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([{ ...chat, point: completed.point }]);
    vi.mocked(api.getChat).mockResolvedValueOnce(initial).mockResolvedValueOnce(running)
      .mockRejectedValueOnce(Object.assign(new Error('Детали временно недоступны'), { status: 503 }));
    vi.mocked(api.sendMessage).mockReturnValue(terminal.promise);
    render(<App />);

    fireEvent.change(await screen.findByLabelText('Вопрос'), { target: { value: completed.question } });
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));
    fireEvent.click(screen.getByRole('button', { name: /Диалог 1/ }));
    await screen.findByText('Выполняется');
    await act(async () => terminal.resolve({ kind: 'completed', run_id: completed.id,
      ...completed.result_snapshot! }));

    const messages = screen.getByRole('region', { name: 'Диалог и результаты' })
      .querySelectorAll('.messages .message');
    expect(messages).toHaveLength(3);
    expect(messages[1].textContent).toContain(completed.question);
    expect(messages[2].textContent).toContain('Посейте кукурузу.');
  });

  it('does not mistake an older answer for the answer to the current run', async () => {
    const completed = savedCompletedRun('run-after-other-tab', 'Что посеять?', 'Новый ответ');
    const initial: ChatDetail = { ...detail, point: completed.point };
    const running: ChatDetail = { ...initial, updated_at: completed.updated_at,
      messages: [{ role: 'user', text: 'Предыдущий вопрос' },
        { role: 'assistant', text: 'Предыдущий ответ' },
        { role: 'user', text: completed.question }],
      runs: [{ ...completed, status: 'running', result_snapshot: null, finished_at: null }] };
    const terminal = deferred<Extract<WorkflowEvent, { kind: 'completed' }>>();
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([{ ...chat, point: completed.point }]);
    vi.mocked(api.getChat).mockResolvedValueOnce(initial).mockResolvedValueOnce(running)
      .mockRejectedValueOnce(Object.assign(new Error('Детали временно недоступны'), { status: 503 }));
    vi.mocked(api.sendMessage).mockReturnValue(terminal.promise);
    render(<App />);

    fireEvent.change(await screen.findByLabelText('Вопрос'), { target: { value: completed.question } });
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));
    fireEvent.click(screen.getByRole('button', { name: /Диалог 1/ }));
    await screen.findByText('Выполняется');
    await act(async () => terminal.resolve({ kind: 'completed', run_id: completed.id,
      ...completed.result_snapshot! }));

    const messages = screen.getByRole('region', { name: 'Диалог и результаты' })
      .querySelectorAll('.messages .message');
    expect(messages).toHaveLength(4);
    expect(messages[3].textContent).toContain('Новый ответ');
  });

  it.each([
    ['a different run ID', 'run-identical-old'],
    ['a null run ID', null],
  ])('distinguishes identical old and new answers with %s', async (_label, oldRunId) => {
    const completed = savedCompletedRun('run-identical-new', 'Что посеять?', 'Посейте рожь.');
    const previous = { ...completed, id: 'run-identical-old' };
    const oldMessages = [
      { role: 'user', text: completed.question, run_id: oldRunId },
      { role: 'assistant', text: completed.result_snapshot!.result.answer!, run_id: oldRunId },
    ];
    const running: ChatDetail = { ...detail, point: completed.point, messages: oldMessages,
      runs: [{ ...completed, status: 'running', result_snapshot: null, finished_at: null }, previous] };
    const initialDetail = deferred<ChatDetail>();
    const terminal = deferred<Extract<WorkflowEvent, { kind: 'completed' }>>();
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([{ ...chat, point: completed.point }]);
    vi.mocked(api.getChat).mockReturnValueOnce(initialDetail.promise).mockResolvedValueOnce(running)
      .mockRejectedValueOnce(Object.assign(new Error('Детали временно недоступны'), { status: 503 }));
    vi.mocked(api.sendMessage).mockReturnValue(terminal.promise);
    render(<App />);

    fireEvent.change(await screen.findByLabelText('Вопрос'), { target: { value: completed.question } });
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));
    fireEvent.click(screen.getByRole('button', { name: /Диалог 1/ }));
    await screen.findByText('Выполняется');
    await act(async () => terminal.resolve({ kind: 'completed', run_id: completed.id,
      ...completed.result_snapshot! }));

    const messages = screen.getByRole('region', { name: 'Диалог и результаты' })
      .querySelectorAll('.messages .message');
    expect(messages).toHaveLength(4);
    expect(messages[3].textContent).toContain('Посейте рожь.');
  });

  it('checks a persisted run after an ambiguous 503 from the POST', async () => {
    const saved = savedCompletedRun('run-after-503', 'Что посеять?', 'Посейте подсолнечник.');
    let submittedKey: string | null = null;
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([{ ...chat, point: saved.point }]);
    vi.mocked(api.getChat).mockImplementation(async () => submittedKey
      ? { ...detail, point: saved.point, runs: [{ ...saved, idempotency_key: submittedKey }] }
      : { ...detail, point: saved.point });
    vi.mocked(api.getRun).mockImplementation(async () => ({ ...saved, idempotency_key: submittedKey }));
    vi.mocked(api.sendMessage).mockImplementation(async (_id, _text, _point, _csrf, key) => {
      submittedKey = key;
      throw Object.assign(new Error('Шлюз временно недоступен'), { status: 503 });
    });
    render(<App />);

    fireEvent.change(await screen.findByLabelText('Вопрос'), { target: { value: saved.question } });
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));

    const archive = await screen.findByRole('region', { name: 'Сохранённые анализы' });
    expect(archive.textContent).toContain('Готово');
    expect(screen.getByRole('region', { name: 'Диалог и результаты' }).textContent).toContain('Посейте подсолнечник.');
    expect((screen.getByLabelText('Вопрос') as HTMLTextAreaElement).value).toBe('');
    expect(api.getRun).toHaveBeenCalledWith(chat.id, saved.id);
    expect(api.sendMessage).toHaveBeenCalledTimes(1);
  });

  it('shows live progress while the newly selected chat detail is still loading', async () => {
    const loading = deferred<ChatDetail>();
    vi.mocked(api.getChat).mockReturnValue(loading.promise);
    vi.mocked(api.sendMessage).mockImplementation((_id, _text, point, _csrf, _key, onEvent) => {
      onEvent({ kind: 'started', run_id: 'run-loading-detail', point });
      return new Promise(() => {});
    });
    render(<App />);

    fireEvent.change(await screen.findByLabelText('Почта'), { target: { value: 'farmer1@example.test' } });
    fireEvent.change(screen.getByLabelText('Пароль'), { target: { value: 'password' } });
    fireEvent.click(screen.getByRole('button', { name: 'Войти' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Новый диалог' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Выбрать точку на карте' }));
    fireEvent.change(screen.getByLabelText('Вопрос'), { target: { value: 'Что посеять?' } });
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));

    expect(await screen.findByText('Готовлю ответ…')).toBeTruthy();
  });

  it('refreshes history after a recovered run becomes completed', async () => {
    const completed = savedCompletedRun('run-recovered', 'Что посеять?', 'Ответ из снимка');
    const running: ChatRun = { ...completed, status: 'running', result_snapshot: null, finished_at: null };
    const before: ChatDetail = { ...detail, point: completed.point, runs: [running] };
    const after: ChatDetail = { ...before, updated_at: '2026-12-01T10:02:00Z',
      runs: [completed], messages: [
        { role: 'user', text: completed.question },
        { role: 'assistant', text: 'Ответ из истории' },
      ] };
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([{ ...chat, point: completed.point }]);
    vi.mocked(api.getChat).mockResolvedValueOnce({ ...before, runs: [] })
      .mockResolvedValueOnce(before).mockResolvedValueOnce(after);
    vi.mocked(api.getRun).mockResolvedValue(completed);
    vi.mocked(api.sendMessage).mockRejectedValue(Object.assign(new Error('Поток оборвался'), { runId: completed.id }));
    render(<App />);

    fireEvent.change(await screen.findByLabelText('Вопрос'), { target: { value: completed.question } });
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));

    expect(await screen.findByText('Ответ из истории')).toBeTruthy();
    expect(api.getChat).toHaveBeenCalledTimes(3);
    expect(screen.getByText('Готово')).toBeTruthy();
  });

  it('keeps a created chat selected when an older chat list arrives later', async () => {
    const old = { ...chat, id: 'old-chat' };
    const created = { ...chat, id: 'new-chat', created_at: '2026-12-01T10:02:00Z' };
    const delayedList = deferred<ChatSummary[]>();
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockReturnValueOnce(delayedList.promise);
    vi.mocked(api.createChat).mockResolvedValue(created);
    vi.mocked(api.getChat).mockImplementation(async (id) => ({ ...(id === created.id ? created : old), messages: [], runs: [] }));
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: 'Новый диалог' }));
    await waitFor(() => expect(screen.getByRole('button', { name: /Диалог 1/ }).getAttribute('aria-current')).toBe('page'));
    await act(async () => delayedList.resolve([old]));

    expect(screen.getAllByRole('button', { name: /Диалог \d/ })).toHaveLength(2);
    expect(screen.getAllByRole('button', { name: /Диалог \d/ })
      .find((button) => button.getAttribute('aria-current') === 'page')?.textContent).toContain('Диалог 2');
    expect(api.getChat).toHaveBeenCalledWith(created.id);
  });

  it('keeps a rejected question in the draft so it can be sent from a corrected point', async () => {
    const rejection = Object.assign(new Error('Точка вне Ростовской области'), { status: 422 });
    vi.mocked(api.sendMessage).mockRejectedValue(rejection);
    render(<App />);

    fireEvent.change(await screen.findByLabelText('Почта'), { target: { value: 'farmer1@example.test' } });
    fireEvent.change(screen.getByLabelText('Пароль'), { target: { value: 'password' } });
    fireEvent.click(screen.getByRole('button', { name: 'Войти' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Новый диалог' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Выбрать точку на карте' }));
    const question = screen.getByLabelText('Вопрос') as HTMLTextAreaElement;
    fireEvent.change(question, { target: { value: 'Что посеять на участке?' } });
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));

    await screen.findByText('Точка вне Ростовской области');
    expect(question.value).toBe('Что посеять на участке?');
    fireEvent.click(screen.getByRole('button', { name: 'Выбрать другую точку' }));
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));
    await waitFor(() => expect(api.sendMessage).toHaveBeenCalledTimes(2));
    expect(vi.mocked(api.sendMessage).mock.calls[1][1]).toBe('Что посеять на участке?');
    expect(vi.mocked(api.sendMessage).mock.calls[1][2]).toEqual({ lat: 48.1, lon: 41.2 });
  });

  it('keeps a completed analysis when an older chat detail request finishes later', async () => {
    const point = { lat: 47.2, lon: 39.7 };
    const chatWithPoint: ChatSummary = { ...chat, point };
    const savedRun = (id: string, question: string, minute: string): ChatRun => {
      const timestamp = `2026-12-01T10:${minute}:00Z`;
      return {
        id, chat_id: chat.id, question, idempotency_key: `key-${id}`, point,
        status: 'completed', created_at: timestamp, updated_at: timestamp, finished_at: timestamp,
        result_snapshot: {
          result: {
            point, question, recommendation_ids: [], sources: {}, answer: `Ответ: ${question}`,
            forecast: {
              source: 'Open-Meteo',
              available: false, timezone: 'Europe/Moscow', retrieved_at: timestamp,
              days: [], temperature_unit: '°C', precipitation_unit: 'mm',
              reason: 'нет данных', partial: false,
            },
          },
        },
      };
    };
    const oldRuns = [savedRun('run-2', 'Второй анализ', '01'), savedRun('run-1', 'Первый анализ', '00')];
    const latestRun = savedRun('run-3', 'Новый анализ', '02');
    const oldDetail: ChatDetail = {
      ...chatWithPoint, updated_at: '2026-12-01T10:01:00Z',
      messages: [{ role: 'user', text: 'Первый анализ' }, { role: 'assistant', text: 'Ответ 1' },
        { role: 'user', text: 'Второй анализ' }, { role: 'assistant', text: 'Ответ 2' }],
      runs: oldRuns,
    };
    const newDetail: ChatDetail = {
      ...oldDetail, updated_at: '2026-12-01T10:02:00Z',
      messages: [...oldDetail.messages, { role: 'user', text: 'Новый анализ' },
        { role: 'assistant', text: 'Ответ: Новый анализ' }],
      runs: [latestRun, ...oldRuns],
    };
    const stale = deferred<ChatDetail>();
    const terminal = deferred<Extract<WorkflowEvent, { kind: 'completed' }>>();
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([chatWithPoint]);
    vi.mocked(api.getChat).mockResolvedValueOnce(oldDetail)
      .mockReturnValueOnce(stale.promise).mockResolvedValueOnce(newDetail);
    vi.mocked(api.sendMessage).mockReturnValue(terminal.promise);
    render(<App />);

    await waitFor(() => expect(screen.getByRole('region', { name: 'Сохранённые анализы' }).querySelectorAll('.run-card')).toHaveLength(2));
    fireEvent.change(screen.getByLabelText('Вопрос'), { target: { value: 'Новый анализ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));
    await waitFor(() => expect(api.sendMessage).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole('button', { name: /Диалог 1/ }));
    await waitFor(() => expect(api.getChat).toHaveBeenCalledTimes(2));
    await act(async () => terminal.resolve({ kind: 'completed', run_id: latestRun.id,
      ...latestRun.result_snapshot! }));
    await waitFor(() => expect(screen.getByRole('region', { name: 'Сохранённые анализы' }).querySelectorAll('.run-card')).toHaveLength(3));

    await act(async () => stale.resolve(oldDetail));
    const archive = screen.getByRole('region', { name: 'Сохранённые анализы' });
    expect(archive.querySelectorAll('.run-card')).toHaveLength(3);
    expect(archive.textContent).toContain('Новый анализ');
  });

  it('keeps a terminal run when an older status request finishes later', async () => {
    const point = { lat: 47.2, lon: 39.7 };
    const running: ChatRun = {
      id: 'run-late-status', chat_id: chat.id, question: 'Проверить урожай',
      idempotency_key: 'key-late-status', point, status: 'running', result_snapshot: null,
      created_at: '2026-12-01T10:00:00Z', updated_at: '2026-12-01T10:00:00Z', finished_at: null,
    };
    const completed: ChatRun = {
      ...running, status: 'completed', updated_at: '2026-12-01T10:01:00Z',
      finished_at: '2026-12-01T10:01:00Z',
      result_snapshot: {
        result: {
          point, question: running.question, recommendation_ids: [], sources: {}, answer: 'Анализ завершён',
          forecast: {
            source: 'Open-Meteo',
            available: false, timezone: 'Europe/Moscow', retrieved_at: '2026-12-01T10:01:00Z',
            days: [], temperature_unit: '°C', precipitation_unit: 'mm',
            reason: 'нет данных', partial: false,
          },
        },
      },
    };
    const staleStatus = deferred<ChatRun>();
    const initial: ChatDetail = { ...chat, point, messages: [], runs: [running] };
    const updated: ChatDetail = { ...initial, updated_at: '2026-12-01T10:01:00Z',
      messages: [{ role: 'user', text: running.question }, { role: 'assistant', text: 'Анализ завершён' }],
      runs: [completed] };
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([{ ...chat, point }]);
    vi.mocked(api.getChat).mockResolvedValueOnce(initial).mockResolvedValueOnce(updated);
    vi.mocked(api.getRun).mockReturnValue(staleStatus.promise);
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: 'Проверить статус' }));
    await waitFor(() => expect(api.getRun).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole('button', { name: /Диалог 1/ }));
    await screen.findByText('Готово');

    await act(async () => staleStatus.resolve(running));
    expect(screen.getByText('Готово')).toBeTruthy();
    expect(screen.queryByText('Выполняется')).toBeNull();
  });

  it('sends a greeting without a point and displays only a chat reply', async () => {
    const reply = 'Здравствуйте! Я помогаю с выбором культур.';
    const event: Extract<WorkflowEvent, { kind: 'completed' }> = {
      kind: 'completed', run_id: 'greeting',
      result: { kind: 'conversation', point: null, question: 'Привет', answer: reply },
    };
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([chat]);
    vi.mocked(api.sendMessage).mockResolvedValue(event);
    vi.mocked(api.getChat).mockResolvedValueOnce(detail).mockResolvedValue({
      ...detail, messages: [{ role: 'user', text: 'Привет' }, { role: 'assistant', text: reply }],
      runs: [{ ...savedCompletedRun('greeting', 'Привет', reply), point: null, result_snapshot: event }],
    });
    render(<App />);
    fireEvent.change(await screen.findByLabelText('Вопрос'), { target: { value: 'Привет' } });
    fireEvent.keyDown(screen.getByLabelText('Вопрос'), { key: 'Enter', shiftKey: true });
    expect(api.sendMessage).not.toHaveBeenCalled();
    fireEvent.keyDown(screen.getByLabelText('Вопрос'), { key: 'Enter' });
    expect(await screen.findByText(reply)).toBeTruthy();
    expect(api.sendMessage).toHaveBeenCalledWith(chat.id, 'Привет', null, sessionA.csrf_token,
      expect.any(String), expect.any(Function), expect.anything());
    expect(screen.queryByRole('region', { name: 'Сохранённые анализы' })).toBeNull();
    expect(screen.queryByText('Климат NASA POWER')).toBeNull();
  });

  it('lets a signed-in farmer select a point and send it with a new request key', async () => {
    vi.mocked(api.sendMessage).mockImplementation(async (_chatId, _question, _point, _csrf, _key, onEvent) => {
      const event: WorkflowEvent = { kind: 'run_error', run_id: 'run-1', reason: 'scripted_failure' };
      onEvent(event);
      return event;
    });
    render(<App />);

    fireEvent.change(await screen.findByLabelText('Почта'), { target: { value: 'farmer1@example.test' } });
    fireEvent.change(screen.getByLabelText('Пароль'), { target: { value: 'password' } });
    fireEvent.click(screen.getByRole('button', { name: 'Войти' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Новый диалог' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Выбрать точку на карте' }));
    fireEvent.change(screen.getByLabelText('Вопрос'), { target: { value: 'Что посеять?' } });
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));

    await waitFor(() => expect(api.sendMessage).toHaveBeenCalledWith(
      'chat-1', 'Что посеять?', { lat: 47.2, lon: 39.7 }, 'csrf-1',
      expect.any(String), expect.any(Function), expect.anything(),
    ));
    expect(screen.getByText('Точка на карте: 47.2, 39.7')).toBeTruthy();
  });

  it('recovers a failed request by key and retries it with a fresh key', async () => {
    const savedRun: ChatRun = {
      id: 'run-2', chat_id: 'chat-1', question: 'Подойдёт ли горох?',
      idempotency_key: null, point: { lat: 47.2, lon: 39.7 },
      status: 'failed', result_snapshot: null,
      created_at: '2026-12-01T10:00:00Z', updated_at: '2026-12-01T10:00:00Z',
      finished_at: '2026-12-01T10:00:00Z',
    };
    vi.mocked(api.getSession).mockResolvedValue({ id: 'owner-1', username: 'farmer1', csrf_token: 'csrf-1' });
    vi.mocked(api.listChats).mockResolvedValue([chat]);
    vi.mocked(api.sendMessage).mockImplementationOnce(async (_id, _question, _point, _csrf, key) => {
      savedRun.idempotency_key = key;
      throw new Error('network interrupted');
    }).mockImplementationOnce(async (_id, _question, _point, _csrf, _key, onEvent) => {
      const event: WorkflowEvent = { kind: 'run_error', run_id: 'run-3', reason: 'scripted_failure' };
      onEvent(event);
      return event;
    });
    vi.mocked(api.getChat).mockImplementation(async () =>
      savedRun.idempotency_key ? { ...detail, runs: [savedRun] } : detail);
    vi.mocked(api.getRun).mockResolvedValue(savedRun);
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: 'Выбрать точку на карте' }));
    fireEvent.change(screen.getByLabelText('Вопрос'), { target: { value: 'Подойдёт ли горох?' } });
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));
    fireEvent.click(await screen.findByRole('button', { name: /Повторить.*горох/ }));

    await waitFor(() => expect(api.sendMessage).toHaveBeenCalledTimes(2));
    const first = vi.mocked(api.sendMessage).mock.calls[0];
    const second = vi.mocked(api.sendMessage).mock.calls[1];
    expect(second[1]).toBe(first[1]);
    expect(second[2]).toEqual(first[2]);
    expect(second[4]).not.toBe(first[4]);
  });

  it('reattaches with the same key when an interrupted POST is not yet visible in chat history', async () => {
    vi.mocked(api.getSession).mockResolvedValue({ id: 'owner-1', username: 'farmer1', csrf_token: 'csrf-1' });
    vi.mocked(api.listChats).mockResolvedValue([chat]);
    vi.mocked(api.sendMessage)
      .mockRejectedValueOnce(new Error('network interrupted'))
      .mockImplementationOnce(async (_id, _question, _point, _csrf, _key, onEvent) => {
        const event: WorkflowEvent = { kind: 'run_error', run_id: 'run-3', reason: 'scripted_failure' };
        onEvent(event);
        return event;
      });
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: 'Выбрать точку на карте' }));
    fireEvent.change(screen.getByLabelText('Вопрос'), { target: { value: 'Что посеять?' } });
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Повторить' }));

    await waitFor(() => expect(api.sendMessage).toHaveBeenCalledTimes(2));
    const first = vi.mocked(api.sendMessage).mock.calls[0];
    const second = vi.mocked(api.sendMessage).mock.calls[1];
    expect(second[1]).toBe(first[1]);
    expect(second[2]).toEqual(first[2]);
    expect(second[4]).toBe(first[4]);
  });

  it('does not start two sends in one chat when the composer and archived retry are pressed together', async () => {
    const failedRun: ChatRun = {
      id: 'old-run', chat_id: 'chat-1', question: 'Подойдёт ли горох?',
      idempotency_key: 'old-key', point: { lat: 46.5, lon: 40.1 },
      status: 'failed', result_snapshot: null,
      created_at: '2026-12-01T10:00:00Z', updated_at: '2026-12-01T10:00:00Z',
      finished_at: '2026-12-01T10:00:00Z',
    };
    vi.mocked(api.getSession).mockResolvedValue({ id: 'owner-1', username: 'farmer1', csrf_token: 'csrf-1' });
    vi.mocked(api.listChats).mockResolvedValue([chat]);
    vi.mocked(api.getChat).mockResolvedValue({ ...detail, runs: [failedRun] });
    let finish!: () => void;
    vi.mocked(api.sendMessage).mockImplementation(() => new Promise((resolve) => {
      finish = () => resolve({ kind: 'run_error', run_id: 'new-run', reason: 'scripted_failure' });
    }));
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: 'Выбрать точку на карте' }));
    fireEvent.change(screen.getByLabelText('Вопрос'), { target: { value: 'Что посеять?' } });
    const send = screen.getByRole('button', { name: 'Отправить' });
    const retry = screen.getByRole('button', { name: /Повторить.*горох/ });
    act(() => {
      fireEvent.click(send);
      fireEvent.click(retry);
    });

    expect(api.sendMessage).toHaveBeenCalledTimes(1);
    await act(async () => finish());
  });

  it('keeps the composer disabled while a recovered run is still active', async () => {
    const pendingRun: ChatRun = {
      id: 'run-active', chat_id: 'chat-1', question: 'Что посеять?',
      idempotency_key: 'original-key', point: { lat: 47.2, lon: 39.7 },
      status: 'running', result_snapshot: null,
      created_at: '2026-12-01T10:00:00Z', updated_at: '2026-12-01T10:00:00Z',
      finished_at: null,
    };
    vi.mocked(api.getSession).mockResolvedValue({ id: 'owner-1', username: 'farmer1', csrf_token: 'csrf-1' });
    vi.mocked(api.listChats).mockResolvedValue([chat]);
    vi.mocked(api.sendMessage).mockRejectedValueOnce(Object.assign(new Error('stream interrupted'), { runId: 'run-active' }));
    vi.mocked(api.getRun)
      .mockResolvedValueOnce(pendingRun)
      .mockResolvedValueOnce({ ...pendingRun, status: 'completed', finished_at: '2026-12-01T10:01:00Z' });
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: 'Выбрать точку на карте' }));
    fireEvent.change(screen.getByLabelText('Вопрос'), { target: { value: 'Что посеять?' } });
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));

    await screen.findByText(/Запрос ещё выполняется/);
    expect((screen.getByRole('button', { name: 'Отправить' }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getAllByRole('button', { name: 'Проверить статус' })[0]);
    await waitFor(() => expect((screen.getByRole('button', { name: 'Отправить' }) as HTMLButtonElement).disabled).toBe(false));
  });

  it('uses the run ID to confirm a terminal failure omitted from the chat history list', async () => {
    const failedRun: ChatRun = {
      id: 'run-terminal', chat_id: 'chat-1', question: 'Подойдёт ли горох?',
      idempotency_key: 'original-key', point: { lat: 47.2, lon: 39.7 },
      status: 'failed', result_snapshot: null,
      created_at: '2026-12-01T10:00:00Z', updated_at: '2026-12-01T10:00:00Z',
      finished_at: '2026-12-01T10:01:00Z',
    };
    vi.mocked(api.getSession).mockResolvedValue({ id: 'owner-1', username: 'farmer1', csrf_token: 'csrf-1' });
    vi.mocked(api.listChats).mockResolvedValue([chat]);
    vi.mocked(api.getRun).mockResolvedValue(failedRun);
    vi.mocked(api.sendMessage)
      .mockImplementationOnce(async (_id, _question, _point, _csrf, _key, onEvent) => {
        const event: WorkflowEvent = { kind: 'run_error', run_id: 'run-terminal', reason: 'scripted_failure' };
        onEvent(event);
        return event;
      })
      .mockImplementationOnce(async (_id, _question, _point, _csrf, _key, onEvent) => {
        const event: WorkflowEvent = { kind: 'run_error', run_id: 'retry-run', reason: 'scripted_failure' };
        onEvent(event);
        return event;
      });
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: 'Выбрать точку на карте' }));
    fireEvent.change(screen.getByLabelText('Вопрос'), { target: { value: 'Подойдёт ли горох?' } });
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));
    fireEvent.click(await screen.findByRole('button', { name: /Повторить.*горох/ }));

    await waitFor(() => expect(api.sendMessage).toHaveBeenCalledTimes(2));
    const first = vi.mocked(api.sendMessage).mock.calls[0];
    const second = vi.mocked(api.sendMessage).mock.calls[1];
    expect(api.getRun).toHaveBeenCalledWith('chat-1', 'run-terminal');
    expect(second[4]).not.toBe(first[4]);
  });

  it('clears an interrupted send on logout so the same chat is usable after signing in again', async () => {
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.signIn).mockResolvedValue(sessionB);
    vi.mocked(api.listChats).mockResolvedValue([chat]);
    vi.mocked(api.sendMessage).mockImplementation(() => new Promise(() => {}));
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: 'Выбрать точку на карте' }));
    fireEvent.change(screen.getByLabelText('Вопрос'), { target: { value: 'Что посеять?' } });
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));
    await waitFor(() => expect(api.sendMessage).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole('button', { name: 'Выйти' }));
    fireEvent.change(await screen.findByLabelText('Почта'), { target: { value: 'farmer2@example.test' } });
    fireEvent.change(screen.getByLabelText('Пароль'), { target: { value: 'password' } });
    fireEvent.click(screen.getByRole('button', { name: 'Войти' }));

    const send = await screen.findByRole('button', { name: 'Отправить' });
    await waitFor(() => expect((send as HTMLButtonElement).disabled).toBe(false));
    expect(screen.getByText('farmer2')).toBeTruthy();
  });

  it('ignores a chat detail from the previous account after logout and login', async () => {
    const oldDetail = deferred<ChatDetail>();
    const newDetail: ChatDetail = { ...detail, point: { lat: 48.5, lon: 41.3 } };
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.signIn).mockResolvedValue(sessionB);
    vi.mocked(api.listChats).mockResolvedValue([chat]);
    vi.mocked(api.getChat).mockReturnValueOnce(oldDetail.promise).mockResolvedValueOnce(newDetail);
    render(<App />);

    await waitFor(() => expect(api.getChat).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole('button', { name: 'Выйти' }));
    fireEvent.change(await screen.findByLabelText('Почта'), { target: { value: 'farmer2@example.test' } });
    fireEvent.change(screen.getByLabelText('Пароль'), { target: { value: 'password' } });
    fireEvent.click(screen.getByRole('button', { name: 'Войти' }));
    expect(await screen.findByText('Точка на карте: 48.5, 41.3')).toBeTruthy();

    await act(async () => oldDetail.resolve({ ...detail, point: { lat: 47.1, lon: 39.1 } }));
    expect(screen.getByText('Точка на карте: 48.5, 41.3')).toBeTruthy();
    expect(screen.queryByText('Точка на карте: 47.1, 39.1')).toBeNull();
  });

  it('ignores a refreshed chat list from the previous account after logout and login', async () => {
    const oldList = deferred<ChatSummary[]>();
    const otherChat: ChatSummary = { ...chat, id: 'chat-b', owner_id: 'owner-2', point: { lat: 50.1, lon: 42.2 } };
    const savedRun: ChatRun = {
      id: 'run-complete', chat_id: 'chat-1', question: 'Что посеять?',
      idempotency_key: 'old-key', point: { lat: 47.2, lon: 39.7 },
      status: 'completed', result_snapshot: null,
      created_at: '2026-12-01T10:00:00Z', updated_at: '2026-12-01T10:00:00Z',
      finished_at: '2026-12-01T10:01:00Z',
    };
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.signIn).mockResolvedValue(sessionB);
    vi.mocked(api.listChats)
      .mockResolvedValueOnce([chat]).mockReturnValueOnce(oldList.promise).mockResolvedValueOnce([otherChat]);
    vi.mocked(api.getChat).mockImplementation(async (id) => id === 'chat-b'
      ? { ...otherChat, messages: [], runs: [] }
      : { ...detail, runs: [savedRun] });
    vi.mocked(api.sendMessage).mockResolvedValue({ kind: 'completed', run_id: 'run-complete' } as Extract<WorkflowEvent, { kind: 'completed' }>);
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: 'Выбрать точку на карте' }));
    fireEvent.change(screen.getByLabelText('Вопрос'), { target: { value: 'Что посеять?' } });
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));
    await waitFor(() => expect(api.listChats).toHaveBeenCalledTimes(2));
    fireEvent.click(screen.getByRole('button', { name: 'Выйти' }));
    fireEvent.change(await screen.findByLabelText('Почта'), { target: { value: 'farmer2@example.test' } });
    fireEvent.change(screen.getByLabelText('Пароль'), { target: { value: 'password' } });
    fireEvent.click(screen.getByRole('button', { name: 'Войти' }));
    await waitFor(() => expect(api.listChats).toHaveBeenCalledTimes(3));
    await screen.findByRole('button', { name: 'Отправить' });

    await act(async () => oldList.resolve([chat]));
    expect(screen.getByText('farmer2')).toBeTruthy();
    expect(within(screen.getByRole('navigation', { name: 'История диалогов' }))
      .getByText('50.100, 42.200')).toBeTruthy();
    expect(api.getChat).toHaveBeenCalledWith('chat-b');
  });

  it('returns to login after the send API reports an expired session', async () => {
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([chat]);
    vi.mocked(api.sendMessage).mockRejectedValue(Object.assign(new Error('Сессия истекла'), { status: 401 }));
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: 'Выбрать точку на карте' }));
    fireEvent.change(screen.getByLabelText('Вопрос'), { target: { value: 'Что посеять?' } });
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));

    expect(await screen.findByRole('button', { name: 'Войти' })).toBeTruthy();
    expect(screen.getByText(/Сессия истекла/)).toBeTruthy();
  });

  it('returns to login when logout reports an already expired session', async () => {
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.signOut).mockRejectedValue(Object.assign(new Error('Сессия истекла'), { status: 401 }));
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: 'Выйти' }));

    expect(await screen.findByRole('button', { name: 'Войти' })).toBeTruthy();
  });

  it('keeps the active account and permits another logout attempt after a network failure', async () => {
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.signOut)
      .mockRejectedValueOnce(new Error('Сеть недоступна'))
      .mockResolvedValueOnce(undefined);
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: 'Выйти' }));

    expect(await screen.findByText('Сеть недоступна')).toBeTruthy();
    expect(screen.getByText('farmer1')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Выйти' }));
    expect(await screen.findByRole('button', { name: 'Войти' })).toBeTruthy();
    expect(api.signOut).toHaveBeenCalledTimes(2);
  });

  it('unblocks the composer when an archived recovered run becomes terminal', async () => {
    const running: ChatRun = {
      id: 'run-active', chat_id: 'chat-1', question: 'Что посеять?',
      idempotency_key: 'original-key', point: { lat: 47.2, lon: 39.7 },
      status: 'running', result_snapshot: null,
      created_at: '2026-12-01T10:00:00Z', updated_at: '2026-12-01T10:00:00Z',
      finished_at: null,
    };
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([chat]);
    vi.mocked(api.sendMessage).mockRejectedValueOnce(Object.assign(new Error('stream interrupted'), { runId: 'run-active' }));
    vi.mocked(api.getRun)
      .mockResolvedValueOnce(running)
      .mockResolvedValueOnce({ ...running, status: 'completed', finished_at: '2026-12-01T10:01:00Z' });
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: 'Выбрать точку на карте' }));
    fireEvent.change(screen.getByLabelText('Вопрос'), { target: { value: 'Что посеять?' } });
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));
    await screen.findByText(/Запрос ещё выполняется/);
    expect((screen.getByRole('button', { name: 'Отправить' }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getAllByRole('button', { name: 'Проверить статус' })[1]);

    await waitFor(() => expect((screen.getByRole('button', { name: 'Отправить' }) as HTMLButtonElement).disabled).toBe(false));
    expect(screen.queryByText(/Связь прервалась/)).toBeNull();
  });

  it('matches an archived terminal run by request key after a disconnect before the first event', async () => {
    let visible = false;
    let requestKey: string | null = null;
    const archived: ChatRun = {
      id: 'run-late', chat_id: 'chat-1', question: 'Что посеять?',
      idempotency_key: null, point: { lat: 47.2, lon: 39.7 },
      status: 'running', result_snapshot: null,
      created_at: '2026-12-01T10:00:00Z', updated_at: '2026-12-01T10:00:00Z',
      finished_at: null,
    };
    vi.mocked(api.getSession).mockResolvedValue(sessionA);
    vi.mocked(api.listChats).mockResolvedValue([chat]);
    vi.mocked(api.getChat).mockImplementation(async () => ({ ...detail, runs: visible ? [archived] : [] }));
    vi.mocked(api.sendMessage).mockImplementation(async (_id, _text, _point, _csrf, key) => {
      requestKey = key;
      throw new Error('stream interrupted');
    });
    vi.mocked(api.getRun).mockImplementation(async () => ({
      ...archived, status: 'completed', finished_at: '2026-12-01T10:01:00Z',
    }));
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: 'Выбрать точку на карте' }));
    fireEvent.change(screen.getByLabelText('Вопрос'), { target: { value: 'Что посеять?' } });
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));
    await screen.findByText(/Запуск ещё не виден в истории/);
    expect(requestKey).toBeTruthy();
    archived.idempotency_key = requestKey;
    visible = true;
    fireEvent.click(screen.getByRole('button', { name: /Диалог 1/ }));
    await screen.findByRole('region', { name: 'Сохранённые анализы' });
    fireEvent.click(screen.getAllByRole('button', { name: 'Проверить статус' })[1]);

    await waitFor(() => expect((screen.getByRole('button', { name: 'Отправить' }) as HTMLButtonElement).disabled).toBe(false));
    expect(screen.queryByText(/Связь прервалась/)).toBeNull();
  });
});
