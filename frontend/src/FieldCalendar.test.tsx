import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import FieldCalendar from './FieldCalendar';

vi.mock('./MapPicker', () => ({ default: () => null }));

const wheat = {
  id: 'wheat-season', field_id: 'north', crop_id: 'wheat', crop_name: 'Пшеница',
  crop_form: 'озимая', harvest_year: 2027, planned_sowing_date: null, sown_date: null,
  stage: null, finished: false,
};
const barley = { ...wheat, id: 'barley-season', crop_id: 'barley', crop_name: 'Ячмень', crop_form: 'яровой' };
const field = {
  id: 'north', name: 'Северное поле', point: { lat: 47.2, lon: 39.7 }, plantings: [wheat, barley],
};

function mockCalendar(fetchOther: (path: string, init?: RequestInit) => Response | Promise<Response>) {
  vi.stubGlobal('fetch', vi.fn(async (path: string, init?: RequestInit) => {
    if (path === '/api/fields') return Response.json([field]);
    if (path === '/api/crops') return Response.json([]);
    const planting = field.plantings.find(({ id }) => path === `/api/plantings/${id}`);
    if (planting) return Response.json({ field, planting, tasks: [], notes: [], messages: [], planned_weeks: [] });
    return fetchOther(path, init);
  }));
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('FieldCalendar', () => {
  it('opens the weekly agenda with the map, advisor and editing controls closed', async () => {
    mockCalendar(() => Response.json({ detail: 'Unexpected request' }, { status: 400 }));

    render(<FieldCalendar csrf="session" />);

    const agenda = await screen.findByRole('region', { name: 'План на неделю' });
    expect(within(agenda).getByText('На этой неделе работ нет.')).toBeTruthy();
    expect(screen.queryByRole('region', { name: 'Поле на карте' })).toBeNull();
    expect(screen.queryByRole('complementary', { name: 'Помощник по посеву' })).toBeNull();
    expect(screen.queryByRole('textbox', { name: 'Задача' })).toBeNull();
    expect(screen.getByText('Данные посадки').closest('details')).toHaveProperty('open', false);
    expect(screen.getByText('Наблюдения').closest('details')).toHaveProperty('open', false);

    fireEvent.click(screen.getByRole('button', { name: 'Карта поля' }));
    expect(screen.getByRole('region', { name: 'Поле на карте' })).toBeTruthy();
    fireEvent.change(screen.getByRole('textbox', { name: 'Название поля' }), { target: { value: 'Северное 2' } });
    fireEvent.click(screen.getByRole('button', { name: 'Карта поля' }));
    expect(screen.queryByRole('region', { name: 'Поле на карте' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Карта поля' }));
    expect(screen.getByRole('textbox', { name: 'Название поля' })).toHaveProperty('value', 'Северное 2');
    fireEvent.click(screen.getByRole('button', { name: 'Карта поля' }));
    fireEvent.click(within(agenda).getByRole('button', { name: 'Добавить задачу' }));
    expect(within(agenda).getByRole('textbox', { name: 'Задача' })).toBeTruthy();
  });

  it('keeps a late reply with the planting that sent the question', async () => {
    let reply: (value: Response) => void = () => {};
    mockCalendar((path, init) => {
      if (path === '/api/plantings/wheat-season/messages'
        && JSON.parse(String(init?.body)).text === 'Когда ждать всходы?') {
        return new Promise<Response>((resolve) => { reply = resolve; });
      }
      return Response.json({ detail: 'Unexpected request' }, { status: 400 });
    });

    render(<FieldCalendar csrf="session" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Советник' }));
    const question = await screen.findByRole('textbox', { name: 'Вопрос по посеву' });
    fireEvent.change(question, { target: { value: 'Когда ждать всходы?' } });
    fireEvent.click(screen.getByRole('button', { name: 'Отправить' }));
    fireEvent.keyDown(question, { key: 'Escape' });
    expect(screen.queryByRole('complementary', { name: 'Помощник по посеву' })).toBeNull();
    fireEvent.change(screen.getByRole('combobox', { name: 'Посадка' }), { target: { value: barley.id } });
    fireEvent.click(screen.getByRole('button', { name: 'Советник' }));
    const advisor = screen.getByRole('complementary', { name: 'Помощник по посеву' });
    expect(await within(advisor).findByText(/Ячмень/)).toBeTruthy();

    await act(async () => {
      reply(Response.json([
        { id: 'asked', role: 'user', text: 'Когда ждать всходы?', created_at: '2026-12-03T08:00:00Z' },
        { id: 'answered', role: 'assistant', text: 'Проверяйте всходы пшеницы.', created_at: '2026-12-03T08:00:01Z' },
      ]));
    });
    expect(within(advisor).queryByRole('article', { name: 'Ответ помощника' })).toBeNull();
    expect((within(advisor).getByRole('textbox', { name: 'Вопрос по посеву' }) as HTMLTextAreaElement).value).toBe('');

    fireEvent.change(screen.getByRole('combobox', { name: 'Посадка' }), { target: { value: wheat.id } });
    expect(within(advisor).getByRole('article', { name: 'Ответ помощника' }).textContent).toContain('Проверяйте всходы пшеницы.');
  });

  it('puts a generated task on its week after navigation during the request', async () => {
    vi.setSystemTime(new Date('2026-12-03T09:00:00Z'));
    let resolvePlan: (value: Response) => void = () => {};
    mockCalendar((path, init) => {
      if (path === '/api/plantings/wheat-season/weekly-plan'
        && JSON.parse(String(init?.body)).week_start === '2026-11-30') {
        return new Promise<Response>((resolve) => { resolvePlan = resolve; });
      }
      return Response.json({ detail: 'Unexpected request' }, { status: 400 });
    });

    render(<FieldCalendar csrf="session" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Составить план недели' }));
    fireEvent.click(screen.getByRole('button', { name: 'Следующая неделя' }));
    expect(screen.queryByRole('checkbox', { name: 'Проверить всходы' })).toBeNull();

    await act(async () => {
      resolvePlan(Response.json([{ id: 'visit', title: 'Проверить всходы', due_date: '2026-12-04', completed: false }]));
    });
    expect(screen.queryByRole('checkbox', { name: 'Проверить всходы' })).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Предыдущая неделя' }));
    expect(screen.getByRole('checkbox', { name: 'Проверить всходы' })).toBeTruthy();
    expect(screen.getByRole('region', { name: 'План на неделю' }).querySelector('ol')?.children).toHaveLength(1);
    expect(screen.getByRole('button', { name: 'План недели сохранён' })).toHaveProperty('disabled', true);
  });
});
