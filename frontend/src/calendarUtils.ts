import { useRef, useState } from 'react';

import { ApiError } from './api';

const localDate = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Europe/Moscow', year: 'numeric', month: '2-digit', day: '2-digit',
});
const shortDate = new Intl.DateTimeFormat('ru-RU', { timeZone: 'UTC', day: 'numeric', month: 'short' });
const monthFormat = new Intl.DateTimeFormat('ru-RU', { timeZone: 'UTC', month: 'long' });
const noteDate = new Intl.DateTimeFormat('ru-RU', {
  timeZone: 'Europe/Moscow', day: 'numeric', month: 'short', year: 'numeric',
});

export function calendarToday(): string {
  return localDate.format(new Date());
}

export function calendarDay(date: string, offset: number): string {
  const day = new Date(`${date}T00:00:00Z`);
  day.setUTCDate(day.getUTCDate() + offset);
  return day.toISOString().slice(0, 10);
}

export function mondayOf(date: string): string {
  const day = new Date(`${date}T00:00:00Z`).getUTCDay();
  return calendarDay(date, -((day + 6) % 7));
}

export function formatDay(date: string): string {
  return shortDate.format(new Date(`${date}T00:00:00Z`));
}

export function formatSowingMonth(month: number, year: number): string {
  return `${monthFormat.format(new Date(Date.UTC(2000, month - 1, 1)))} ${year}`;
}

export function formatNoteDate(date: string): string {
  return noteDate.format(new Date(date));
}

export function cropLabel(name: string, form: string | null): string {
  return form ? `${name} (${form})` : name;
}

export function calendarError(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 429) return 'Количество запросов превышено, попробуй чуть позже!';
    return error.message;
  }
  return 'Не удалось связаться с сервером. Попробуйте ещё раз.';
}

export function useCalendarAction() {
  const active = useRef(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function run<T>(operation: () => Promise<T>, apply: (result: T) => void) {
    if (active.current) return;
    active.current = true;
    setPending(true);
    setError(null);
    try {
      apply(await operation());
    } catch (failure) {
      setError(calendarError(failure));
    } finally {
      active.current = false;
      setPending(false);
    }
  }

  return { pending, error, run };
}
