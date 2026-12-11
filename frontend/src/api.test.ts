import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError, StreamInterruptedError, getChat, getEconomicsContext, getRun, sendMessage } from './api';
import type { WorkflowEvent } from './types';

const encoder = new TextEncoder();

function streamedResponse(chunks: Uint8Array[]): Response {
  return new Response(new ReadableStream<Uint8Array>({
    start(controller) {
      chunks.forEach((chunk) => controller.enqueue(chunk));
      controller.close();
    },
  }), { headers: { 'Content-Type': 'text/event-stream' } });
}

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('saved status reads', () => {
  it('lets the economics context return partial data after a slow climate lookup', async () => {
    vi.useFakeTimers();
    const context = { soil_ph: 6.8, annual_precipitation_mm: null, mean_temperature_c: null, climate_period: null };
    vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>(resolve => {
      setTimeout(() => resolve(Response.json(context)), 17_000);
    })));
    const result = getEconomicsContext({ lat: 47.2, lon: 39.7 }, new AbortController().signal)
      .then(value => value, (error: unknown) => error);

    await vi.advanceTimersByTimeAsync(17_000);
    expect(await result).toEqual(context);
  });
  it('stops waiting when chat details never return headers', async () => {
    vi.useFakeTimers();
    vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>(() => {})));
    let outcome: unknown = 'pending';
    void getChat('chat-1').then((value) => { outcome = value; }, (error) => { outcome = error; });

    await vi.advanceTimersByTimeAsync(20_000);

    expect(outcome).toMatchObject({ message: expect.stringContaining('время ожидания') });
  });

  it('stops waiting when a saved run has an open JSON body', async () => {
    vi.useFakeTimers();
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(new ReadableStream<Uint8Array>(), {
      headers: { 'Content-Type': 'application/json' },
    })));
    let outcome: unknown = 'pending';
    void getRun('chat-1', 'run-1').then((value) => { outcome = value; }, (error) => { outcome = error; });

    await vi.advanceTimersByTimeAsync(20_000);

    expect(outcome).toMatchObject({ message: expect.stringContaining('время ожидания') });
  });
});

describe('sendMessage', () => {
  it('recovers when the server never returns SSE headers', async () => {
    vi.useFakeTimers();
    vi.stubGlobal('fetch', vi.fn((_url: string, init: RequestInit) => new Promise<Response>((_resolve, reject) => {
      init.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true });
    })));
    let outcome: unknown = 'pending';
    const sending = sendMessage('chat-1', 'Вопрос', { lat: 47, lon: 39 }, 'csrf-1', 'key-no-headers', () => {});
    void sending.then((value) => { outcome = value; }, (error) => { outcome = error; });

    await vi.advanceTimersByTimeAsync(30_000);

    expect(outcome).toMatchObject({ name: 'StreamInterruptedError', runId: null } satisfies Partial<StreamInterruptedError>);
  });

  it('surfaces a server error even when its response body never ends', async () => {
    vi.useFakeTimers();
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(new ReadableStream<Uint8Array>(), {
      status: 503,
      headers: { 'Content-Type': 'application/json' },
    })));
    let outcome: unknown = 'pending';
    const sending = sendMessage('chat-1', 'Вопрос', { lat: 47, lon: 39 }, 'csrf-1', 'key-error-body', () => {});
    void sending.then((value) => { outcome = value; }, (error) => { outcome = error; });

    await vi.advanceTimersByTimeAsync(30_000);

    expect(outcome).toMatchObject({ name: 'ApiError', status: 503 } satisfies Partial<ApiError>);
  });

  it('reads split SSE frames, ignores heartbeats and emits the saved completion', async () => {
    const body = encoder.encode(
      'event: started\ndata: {"run_id":"run-1","point":{"lat":47,"lon":39}}\n\n' +
      ': heartbeat\n\n' +
      'event: source_status\ndata: {"run_id":"run-1","name":"soil","available":false,"reason":"Нет почвы"}\n\n' +
      'event: completed\ndata: {"run_id":"run-1","result":{"recommendation_ids":[]}}\n\n',
    );
    const split = body.indexOf(encoder.encode('Нет')[0]);
    const fetchMock = vi.fn().mockResolvedValue(streamedResponse([
      body.slice(0, split + 1), body.slice(split + 1, split + 4), body.slice(split + 4),
    ]));
    vi.stubGlobal('fetch', fetchMock);
    const events: WorkflowEvent[] = [];

    const terminal = await sendMessage('chat-1', 'Что посеять?', { lat: 47, lon: 39 }, 'csrf-1', 'key-1',
      (event) => events.push(event));

    expect(events.map((event) => event.kind)).toEqual(['started', 'source_status', 'completed']);
    expect(events[1]).toMatchObject({ reason: 'Нет почвы' });
    expect(terminal.kind).toBe('completed');
    expect(fetchMock).toHaveBeenCalledWith('/api/chats/chat-1/messages', expect.objectContaining({
      method: 'POST', credentials: 'same-origin',
      headers: expect.objectContaining({ 'X-CSRF-Token': 'csrf-1', 'Idempotency-Key': 'key-1' }),
    }));
  });

  it('reports the run ID when the stream ends before a terminal event', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(streamedResponse([
      encoder.encode('event: started\ndata: {"run_id":"run-2","point":{"lat":47,"lon":39}}\n\n'),
    ])));

    await expect(sendMessage('chat-1', 'Вопрос', { lat: 47, lon: 39 }, 'csrf-1', 'key-2', () => {}))
      .rejects.toMatchObject({ name: 'StreamInterruptedError', runId: 'run-2' } satisfies Partial<StreamInterruptedError>);
  });

  it('reports the run ID when a stream stops sending heartbeats without closing', async () => {
    vi.useFakeTimers();
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(encoder.encode('event: started\ndata: {"run_id":"run-stalled","point":{"lat":47,"lon":39}}\n\n'));
      },
    }), { headers: { 'Content-Type': 'text/event-stream' } })));
    let started!: () => void;
    const firstEvent = new Promise<void>((resolve) => { started = resolve; });
    let outcome: unknown = 'pending';
    const sending = sendMessage('chat-1', 'Вопрос', { lat: 47, lon: 39 }, 'csrf-1', 'key-stalled',
      (event) => { if (event.kind === 'started') started(); });
    void sending.then((value) => { outcome = value; }, (error) => { outcome = error; });

    await firstEvent;
    await vi.advanceTimersByTimeAsync(30_000);

    expect(outcome).toMatchObject({ name: 'StreamInterruptedError', runId: 'run-stalled' } satisfies Partial<StreamInterruptedError>);
  });

  it('does not treat incomplete bytes as a heartbeat', async () => {
    vi.useFakeTimers();
    let controller!: ReadableStreamDefaultController<Uint8Array>;
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(new ReadableStream<Uint8Array>({
      start(stream) {
        controller = stream;
        controller.enqueue(encoder.encode('event: started\ndata: {"run_id":"run-trickle","point":{"lat":47,"lon":39}}\n\n'));
      },
    }), { headers: { 'Content-Type': 'text/event-stream' } })));
    let started!: () => void;
    const firstEvent = new Promise<void>((resolve) => { started = resolve; });
    let outcome: unknown = 'pending';
    const sending = sendMessage('chat-1', 'Вопрос', { lat: 47, lon: 39 }, 'csrf-1', 'key-trickle',
      (event) => { if (event.kind === 'started') started(); });
    void sending.then((value) => { outcome = value; }, (error) => { outcome = error; });

    await firstEvent;
    await vi.advanceTimersByTimeAsync(10_000);
    controller.enqueue(encoder.encode(': broken'));
    await vi.advanceTimersByTimeAsync(10_000);
    controller.enqueue(encoder.encode(' upstream'));
    await vi.advanceTimersByTimeAsync(10_000);

    expect(outcome).toMatchObject({ name: 'StreamInterruptedError', runId: 'run-trickle' } satisfies Partial<StreamInterruptedError>);
  });

  it('surfaces the server rejection of a point outside the region', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(
      JSON.stringify({ detail: 'point outside Rostov Oblast' }),
      { status: 422, headers: { 'Content-Type': 'application/json' } },
    )));

    await expect(sendMessage('chat-1', 'Вопрос', { lat: 0, lon: 0 }, 'csrf-1', 'key-3', () => {}))
      .rejects.toMatchObject({ status: 422, message: expect.stringContaining('Ростовской области') } satisfies Partial<ApiError>);
  });
});
