import type { ChatDetail, ChatRun, ChatSummary, CropProfile, DemoDescription, EconomicsBaseline, EconomicsContext, Point, Session, WorkflowEvent } from './types';
import type {
  Field, FieldMessage, FieldNote, FieldTask, Planting, PlantingAssessment, PlantingDetail, PlantingUpdate,
} from './fieldCalendarTypes';

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
    this.name = 'ApiError';
  }
}

export class StreamInterruptedError extends Error {
  constructor(public runId: string | null, message = 'Связь с сервером прервалась') {
    super(message);
    this.name = 'StreamInterruptedError';
  }
}

function detailMessage(detail: unknown, status: number): string {
  if (detail === 'Email already registered') return 'Эта почта уже зарегистрирована.';
  if (detail === 'Invalid credentials') return 'Неверная почта или пароль.';
  if (detail === 'Invalid email address') return 'Проверьте адрес почты.';
  if (detail === 'point outside Rostov Oblast') {
    return 'Точка вне Ростовской области. Выберите участок внутри контура.';
  }
  if (detail === 'chat history has changed') return 'История диалога изменилась. Откройте диалог заново и повторите действие.';
  if (detail === 'message not found') return 'Сообщение больше недоступно. Откройте диалог заново.';
  if (detail === 'request was removed from chat history') return 'Этот запрос был удалён из истории диалога.';
  if (status === 401) return 'Нужен вход в аккаунт или сессия истекла.';
  if (status === 403) return 'Доступ запрещён. Обновите страницу и войдите снова.';
  if (status === 409) return 'В этом диалоге уже выполняется запрос или ключ запроса занят.';
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) {
    return detail.map((item) => typeof item?.msg === 'string' ? item.msg : '').filter(Boolean).join('; ') || 'Проверьте данные запроса.';
  }
  return `Сервер ответил с ошибкой ${status}.`;
}

async function errorFromResponse(response: Response): Promise<ApiError> {
  // A proxy can send a 5xx status while keeping its error body open forever.
  // The status alone is enough to start recovery of an uncertain POST.
  if (response.status >= 500) {
    return new ApiError(response.status, detailMessage(null, response.status));
  }
  const payload = await response.json().catch(() => null) as { detail?: unknown } | null;
  return new ApiError(response.status, detailMessage(payload?.detail, response.status));
}

async function requestJson<T>(path: string, init?: RequestInit, timeoutMs?: number): Promise<T> {
  const timeoutController = timeoutMs === undefined ? null : new AbortController();
  const signal = timeoutController && init?.signal
    ? AbortSignal.any([init.signal, timeoutController.signal])
    : timeoutController?.signal ?? init?.signal;
  const request = async () => {
    const response = await fetch(path, { ...init, credentials: 'same-origin', signal });
    if (!response.ok) throw await errorFromResponse(response);
    if (response.status === 204) return undefined as T;
    return await response.json() as T;
  };
  if (!timeoutController || timeoutMs === undefined) return await request();

  let timeout: ReturnType<typeof setTimeout> | undefined;
  let timedOut = false;
  try {
    return await Promise.race([
      request(),
      new Promise<never>((_, reject) => {
        timeout = setTimeout(() => {
          timedOut = true;
          reject(new Error('Превышено время ожидания ответа сервера. Проверьте статус ещё раз.'));
          timeoutController.abort();
        }, timeoutMs);
      }),
    ]);
  } catch (error) {
    if (timedOut) throw new Error('Превышено время ожидания ответа сервера. Проверьте статус ещё раз.');
    throw error;
  } finally {
    clearTimeout(timeout);
  }
}

function mutationHeaders(csrf: string): HeadersInit {
  return { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf };
}

export function getDemo(): Promise<DemoDescription> {
  return requestJson('/api/demo');
}

export async function getSession(): Promise<Session | null> {
  try {
    return await requestJson<Session>('/api/auth/me');
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) return null;
    throw error;
  }
}

export function signIn(email: string, password: string): Promise<Session> {
  return requestJson('/api/auth/login', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ email, password }),
  });
}

export function signUp(email: string, password: string): Promise<Session> {
  return requestJson('/api/auth/register', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ email, password }),
  });
}

export async function signOut(csrf: string): Promise<void> {
  await requestJson<void>('/api/auth/logout', {
    method: 'POST', headers: mutationHeaders(csrf),
  });
}

export function listChats(): Promise<ChatSummary[]> {
  return requestJson('/api/chats');
}

export function getCrops(signal: AbortSignal): Promise<CropProfile[]> {
  return requestJson('/api/crops', { signal }, 15_000);
}

function fieldPath(fieldId: string): string {
  return `/api/fields/${encodeURIComponent(fieldId)}`;
}

function plantingPath(plantingId: string): string {
  return `/api/plantings/${encodeURIComponent(plantingId)}`;
}

function calendarMutation<T>(path: string, method: 'POST' | 'PATCH', csrf: string, data?: object): Promise<T> {
  return requestJson(path, { method, headers: mutationHeaders(csrf), body: JSON.stringify(data) });
}

export function listFields(signal: AbortSignal): Promise<Field[]> {
  return requestJson('/api/fields', { signal }, 15_000);
}

export function createField(point: Point, name: string | undefined, csrf: string): Promise<Field> {
  return calendarMutation('/api/fields', 'POST', csrf, { point, name });
}

export function renameField(fieldId: string, name: string, csrf: string): Promise<Field> {
  return calendarMutation(fieldPath(fieldId), 'PATCH', csrf, { name });
}

export function createPlanting(fieldId: string, cropId: string, harvestYear: number, csrf: string): Promise<Planting> {
  return calendarMutation(`${fieldPath(fieldId)}/plantings`, 'POST', csrf, {
    crop_id: cropId, harvest_year: harvestYear,
  });
}

export function getPlanting(plantingId: string, signal: AbortSignal): Promise<PlantingDetail> {
  return requestJson(plantingPath(plantingId), { signal }, 15_000);
}

export function updatePlanting(plantingId: string, changes: PlantingUpdate, csrf: string): Promise<Planting> {
  return calendarMutation(plantingPath(plantingId), 'PATCH', csrf, changes);
}

export function createFieldTask(plantingId: string, title: string, dueDate: string, csrf: string): Promise<FieldTask> {
  return calendarMutation(`${plantingPath(plantingId)}/tasks`, 'POST', csrf, { title, due_date: dueDate });
}

export function completeFieldTask(plantingId: string, taskId: string, completed: boolean, csrf: string): Promise<FieldTask> {
  return calendarMutation(`${plantingPath(plantingId)}/tasks/${encodeURIComponent(taskId)}`, 'PATCH', csrf, { completed });
}

export function createFieldNote(plantingId: string, text: string, csrf: string): Promise<FieldNote> {
  return calendarMutation(`${plantingPath(plantingId)}/notes`, 'POST', csrf, { text });
}

export function assessPlanting(plantingId: string, csrf: string): Promise<PlantingAssessment> {
  return calendarMutation(`${plantingPath(plantingId)}/assessment`, 'POST', csrf);
}

export function sendPlantingMessage(plantingId: string, text: string, csrf: string): Promise<FieldMessage[]> {
  return calendarMutation(`${plantingPath(plantingId)}/messages`, 'POST', csrf, { text });
}

export function generateWeeklyPlan(plantingId: string, weekStart: string, csrf: string): Promise<FieldTask[]> {
  return calendarMutation(`${plantingPath(plantingId)}/weekly-plan`, 'POST', csrf, { week_start: weekStart });
}

export function getEconomicsBaselines(signal: AbortSignal): Promise<EconomicsBaseline[]> {
  return requestJson('/api/economics/baselines', { signal }, 15_000);
}

export function getEconomicsContext({ lat, lon }: Point, signal: AbortSignal): Promise<EconomicsContext> {
  const query = new URLSearchParams({ lat: String(lat), lon: String(lon) });
  return requestJson(`/api/economics/context?${query}`, { signal }, 20_000);
}

export function createChat(csrf: string): Promise<ChatSummary> {
  return requestJson('/api/chats', { method: 'POST', headers: mutationHeaders(csrf) });
}

export function getChat(chatId: string): Promise<ChatDetail> {
  return requestJson(`/api/chats/${encodeURIComponent(chatId)}`, undefined, 15_000);
}

export function rollbackChat(
  chatId: string, messageId: string, historyVersion: number, csrf: string, expectedUpdatedAt: string,
): Promise<ChatDetail> {
  return requestJson(`/api/chats/${encodeURIComponent(chatId)}/messages/${encodeURIComponent(messageId)}/rollback`, {
    method: 'POST', headers: mutationHeaders(csrf),
    body: JSON.stringify({ history_version: historyVersion, expected_updated_at: expectedUpdatedAt }),
  }, 15_000);
}

export function getRun(chatId: string, runId: string): Promise<ChatRun> {
  return requestJson(`/api/chats/${encodeURIComponent(chatId)}/runs/${encodeURIComponent(runId)}`, undefined, 15_000);
}

type TerminalEvent = Extract<WorkflowEvent, { kind: 'completed' | 'run_error' }>;

// The API sends a heartbeat every 10 seconds. Allow for one delayed heartbeat,
// then recover from proxies that leave a broken upstream response open.
const STREAM_IDLE_TIMEOUT_MS = 25_000;

function parseFrame(frame: string): WorkflowEvent | null {
  let kind = '';
  const data: string[] = [];
  for (const line of frame.split('\n')) {
    if (line.startsWith('event:')) kind = line.slice(6).trim();
    else if (line.startsWith('data:')) data.push(line.slice(5).trimStart());
  }
  if (!kind || data.length === 0) return null;
  if (!['started', 'source_status', 'comparison_ready', 'completed', 'run_error'].includes(kind)) return null;
  return { kind, ...JSON.parse(data.join('\n')) } as WorkflowEvent;
}

export async function sendMessage(
  chatId: string, question: string, point: Point | null, csrf: string,
  idempotencyKey: string, onEvent: (event: WorkflowEvent) => void,
  signal?: AbortSignal, replacement?: { messageId: string; historyVersion: number; expectedUpdatedAt: string },
): Promise<TerminalEvent> {
  const timeoutController = new AbortController();
  const requestSignal = signal
    ? AbortSignal.any([signal, timeoutController.signal]) : timeoutController.signal;
  let headerTimeout: ReturnType<typeof setTimeout> | undefined;
  let headersTimedOut = false;
  let response: Response;
  try {
    response = await Promise.race([
      fetch(`/api/chats/${encodeURIComponent(chatId)}/messages`, {
        method: 'POST', credentials: 'same-origin', signal: requestSignal,
        headers: { ...mutationHeaders(csrf), 'Idempotency-Key': idempotencyKey,
          'Accept': 'text/event-stream' },
        body: JSON.stringify({ question, point, ...(replacement && {
          replace_message_id: replacement.messageId,
          history_version: replacement.historyVersion,
          expected_updated_at: replacement.expectedUpdatedAt,
        }) }),
      }),
      new Promise<never>((_, reject) => {
        headerTimeout = setTimeout(() => {
          headersTimedOut = true;
          reject(new StreamInterruptedError(null));
          timeoutController.abort();
        }, STREAM_IDLE_TIMEOUT_MS);
      }),
    ]);
  } catch (error) {
    if (headersTimedOut) throw new StreamInterruptedError(null);
    throw error;
  } finally {
    clearTimeout(headerTimeout);
  }
  if (!response.ok) throw await errorFromResponse(response);
  if (!response.body) throw new StreamInterruptedError(null);

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let runId: string | null = null;
  let lastFrameAt = Date.now();
  try {
    while (true) {
      let timeout: ReturnType<typeof setTimeout> | undefined;
      const read = reader.read();
      const idle = new Promise<never>((_, reject) => {
        const remaining = Math.max(0, lastFrameAt + STREAM_IDLE_TIMEOUT_MS - Date.now());
        timeout = setTimeout(() => reject(new StreamInterruptedError(runId)), remaining);
      });
      let done: boolean | undefined;
      let value: Uint8Array | undefined;
      try {
        ({ done, value } = await Promise.race([read, idle]));
      } finally {
        clearTimeout(timeout);
      }
      buffer += done ? decoder.decode() : decoder.decode(value, { stream: true });
      buffer = buffer.replace(/\r\n/g, '\n');
      let end = buffer.indexOf('\n\n');
      while (end !== -1) {
        const frame = buffer.slice(0, end);
        if (frame.trim()) lastFrameAt = Date.now();
        const event = parseFrame(frame);
        buffer = buffer.slice(end + 2);
        if (event) {
          runId = event.run_id || runId;
          onEvent(event);
          if (event.kind === 'completed' || event.kind === 'run_error') return event;
        }
        end = buffer.indexOf('\n\n');
      }
      if (done) break;
    }
  } finally {
    // Cancel a stalled response even if its pending read never settles.
    void reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
  throw new StreamInterruptedError(runId);
}
