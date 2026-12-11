import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import Chat, { type LiveProgress } from './Chat';
import { getCrops } from './api';
import type { ChatDetail, ChatRun, CropProfile } from './types';

vi.mock('./api', () => ({ getCrops: vi.fn() }));

const failedRun: ChatRun = {
  id: 'run-1', chat_id: 'chat-1', question: 'Подойдёт ли горох?',
  idempotency_key: 'old-key', point: { lat: 46.5, lon: 40.1 },
  status: 'failed', result_snapshot: null,
  created_at: '2026-12-01T10:00:00Z', updated_at: '2026-12-01T10:00:00Z',
  finished_at: '2026-12-01T10:00:00Z',
};

const detail: ChatDetail = {
  id: 'chat-1', owner_id: 'owner-1', adk_session_id: 'chat-1',
  point: { lat: 47.2, lon: 39.7 },
  created_at: '2026-12-01T09:00:00Z', updated_at: '2026-12-01T10:00:00Z',
  messages: [
    { role: 'user', text: 'Что посеять на поле?' },
    { role: 'assistant', text: 'Сравнение готово.' },
  ],
  runs: [failedRun],
};

afterEach(cleanup);

const profiles: CropProfile[] = [
  { id: 'sun', name: 'Подсолнечник', form: 'яровая',
    optimal: { temperature: [20, 25], annual_precipitation: [600, 900], soil_ph: [6, 7.5] },
    care: 'Проверяйте влажность почвы в период цветения.' },
  { id: 'barley', name: 'Ячмень', form: null,
    optimal: { temperature: [15, 20], annual_precipitation: null, soil_ph: null },
    care: 'Проверяйте равномерность всходов.' },
];

function cropRun(care?: Record<string, string>): ChatRun {
  return { ...failedRun, status: 'completed', result_snapshot: { result: {
    kind: 'analysis', answer: 'Стоит рассмотреть ячмень.', point: failedRun.point!,
    recommendation_ids: ['barley', 'sun'], care_advice: care, question: failedRun.question, sources: {},
    forecast: { source: '', available: false, timezone: '', retrieved_at: '', days: [],
      temperature_unit: '°C', precipitation_unit: 'мм', reason: null, partial: false },
  } } };
}

describe('Chat', () => {
  const actionLabels = ['Перегенерировать ответ', 'Откатиться к сообщению', 'Редактировать'];
  const savedMessages = {
    ...detail,
    messages: [
      { ...detail.messages[0], id: 'my-message' },
      { ...detail.messages[1], id: 'advisor-message' },
      { role: 'user', text: 'Что посеять на поле?' },
    ],
  };

  it('shows direct buttons below the persisted user message and confirms regeneration or rollback', () => {
    const onMessageAction = vi.fn();
    render(<Chat detail={savedMessages} onRetry={() => {}} onCheckStatus={() => {}} onMessageAction={onMessageAction} />);

    const savedMessage = screen.getAllByText('Что посеять на поле?')[0];
    for (const name of actionLabels) {
      const button = screen.getByRole('button', { name });
      expect(button.closest('li')).toBe(savedMessage.closest('li'));
      expect(savedMessage.compareDocumentPosition(button) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    }
    expect(screen.queryByRole('button', { name: 'Действия с сообщением' })).toBeNull();
    const regenerate = screen.getByRole('button', { name: 'Перегенерировать ответ' });
    fireEvent.click(regenerate);
    expect(onMessageAction).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Отмена' }));
    expect(document.activeElement).toBe(regenerate);
    expect(onMessageAction).not.toHaveBeenCalled();
    fireEvent.click(regenerate);
    fireEvent.click(screen.getByRole('button', { name: 'Подтвердить перегенерацию' }));
    expect(onMessageAction).toHaveBeenLastCalledWith('my-message', { kind: 'regenerate' });

    fireEvent.click(screen.getByRole('button', { name: 'Откатиться к сообщению' }));
    expect(onMessageAction).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: 'Подтвердить откат' }));
    expect(onMessageAction).toHaveBeenLastCalledWith('my-message', { kind: 'rollback' });
  });

  it('sends a confirmed nonblank edit and preserves the draft if the same message remains', () => {
    const onMessageAction = vi.fn();
    const props = { detail: savedMessages, onRetry: () => {}, onCheckStatus: () => {}, onMessageAction };
    const view = render(<Chat {...props} />);

    fireEvent.click(screen.getByRole('button', { name: 'Редактировать' }));
    const field = screen.getByRole<HTMLTextAreaElement>('textbox', { name: 'Текст сообщения' });
    const save = screen.getByRole<HTMLButtonElement>('button', { name: 'Сохранить и отправить' });
    expect(field.value).toBe('Что посеять на поле?');
    expect(save.disabled).toBe(true);
    fireEvent.change(field, { target: { value: '  ' } });
    expect(save.disabled).toBe(true);
    fireEvent.change(field, { target: { value: '  Когда сеять ячмень?  ' } });
    expect(save.disabled).toBe(false);
    expect(onMessageAction).not.toHaveBeenCalled();
    fireEvent.click(save);
    expect(onMessageAction).toHaveBeenCalledWith('my-message', { kind: 'edit', text: 'Когда сеять ячмень?' });
    view.rerender(<Chat {...props} busy />);
    expect(field.disabled).toBe(true);
    expect(save.disabled).toBe(true);
    view.rerender(<Chat {...props} />);
    expect(field.value).toBe('  Когда сеять ячмень?  ');
    expect(save.disabled).toBe(false);
  });

  it('blocks message actions while an existing request is unresolved and avoids a duplicate replacement bubble', () => {
    const live: LiveProgress = {
      question: 'Что посеять на поле?', point: null, runId: null, serverAccepted: false,
      phase: 'running', message: null, statuses: [], replacementMessageId: 'my-message',
    };
    render(<Chat detail={{ ...savedMessages, messages: savedMessages.messages.slice(0, 2) }}
      onRetry={() => {}} onCheckStatus={() => {}} onMessageAction={() => {}} retryBlocked live={live} />);

    for (const name of actionLabels) {
      expect(screen.getByRole<HTMLButtonElement>('button', { name }).disabled).toBe(true);
    }
    expect(screen.getAllByText(live.question)).toHaveLength(1);
  });

  it('shows only selected crop cards in the matching assistant reply and uses its care advice', async () => {
    vi.mocked(getCrops).mockResolvedValue(profiles);
    const advice = 'Осмотрите всходы ячменя и следите за появлением сорняков.';
    const run = cropRun({ barley: advice, unrelated: 'Посторонняя культура' });
    const answer = { role: 'assistant', text: run.result_snapshot!.result.answer!, run_id: run.id };
    render(<Chat detail={{ ...detail, messages: [...detail.messages, answer], runs: [run] }}
      onRetry={() => {}} onCheckStatus={() => {}} />);

    const cards = await screen.findByRole('list', { name: 'Культуры из ответа' });
    expect(cards.closest('.message')?.textContent).toContain(answer.text);
    expect(within(cards).getAllByRole('listitem')).toHaveLength(1);
    expect(within(cards).getByRole('heading', { name: 'Ячмень' })).toBeTruthy();
    expect(within(cards).getByText('15–20 °C')).toBeTruthy();
    expect(within(cards).getByText(advice)).toBeTruthy();
    expect(within(cards).queryByText('Осадки за год')).toBeNull();
    expect(screen.queryByText(profiles[1].care)).toBeNull();
    expect(within(cards).queryByRole('link')).toBeNull();
    expect(document.querySelector('.run-body .crop-cards')).toBeNull();
  });

  it('shares the catalogue across chats and displays archived message IDs without their run', async () => {
    vi.mocked(getCrops).mockReset().mockResolvedValue(profiles);
    const saved = cropRun();
    const oldDetail = { ...detail, runs: [saved],
      messages: [{ role: 'assistant', text: saved.result_snapshot!.result.answer! }] };
    const view = render(<Chat detail={oldDetail} onRetry={() => {}} onCheckStatus={() => {}} />);
    const first = await screen.findByRole('list', { name: 'Культуры из ответа' });
    expect(within(first).getByText(profiles[0].care)).toBeTruthy();
    expect(within(first).getByText('6–7,5')).toBeTruthy();
    expect(within(first).getByText('600–900 мм')).toBeTruthy();
    expect(within(first).getByText('яровая форма')).toBeTruthy();

    const older = { ...detail, id: 'other-chat', runs: [], messages: [{ role: 'assistant',
      text: 'Обсуждали подсолнечник.', run_id: 'older', recommendation_ids: ['sun'], care_advice: null }] };
    view.rerender(<Chat detail={older} onRetry={() => {}} onCheckStatus={() => {}} />);
    expect(screen.getByText(profiles[0].care)).toBeTruthy();
    expect(screen.queryByRole('heading', { name: 'Ячмень' })).toBeNull();
    expect(getCrops).toHaveBeenCalledTimes(1);
  });

  it('keeps the answer visible when catalogue loading fails and retries in place', async () => {
    vi.mocked(getCrops).mockReset().mockRejectedValueOnce(new Error('offline')).mockResolvedValue(profiles);
    const saved = cropRun();
    render(<Chat detail={{ ...detail, runs: [saved], messages: [] }} onRetry={() => {}} onCheckStatus={() => {}} />);
    fireEvent.click(screen.getByText(saved.question));
    const retry = await screen.findByRole('button', { name: 'Попробовать ещё раз' });
    expect(screen.getByText(saved.result_snapshot!.result.answer!)).toBeTruthy();
    fireEvent.click(retry);
    const cards = await screen.findByRole('list', { name: 'Культуры из ответа' });
    expect(cards.closest('.run-body')).toBeTruthy();
    expect(getCrops).toHaveBeenCalledTimes(2);
  });

  it('does not request the catalogue when no crop was recommended', () => {
    vi.mocked(getCrops).mockReset();
    const run = cropRun({});
    render(<Chat detail={{ ...detail, runs: [run], messages: [
      { role: 'assistant', text: 'Здравствуйте!' },
      { role: 'assistant', text: run.result_snapshot!.result.answer!, run_id: run.id },
    ] }} onRetry={() => {}} onCheckStatus={() => {}} />);
    expect(getCrops).not.toHaveBeenCalled();
    expect(screen.queryByRole('list', { name: 'Культуры из ответа' })).toBeNull();
  });

  it('shows saved messages and the original point of a failed analysis', () => {
    render(<Chat detail={detail} onRetry={() => {}} onCheckStatus={() => {}} />);

    expect(screen.getByText('Что посеять на поле?')).toBeTruthy();
    expect(screen.getByText('Сравнение готово.')).toBeTruthy();
    expect(screen.getByText(/46[.,]5000.*40[.,]1000/)).toBeTruthy();
  });

  it('keeps the original barley card and shows only the follow-up answer or retry notice beneath it', async () => {
    vi.mocked(getCrops).mockResolvedValue(profiles);
    const first = cropRun({ barley: profiles[1].care });
    const question = 'Когда сеять ячмень?';
    const retryNotice = 'Количество запросов превышено, попробуй чуть позже!';
    const reply = 'Яровой ячмень высевают весной, когда почва готова к обработке.';
    const saved = (answer: string, available: boolean): ChatDetail => {
      const followUp: ChatRun = { ...first, id: 'follow-up', question, result_snapshot: { result: {
        kind: 'conversation', point: first.point, question, answer, model: { available },
      } } };
      return { ...detail, runs: [followUp, first], messages: [
        { role: 'user', text: first.question, run_id: first.id },
        { role: 'assistant', text: first.result_snapshot!.result.answer!, run_id: first.id },
        { role: 'user', text: question, run_id: followUp.id },
        { role: 'assistant', text: answer, run_id: followUp.id },
      ] };
    };
    const live: LiveProgress = { question, point: first.point, runId: 'follow-up', serverAccepted: true,
      phase: 'running', message: null, statuses: [{ name: 'model', available: false, reason: 'timeout' }] };
    const view = render(<Chat detail={saved(retryNotice, false)} live={live} onRetry={() => {}} onCheckStatus={() => {}} />);
    const original = await screen.findByRole('heading', { name: 'Ячмень' });
    expect(original.closest('.message')?.textContent).toContain(first.result_snapshot!.result.answer);
    expect(screen.getByText(retryNotice).closest('.message')?.textContent).toBe('Советник' + retryNotice);
    expect(screen.queryByText('Пояснение модели')).toBeNull();
    expect(screen.queryByText(question, { selector: 'summary strong' })).toBeNull();

    view.rerender(<Chat detail={saved(reply, true)} onRetry={() => {}} onCheckStatus={() => {}} />);
    expect(screen.getByText(reply).closest('.message')?.textContent).toBe('Советник' + reply);
    expect(screen.getAllByRole('heading', { name: 'Ячмень' })).toHaveLength(1);
    expect(screen.getAllByText('15–20 °C')).toHaveLength(1);
  });

  it('retries the saved question and point through the original run', () => {
    const retry = vi.fn();
    render(<Chat detail={detail} onRetry={retry} onCheckStatus={() => {}} />);

    fireEvent.click(screen.getByRole('button', { name: /Повторить.*горох/ }));
    expect(retry).toHaveBeenCalledWith(failedRun);
  });

  it('disables archived retry while this chat is sending another request', () => {
    render(<Chat detail={detail} onRetry={() => {}} onCheckStatus={() => {}} busy />);

    expect((screen.getByRole('button', { name: /Повторить.*горох/ }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('marks a partial forecast as incomplete during live progress', () => {
    const live: LiveProgress = {
      question: 'Что посеять на поле?', point: { lat: 47.2, lon: 39.7 },
      runId: 'run-2', serverAccepted: true, phase: 'running', message: null,
      statuses: [{ name: 'forecast', source: 'Open-Meteo', available: true,
        partial: true, reason: 'Missing forecast values for 2026-11-30' }],
    };
    render(<Chat detail={detail} live={live} onRetry={() => {}} onCheckStatus={() => {}} />);

    const forecastStep = screen.getByText('Прогноз Open-Meteo').closest('li');
    expect(forecastStep?.classList.contains('step-warning')).toBe(true);
    expect(within(forecastStep!).getByText('Получены частично')).toBeTruthy();
    expect(within(forecastStep!).getByText(/2026-11-30/)).toBeTruthy();
  });

  it('shows a completed forecast source as awaiting the final result during live comparison', () => {
    const live: LiveProgress = {
      question: 'Что посеять на поле?', point: { lat: 47.25, lon: 38.5 },
      runId: 'run-2', serverAccepted: true, phase: 'running', message: null,
      statuses: [{ name: 'forecast', source: 'Open-Meteo', available: true }],
    };
    render(<Chat detail={detail} live={live} onRetry={() => {}} onCheckStatus={() => {}} />);

    const forecastStep = screen.getByText('Прогноз Open-Meteo').closest('li');
    expect(within(forecastStep!).getByText('Данные получены')).toBeTruthy();
    expect(screen.queryByText(/прогноз загружается/i)).toBeNull();
  });

  it('translates a missing demo fixture reason in both live status and forecast panel', () => {
    const live: LiveProgress = {
      question: 'Что посеять на поле?', point: { lat: 47.5, lon: 40.1 },
      runId: 'run-2', serverAccepted: true, phase: 'running', message: null,
      statuses: [{ name: 'forecast', source: 'Open-Meteo (DEMO fixture)', available: false,
        reason: 'demo_point_not_in_fixture' }],
    };
    render(<Chat detail={detail} live={live} onRetry={() => {}} onCheckStatus={() => {}} />);

    expect(screen.getAllByText(/для выбранной точки нет демонстрационных данных/i))
      .toHaveLength(1);
    expect(screen.queryByText(/demo_point_not_in_fixture/)).toBeNull();
  });

  it('explains a missing soil cell during progress without exposing its code', () => {
    const live: LiveProgress = {
      question: 'Какой pH?', point: { lat: 47.2357, lon: 39.7015 },
      runId: 'run-city', serverAccepted: true, phase: 'running', message: null,
      statuses: [{ name: 'soil', source: 'ISRIC SoilGrids', available: false, reason: 'nodata' }],
    };
    render(<Chat detail={detail} live={live} onRetry={() => {}} onCheckStatus={() => {}} />);

    expect(screen.getByText(/данных о почве для этой точки нет/i)).toBeTruthy();
    expect(screen.queryByText(/nodata/i)).toBeNull();
  });

  it('keeps an old saved answer readable without changing its stored snapshot', () => {
    const oldAnswer = 'Пшеница мягкая: pH почвы — данных недостаточно: Значение pH почвы недоступно: nodata.';
    const oldRun: ChatRun = {
      ...failedRun, status: 'completed', result_snapshot: {
        result: {
          point: failedRun.point!, question: failedRun.question, recommendation_ids: [],
          forecast: {
            source: 'Open-Meteo',
            available: false, timezone: 'Europe/Moscow', retrieved_at: '2026-12-01T10:00:00Z',
            days: [], temperature_unit: '°C', precipitation_unit: 'mm', reason: null, partial: false,
          },
          sources: {}, answer: oldAnswer,
        },
      },
    };
    render(<Chat detail={{ ...detail, messages: [{ role: 'assistant', text: oldAnswer }], runs: [oldRun] }}
      onRetry={() => {}} onCheckStatus={() => {}} />);

    expect(screen.getAllByText(/данных о почве для этой точки нет/i)).toHaveLength(1);
    expect(screen.queryByText(/nodata/i)).toBeNull();
    expect(oldRun.result_snapshot?.result.answer).toBe(oldAnswer);
  });
});
