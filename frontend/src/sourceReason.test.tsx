import { cleanup, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import Chat, { type LiveProgress } from './Chat';
import { readableSavedText, sourceReasonText } from './sourceReason';
import type { ChatDetail } from './types';

const genericReason = 'Не удалось получить данные источника.';
const detail: ChatDetail = {
  id: 'chat-reasons', owner_id: 'owner', adk_session_id: 'chat-reasons',
  point: { lat: 47.2, lon: 39.7 },
  created_at: '2026-12-01T10:00:00Z', updated_at: '2026-12-01T10:00:00Z',
  messages: [], runs: [],
};

afterEach(cleanup);

describe('unknown source reasons', () => {
  it.each(['__proto__', 'constructor', 'toString', 'unexpected_failure'])
  ('returns a safe string for %s', (code) => {
    expect(sourceReasonText(code)).toBe(genericReason);
  });

  it.each(['__proto__', 'constructor'])
  ('renders %s safely in live progress and the forecast panel', (code) => {
    const live: LiveProgress = {
      question: 'Что посеять?', point: { lat: 47.2, lon: 39.7 },
      runId: 'run-reasons', serverAccepted: true, phase: 'running',
      statuses: [{ name: 'forecast', source: 'Open-Meteo', available: false, reason: code }],
      message: null,
    };
    render(<Chat detail={detail} live={live} onRetry={() => {}} onCheckStatus={() => {}} />);

    const progress = screen.getByText('Прогноз Open-Meteo').closest('li');
    expect(progress).not.toBeNull();
    expect(within(progress!).getByText(genericReason)).toBeTruthy();
    const forecast = screen.queryByRole('region', { name: 'Прогноз на 3 дня' });
    expect(forecast).toBeNull();
  });
});

it('summarises legacy reports in history without raw URLs, catalogues or long decimals', () => {
  const reply = readableSavedText([
    'Предварительное сравнение для точки 46,4037761666946, 41,2646484375 по модельным данным.',
    'Культуры: Соя — допустимо; Ячмень — в оптимуме.',
    'Ячмень: Все показатели в оптимальных диапазонах.',
    'Ячмень: температура периода роста — 15,5549215686274 °C; оптимум 15–20 °C; Источник наблюдения: https://power.example/raw',
  ].join('\n'));
  expect(reply).toContain('Ячмень');
  expect(reply).toContain('15,6 °C');
  expect(reply).not.toMatch(/https:|Культуры:|Источник наблюдения|554921/);
});
