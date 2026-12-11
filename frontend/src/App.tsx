import { useEffect, useRef, useState } from 'react';
import Chat, { type LiveProgress, type MessageAction } from './Chat';
import EconomicCalculator from './EconomicCalculator';
import MapPicker from './MapPicker';
import * as api from './api';
import type { ChatDetail, ChatRun, ChatSummary, DemoDescription, Point, Session, SourceStatus, WorkflowEvent } from './types';
import './App.css';

type Replacement = { messageId: string; historyVersion: number; expectedUpdatedAt: string };

type PendingRequest = {
  question: string; point: Point | null; key: string; runId: string | null;
  completed: boolean; messageCount: number;
  historyVersion: number;
  replacement?: Replacement;
};

const chatDateFormatter = new Intl.DateTimeFormat('ru-RU', { day: '2-digit', month: 'short' });

function requestKey(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') return crypto.randomUUID();
  return `${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

function mergeRun(detail: ChatDetail, run: ChatRun): ChatDetail {
  const shown = detail.runs.find((item) => item.id === run.id);
  if (shown && (Date.parse(run.updated_at) < Date.parse(shown.updated_at) ||
    (['completed', 'failed', 'cancelled'].includes(shown.status) && run.status !== shown.status))) {
    return detail;
  }
  return { ...detail, runs: [run, ...detail.runs.filter((item) => item.id !== run.id)] };
}

function mergeCompletedRun(detail: ChatDetail, run: ChatRun, messageCount?: number): ChatDetail {
  const alreadyCompleted = detail.runs.some((item) => item.id === run.id && item.status === 'completed');
  const merged = mergeRun(detail, run);
  if (run.status !== 'completed' || (merged === detail && !alreadyCompleted)) return merged;
  const answer = run.result_snapshot?.result.answer;
  const recent = messageCount === undefined ? detail.messages : detail.messages.slice(messageCount);
  const last = recent.at(-1);
  const beforeLast = recent.at(-2);
  const tagged = detail.messages.filter((message) => message.run_id === run.id);
  const legacyHistory = detail.messages.every((message) => !('run_id' in message));
  const answerVisible = tagged.some((message) => message.role === 'assistant') ||
    Boolean(legacyHistory && answer && last?.role === 'assistant' && last.text === answer &&
      beforeLast?.role === 'user' && !beforeLast.run_id && beforeLast.text === run.question);
  const userVisible = answerVisible || tagged.some((message) => message.role === 'user') ||
    (legacyHistory && last?.role === 'user' && last.text === run.question);
  if (userVisible && (!answer || answerVisible)) return merged;
  return { ...merged, messages: [
    ...detail.messages,
    ...(userVisible ? [] : [{ role: 'user', text: run.question, run_id: run.id }]),
    ...(answer && !answerVisible ? [{ role: 'assistant', text: answer, run_id: run.id }] : []),
  ] };
}

function mergeChatList(current: ChatSummary[], incoming: ChatSummary[]): ChatSummary[] {
  const incomingIds = new Set(incoming.map((chat) => chat.id));
  const known = new Map(current.map((chat) => [chat.id, chat]));
  return [
    ...current.filter((chat) => !incomingIds.has(chat.id)),
    ...incoming.map((chat) => {
      const previous = known.get(chat.id);
      if (!previous) return chat;
      if (historyVersion(previous) !== historyVersion(chat)) {
        return historyVersion(previous) > historyVersion(chat) ? previous : chat;
      }
      return Date.parse(previous.updated_at) > Date.parse(chat.updated_at) ? previous : chat;
    }),
  ];
}

function historyVersion(chat: ChatSummary | null | undefined): number {
  return chat?.history_version ?? 0;
}

function detailIsStale(previous: ChatDetail | undefined, incoming: ChatDetail): boolean {
  if (!previous) return false;
  if (historyVersion(previous) !== historyVersion(incoming)) {
    return historyVersion(incoming) < historyVersion(previous);
  }
  const previousTime = Date.parse(previous.updated_at);
  const incomingTime = Date.parse(incoming.updated_at);
  if (incomingTime < previousTime || incoming.messages.length < previous.messages.length) return true;
  for (const shown of previous.runs) {
    const received = incoming.runs.find((run) => run.id === shown.id);
    if (!received) {
      // The server returns only the latest 20 runs; a newer chat can drop older ones.
      if (incomingTime <= previousTime) return true;
    } else if (Date.parse(received.updated_at) < Date.parse(shown.updated_at) ||
      (['completed', 'failed', 'cancelled'].includes(shown.status) && received.status !== shown.status)) {
      return true;
    }
  }
  return false;
}

function statusMessage(status: ChatRun['status']): string {
  if (status === 'completed') return 'Результат сохранён.';
  if (status === 'failed' || status === 'cancelled') return 'Запрос прервался. Его можно повторить.';
  return 'Запрос ещё выполняется. Проверьте статус позже.';
}

function httpError(cause: unknown): cause is Error & { status: number } {
  return cause instanceof Error && 'status' in cause && typeof cause.status === 'number';
}

function interruptedRunId(cause: unknown): string | null {
  if (cause instanceof Error && 'runId' in cause && typeof cause.runId === 'string') {
    return cause.runId;
  }
  return null;
}

export default function App() {
  const [session, setSession] = useState<Session | null | undefined>(undefined);
  const [demoDescription, setDemoDescription] = useState<DemoDescription>({ enabled: false });
  const [chats, setChats] = useState<ChatSummary[]>([]);
  const [selectedChatId, setSelectedChatId] = useState<string | null>(null);
  const [details, setDetails] = useState<Record<string, ChatDetail>>({});
  const [draftPoints, setDraftPoints] = useState<Record<string, Point>>({});
  const [draftQuestions, setDraftQuestions] = useState<Record<string, string>>({});
  const [lives, setLives] = useState<Record<string, LiveProgress | undefined>>({});
  const [sendingChats, setSendingChats] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [authMode, setAuthMode] = useState<'login' | 'register'>('login');
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [workspaceView, setWorkspaceView] = useState<'chats' | 'economics'>('chats');
  const [economicsOpened, setEconomicsOpened] = useState(false);
  const [economicsCropId, setEconomicsCropId] = useState('');
  const pendingRef = useRef<Record<string, PendingRequest>>({});
  const composerRef = useRef<HTMLTextAreaElement>(null);
  const menuButtonRef = useRef<HTMLButtonElement>(null);
  const sidebarCloseRef = useRef<HTMLButtonElement>(null);
  const mapSectionRef = useRef<HTMLElement>(null);
  const sidebarHadFocusRef = useRef(false);
  const controllersRef = useRef<Map<string, AbortController>>(new Map());
  const rollingBackRef = useRef(new Set<string>());
  const accountGenerationRef = useRef(0);

  useEffect(() => {
    if (!sidebarOpen) {
      if (sidebarHadFocusRef.current) menuButtonRef.current?.focus();
      sidebarHadFocusRef.current = false;
      return;
    }
    sidebarHadFocusRef.current = true;
    sidebarCloseRef.current?.focus();
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setSidebarOpen(false);
    };
    window.addEventListener('keydown', closeOnEscape);
    return () => window.removeEventListener('keydown', closeOnEscape);
  }, [sidebarOpen]);

  function isCurrentAccount(generation: number): boolean {
    return accountGenerationRef.current === generation;
  }

  function clearAccount(message: string | null = null) {
    accountGenerationRef.current += 1;
    for (const controller of controllersRef.current.values()) controller.abort();
    controllersRef.current.clear();
    rollingBackRef.current.clear();
    pendingRef.current = {};
    setSession(null);
    setSidebarOpen(false);
    setWorkspaceView('chats');
    setEconomicsOpened(false);
    setEconomicsCropId('');
    setChats([]);
    setSelectedChatId(null);
    setDetails({});
    setDraftPoints({});
    setDraftQuestions({});
    setLives({});
    setSendingChats([]);
    setBusy(false);
    setError(message);
    setPassword('');
    setConfirmPassword('');
    setAuthMode('login');
  }

  function showAccountError(cause: unknown, generation: number, fallback: string) {
    if (!isCurrentAccount(generation)) return;
    const message = cause instanceof Error ? cause.message : fallback;
    if (httpError(cause) && cause.status === 401) clearAccount(message);
    else setError(message);
  }

  useEffect(() => {
    let active = true;
    void api.getDemo().then((description) => {
      if (active) setDemoDescription(description);
    }).catch(() => undefined);
    let generation = accountGenerationRef.current;
    async function restore() {
      try {
        const restored = await api.getSession();
        if (!active || !isCurrentAccount(generation)) return;
        if (restored) generation = ++accountGenerationRef.current;
        setSession(restored);
        if (!restored) return;
        const list = await api.listChats();
        if (!active || !isCurrentAccount(generation)) return;
        setChats((current) => mergeChatList(current, list));
        if (list.length > 0) {
          setSelectedChatId((current) => current ?? list[0].id);
          await refreshDetail(list[0].id, generation);
        }
      } catch (cause) {
        if (active && isCurrentAccount(generation)) {
          setSession((current) => current === undefined ? null : current);
          showAccountError(cause, generation, 'Не удалось загрузить данные.');
        }
      }
    }
    void restore();
    return () => {
      active = false;
      accountGenerationRef.current += 1;
      for (const controller of controllersRef.current.values()) controller.abort();
      controllersRef.current.clear();
    };
  }, []);

  const selectedSummary = chats.find((chat) => chat.id === selectedChatId);
  const detail = selectedChatId
    ? details[selectedChatId] ?? (selectedSummary ? { ...selectedSummary, messages: [], runs: [] } : null)
    : null;
  const selectedPoint = selectedChatId
    ? draftPoints[selectedChatId] ?? (detail ? detail.point : selectedSummary?.point ?? null)
    : null;
  const question = selectedChatId ? draftQuestions[selectedChatId] ?? '' : '';
  const live = selectedChatId ? lives[selectedChatId] ?? null : null;
  const isSending = selectedChatId ? sendingChats.includes(selectedChatId) : false;
  const hasActiveRun = detail?.runs.some((run) => run.status === 'pending' || run.status === 'running') ?? false;
  const composerBlocked = isSending || hasActiveRun || Boolean(selectedChatId && pendingRef.current[selectedChatId]);

  function updateLive(chatId: string, change: (previous: LiveProgress) => LiveProgress) {
    setLives((current) => {
      const previous = current[chatId];
      return previous ? { ...current, [chatId]: change(previous) } : current;
    });
  }

  function isCurrentRequest(chatId: string, request: PendingRequest): boolean {
    return pendingRef.current[chatId] === request;
  }

  function clearPending(chatId: string, request: PendingRequest) {
    if (isCurrentRequest(chatId, request)) delete pendingRef.current[chatId];
  }

  function clearDraftPoint(chatId: string) {
    setDraftPoints((current) => {
      if (!(chatId in current)) return current;
      const points = { ...current };
      delete points[chatId];
      return points;
    });
  }

  async function refreshDetail(chatId: string, generation: number): Promise<ChatDetail | null> {
    const refreshed = await api.getChat(chatId);
    if (!isCurrentAccount(generation)) return null;
    setDetails((current) => detailIsStale(current[chatId], refreshed)
      ? current : { ...current, [chatId]: refreshed });
    return refreshed;
  }

  async function refreshChats(generation: number) {
    const list = await api.listChats();
    if (isCurrentAccount(generation)) setChats((current) => mergeChatList(current, list));
  }

  function showCompletedRun(chatId: string, runForDetail: (detail: ChatDetail) => ChatRun,
    messageCount?: number, expectedHistoryVersion?: number) {
    setDetails((current) => {
      const summary = chats.find((chat) => chat.id === chatId);
      const base = current[chatId] ?? (summary ? { ...summary, messages: [], runs: [] } : null);
      if (!base || (expectedHistoryVersion !== undefined && historyVersion(base) !== expectedHistoryVersion)) {
        return current;
      }
      return { ...current, [chatId]: mergeCompletedRun(base, runForDetail(base), messageCount) };
    });
  }

  async function loadRecoveredRun(chatId: string, request: PendingRequest) {
    const generation = accountGenerationRef.current;
    try {
      const refreshed = await api.getChat(chatId);
      if (!isCurrentAccount(generation) || !isCurrentRequest(chatId, request)) return;
      setDetails((current) => detailIsStale(current[chatId], refreshed)
        ? current : { ...current, [chatId]: refreshed });
      const found = request.runId
        ? refreshed.runs.find((run) => run.id === request.runId)
        : refreshed.runs.find((run) => run.idempotency_key === request.key);
      const runId = request.runId ?? found?.id ?? null;
      if (!runId) {
        updateLive(chatId, (previous) => ({ ...previous, phase: 'interrupted', canRetry: true,
          message: 'Запуск ещё не виден в истории. Повторная отправка использует тот же ключ запроса.' }));
        return;
      }
      request.runId = runId;
      const run = await api.getRun(chatId, runId);
      if (!isCurrentAccount(generation) || !isCurrentRequest(chatId, request)) return;
      if (!run || run.id !== runId) throw new Error('Сохранённый запуск не удалось подтвердить.');
      if (request.replacement) clearDraftPoint(chatId);
      if (run.status === 'completed') showCompletedRun(chatId, () => run, request.messageCount, request.historyVersion);
      else setDetails((current) => {
        const base = current[chatId] ?? refreshed;
        if (historyVersion(base) !== request.historyVersion) return current;
        return { ...current, [chatId]: mergeRun(base, run) };
      });
      if (run.status === 'completed' || run.status === 'failed' || run.status === 'cancelled') {
        setLives((current) => ({ ...current, [chatId]: undefined }));
        clearPending(chatId, request);
        if (run.status === 'completed') {
          try {
            await refreshDetail(chatId, generation);
          } catch (cause) {
            showAccountError(cause, generation, 'Не удалось обновить историю диалога.');
          }
        }
      } else {
        updateLive(chatId, (previous) => ({ ...previous, phase: 'interrupted', runId,
          canRetry: false, message: statusMessage(run.status) }));
      }
    } catch (cause) {
      if (!isCurrentAccount(generation) || !isCurrentRequest(chatId, request)) return;
      if (httpError(cause) && cause.status === 401) {
        clearAccount(cause.message);
        return;
      }
      if (httpError(cause) && cause.status === 404) {
        clearPending(chatId, request);
        setLives((current) => ({ ...current, [chatId]: undefined }));
        setError(cause.message);
        void refreshDetail(chatId, generation).catch(() => undefined);
        return;
      }
      updateLive(chatId, (previous) => ({ ...previous, phase: 'interrupted',
        canRetry: !request.runId,
        message: cause instanceof Error ? cause.message : 'Проверка статуса не удалась.' }));
    }
  }

  function handleEvent(chatId: string, request: PendingRequest, event: WorkflowEvent) {
    if (!isCurrentRequest(chatId, request)) return;
    request.runId = event.run_id;
    if (event.kind === 'started') {
      updateLive(chatId, (previous) => ({ ...previous, runId: event.run_id,
        point: event.point, serverAccepted: true }));
    } else if (event.kind === 'source_status') {
      const status: SourceStatus = {
        name: event.name, source: event.source, available: event.available,
        partial: event.partial, reason: event.reason,
      };
      updateLive(chatId, (previous) => ({ ...previous,
        statuses: [...previous.statuses.filter((item) => item.name !== status.name), status],
      }));
    } else if (event.kind === 'run_error') {
      updateLive(chatId, (previous) => ({ ...previous, phase: 'interrupted', runId: event.run_id,
        canRetry: true, message: 'Запрос завершился с ошибкой. Проверьте статус или повторите запрос.' }));
    }
  }

  async function sendQuestion(chatId: string, text: string, point: Point | null, key = requestKey(),
    replacement?: Replacement) {
    if (!session || controllersRef.current.has(chatId) || rollingBackRef.current.has(chatId)) return;
    const generation = accountGenerationRef.current;
    const csrf = session.csrf_token;
    const pending = pendingRef.current[chatId];
    if (pending && (pending.key !== key || pending.question !== text ||
      pending.point?.lat !== point?.lat || pending.point?.lon !== point?.lon)) return;
    if (details[chatId]?.runs.some((run) => run.status === 'pending' || run.status === 'running')) return;
    const expectedVersion = replacement ? replacement.historyVersion + 1 : historyVersion(details[chatId]);
    const request: PendingRequest = { question: text, point, key, runId: null, completed: false, replacement,
      historyVersion: expectedVersion, messageCount: replacement ? 0 : details[chatId]?.messages.length ?? 0 };
    pendingRef.current[chatId] = request;
    const controller = new AbortController();
    controllersRef.current.set(chatId, controller);
    setError(null);
    setSendingChats((current) => [...current.filter((id) => id !== chatId), chatId]);
    setLives((current) => ({ ...current, [chatId]: {
      question: text, point, runId: null, serverAccepted: false, phase: 'running', statuses: [],
      message: null, canRetry: false, replacementMessageId: replacement?.messageId,
    } }));
    let responsePoint = point;
    try {
      const terminal = await api.sendMessage(
        chatId, text, point, csrf, key,
        (event) => {
          handleEvent(chatId, request, event);
          if (event.kind !== 'started' || !isCurrentRequest(chatId, request)) return;
          responsePoint = event.point;
          if (replacement && event.history_version === expectedVersion) {
            clearDraftPoint(chatId);
            void refreshDetail(chatId, generation).catch(() => undefined);
          }
        }, controller.signal, ...(replacement ? [replacement] as const : []),
      );
      if (!isCurrentAccount(generation) || !isCurrentRequest(chatId, request)) return;
      if (terminal.kind === 'completed') {
        request.runId = terminal.run_id;
        if (terminal.result) {
          request.completed = true;
          showCompletedRun(chatId, (base) => {
            const shown = base.runs.find((run) => run.id === terminal.run_id);
            const timestamp = shown?.updated_at ?? base.updated_at;
            return {
              id: terminal.run_id, chat_id: chatId, question: text, point: responsePoint,
              idempotency_key: key, status: 'completed',
              result_snapshot: { result: terminal.result },
              created_at: shown?.created_at ?? timestamp, updated_at: timestamp, finished_at: timestamp,
            };
          }, request.messageCount, expectedVersion);
        }
        const refreshed = await refreshDetail(chatId, generation);
        if (!refreshed || !isCurrentRequest(chatId, request)) return;
        if (!refreshed.runs.some((run) => run.id === terminal.run_id)) {
          request.runId = terminal.run_id;
          await loadRecoveredRun(chatId, request);
        }
        if (!isCurrentAccount(generation) || !isCurrentRequest(chatId, request)) return;
        setLives((current) => ({ ...current, [chatId]: undefined }));
        clearPending(chatId, request);
        await refreshChats(generation);
      } else {
        const refreshed = await refreshDetail(chatId, generation);
        if (!refreshed || !isCurrentRequest(chatId, request)) return;
        const saved = refreshed.runs.find((run) => run.id === terminal.run_id);
        if (saved && (saved.status === 'failed' || saved.status === 'cancelled')) {
          setLives((current) => ({ ...current, [chatId]: undefined }));
          clearPending(chatId, request);
        } else {
          request.runId = terminal.run_id;
          await loadRecoveredRun(chatId, request);
        }
      }
    } catch (cause) {
      if (!isCurrentAccount(generation) || !isCurrentRequest(chatId, request)) return;
      if (httpError(cause) && cause.status === 401) {
        clearAccount(cause.message);
        return;
      }
      if (request.completed) {
        setError(cause instanceof Error ? cause.message : 'Не удалось обновить историю диалога.');
        setLives((current) => ({ ...current, [chatId]: undefined }));
        clearPending(chatId, request);
        return;
      }
      if (httpError(cause) && cause.status >= 500) {
        updateLive(chatId, (previous) => ({ ...previous, phase: 'recovering',
          message: 'Сервер временно недоступен. Проверяем, сохранился ли результат.' }));
        await loadRecoveredRun(chatId, request);
        return;
      }
      if (httpError(cause)) {
        setError(cause.message);
        if (!replacement) {
          setDraftQuestions((current) => current[chatId]?.trim() ? current : { ...current, [chatId]: text });
        }
        setLives((current) => ({ ...current, [chatId]: undefined }));
        clearPending(chatId, request);
        if (cause.status === 409 || (replacement && cause.status === 404)) {
          void refreshDetail(chatId, generation).catch(() => undefined);
        }
      } else {
        request.runId = interruptedRunId(cause) ?? request.runId;
        updateLive(chatId, (previous) => ({ ...previous, phase: 'recovering',
          message: 'Связь прервалась. Проверяем, сохранился ли результат.' }));
        await loadRecoveredRun(chatId, request);
      }
    } finally {
      if (isCurrentAccount(generation) && controllersRef.current.get(chatId) === controller) {
        controllersRef.current.delete(chatId);
        setSendingChats((current) => current.filter((id) => id !== chatId));
      }
    }
  }

  async function handleLogin(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!email.trim() || !password) return;
    if (authMode === 'register' && password !== confirmPassword) {
      setError('Пароли не совпадают.');
      return;
    }
    let generation = accountGenerationRef.current;
    setBusy(true);
    setError(null);
    try {
      const signedIn = authMode === 'register'
        ? await api.signUp(email.trim(), password)
        : await api.signIn(email.trim(), password);
      if (!isCurrentAccount(generation)) return;
      generation = ++accountGenerationRef.current;
      setSession(signedIn);
      setPassword('');
      setConfirmPassword('');
      const list = await api.listChats();
      if (!isCurrentAccount(generation)) return;
      setChats((current) => mergeChatList(current, list));
      if (list.length > 0) {
        setSelectedChatId((current) => current ?? list[0].id);
        await refreshDetail(list[0].id, generation);
      }
    } catch (cause) {
      showAccountError(cause, generation, authMode === 'register' ? 'Не удалось зарегистрироваться.' : 'Не удалось войти.');
    } finally {
      if (isCurrentAccount(generation)) setBusy(false);
    }
  }

  async function handleLogout() {
    if (!session) return;
    const csrf = session.csrf_token;
    const generation = accountGenerationRef.current;
    setBusy(true);
    setError(null);
    try {
      await api.signOut(csrf);
      if (isCurrentAccount(generation)) clearAccount();
    } catch (cause) {
      if (!isCurrentAccount(generation)) return;
      if (httpError(cause) && cause.status === 401) clearAccount();
      else {
        setSidebarOpen(false);
        setError(cause instanceof Error ? cause.message : 'Не удалось выйти.');
      }
    } finally {
      if (isCurrentAccount(generation)) setBusy(false);
    }
  }

  async function handleCreateChat() {
    if (!session) return;
    const generation = accountGenerationRef.current;
    setBusy(true);
    setError(null);
    try {
      const created = await api.createChat(session.csrf_token);
      if (!isCurrentAccount(generation)) return;
      setChats((current) => [created, ...current]);
      setSelectedChatId(created.id);
      setWorkspaceView('chats');
      setSidebarOpen(false);
      await refreshDetail(created.id, generation);
    } catch (cause) {
      if (isCurrentAccount(generation)) setSidebarOpen(false);
      showAccountError(cause, generation, 'Не удалось создать диалог.');
    } finally {
      if (isCurrentAccount(generation)) setBusy(false);
    }
  }

  async function handleSelectChat(chatId: string) {
    const generation = accountGenerationRef.current;
    setSelectedChatId(chatId);
    setWorkspaceView('chats');
    setSidebarOpen(false);
    setError(null);
    try {
      await refreshDetail(chatId, generation);
    } catch (cause) {
      showAccountError(cause, generation, 'Не удалось открыть диалог.');
    }
  }

  function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selectedChatId || composerBlocked || rollingBackRef.current.has(selectedChatId)) return;
    const text = question.trim();
    if (!text) {
      setError('Введите сообщение.');
      return;
    }
    setDraftQuestions((current) => ({ ...current, [selectedChatId]: '' }));
    void sendQuestion(selectedChatId, text, selectedPoint);
  }

  function handleRetry(run: ChatRun) {
    void sendQuestion(run.chat_id, run.question, run.point);
  }

  async function handleMessageAction(messageId: string, action: MessageAction) {
    if (!session || !selectedChatId || !detail || composerBlocked) return;
    const chatId = selectedChatId;
    if (controllersRef.current.has(chatId) || rollingBackRef.current.has(chatId) || pendingRef.current[chatId]) return;
    const target = detail.messages.find((message) => message.id === messageId && message.role === 'user');
    if (!target) return;
    const version = historyVersion(detail);
    if (action.kind !== 'rollback') {
      const text = action.kind === 'edit' ? action.text.trim() : target.text;
      if (text) await sendQuestion(chatId, text, null, requestKey(), {
        messageId, historyVersion: version, expectedUpdatedAt: detail.updated_at,
      });
      return;
    }

    const generation = accountGenerationRef.current;
    rollingBackRef.current.add(chatId);
    setSendingChats((current) => [...current, chatId]);
    setError(null);
    try {
      const rolledBack = await api.rollbackChat(chatId, messageId, version, session.csrf_token, detail.updated_at);
      if (!isCurrentAccount(generation)) return;
      setDetails((current) => detailIsStale(current[chatId], rolledBack)
        ? current : { ...current, [chatId]: rolledBack });
      clearDraftPoint(chatId);
      setLives((current) => ({ ...current, [chatId]: undefined }));
      void refreshChats(generation).catch(() => undefined);
    } catch (cause) {
      showAccountError(cause, generation, 'Не удалось откатить диалог.');
      if (isCurrentAccount(generation)) void refreshDetail(chatId, generation).catch(() => undefined);
    } finally {
      if (isCurrentAccount(generation)) {
        rollingBackRef.current.delete(chatId);
        setSendingChats((current) => current.filter((id) => id !== chatId));
      }
    }
  }

  function showEconomics(cropId?: string) {
    if (cropId !== undefined) setEconomicsCropId(cropId);
    setEconomicsOpened(true);
    setWorkspaceView('economics');
  }

  async function handleCheckStatus(run: ChatRun) {
    const generation = accountGenerationRef.current;
    const version = historyVersion(details[run.chat_id]);
    try {
      const fresh = await api.getRun(run.chat_id, run.id);
      if (!isCurrentAccount(generation)) return;
      if (fresh.status === 'completed') showCompletedRun(run.chat_id, () => fresh, undefined, version);
      else setDetails((current) => {
        const base = current[run.chat_id];
        return base && historyVersion(base) === version
          ? { ...current, [run.chat_id]: mergeRun(base, fresh) } : current;
      });
      if (fresh.status === 'completed' || fresh.status === 'failed' || fresh.status === 'cancelled') {
        const pending = pendingRef.current[run.chat_id];
        if (pending && (pending.runId === fresh.id ||
          (fresh.idempotency_key !== null && pending.key === fresh.idempotency_key))) {
          clearPending(run.chat_id, pending);
          setLives((current) => ({ ...current, [run.chat_id]: undefined }));
        }
      }
      if (fresh.status === 'completed') {
        const refreshed = await refreshDetail(run.chat_id, generation);
        if (!refreshed) return;
        setDetails((current) => {
          const base = current[run.chat_id] ?? refreshed;
          return historyVersion(base) === version ? { ...current, [run.chat_id]: mergeRun(base, fresh) } : current;
        });
      }
    } catch (cause) {
      showAccountError(cause, generation, 'Не удалось проверить статус.');
      if (httpError(cause) && cause.status === 404 && isCurrentAccount(generation)) {
        void refreshDetail(run.chat_id, generation).catch(() => undefined);
      }
    }
  }

  if (session === undefined) {
    return <main className="app-loading" role="status">Проверяем вход…</main>;
  }

  if (!session) {
    return <main className="app-auth">
      <div className="app-auth__intro">
        <div className="app-brand"><span className="app-brand__mark"><img src="/harvest-mark.svg" alt="" /></span><span className="app-brand__name">Агросоветник<small>Цифровой помощник агрария</small></span></div>
        <p className="app-auth__eyebrow"><span /> Ростовская область · климат · почва</p>
        <h1>Уверенные решения для вашего поля<span>.</span></h1>
        <p>Выберите участок, сравните культуры и задайте советнику уточняющий вопрос.</p>
        <div className="app-auth__features" aria-label="Возможности советника"><span>Климат</span><span>Почва</span><span>Культуры</span></div>
      </div>
      <form className="app-auth__form" onSubmit={(event) => void handleLogin(event)}>
        <div className="app-auth__form-mark"><img src="/harvest-mark.svg" alt="" /></div>
        <div className="app-auth__tabs" role="group" aria-label="Доступ к аккаунту">
          <button type="button" className={authMode === 'login' ? 'is-active' : ''} onClick={() => { setAuthMode('login'); setError(null); }}>Вход</button>
          <button type="button" className={authMode === 'register' ? 'is-active' : ''} onClick={() => { setAuthMode('register'); setError(null); }}>Регистрация</button>
        </div>
        <h2>{authMode === 'register' ? 'Создать аккаунт' : 'Добро пожаловать'}</h2>
        <p>{authMode === 'register' ? 'Укажите почту и придумайте пароль.' : 'Войдите, чтобы продолжить работу с участками и диалогами.'}</p>
        <label>Почта<input type="email" autoComplete="email" value={email} onChange={(event) => setEmail(event.target.value)} required maxLength={254} /></label>
        <label>Пароль<input type="password" autoComplete={authMode === 'register' ? 'new-password' : 'current-password'} value={password} onChange={(event) => setPassword(event.target.value)} required minLength={authMode === 'register' ? 8 : 1} /></label>
        {authMode === 'register' && <label>Повторите пароль<input type="password" autoComplete="new-password" value={confirmPassword} onChange={(event) => setConfirmPassword(event.target.value)} required minLength={8} /></label>}
        {error && <p className="app-error" role="alert">{error}</p>}
        <button type="submit" disabled={busy}>{authMode === 'register' ? 'Зарегистрироваться' : 'Войти'} <span aria-hidden="true">↗</span></button>
      </form>
    </main>;
  }

  const selectedChatIndex = chats.findIndex((chat) => chat.id === selectedChatId);
  const selectedChatNumber = selectedChatIndex >= 0 ? chats.length - selectedChatIndex : null;
  const showChats = workspaceView === 'chats';
  const showCalculator = workspaceView === 'economics';
  const chatTitle = selectedChatNumber ? `Диалог ${selectedChatNumber}` : 'Ваши диалоги';
  const workspaceTitle = showCalculator ? 'Калькулятор' : chatTitle;

  return <div className="app-shell">
    {sidebarOpen && <button className="app-sidebar-backdrop" type="button" aria-label="Закрыть меню" onClick={() => setSidebarOpen(false)} />}
    <aside id="app-sidebar" className={`app-sidebar${sidebarOpen ? ' is-open' : ''}`} aria-label="Диалоги">
      <div className="app-sidebar__brand">
        <div className="app-brand"><span className="app-brand__mark"><img src="/harvest-mark.svg" alt="" /></span><span className="app-brand__name">Агросоветник<small>Цифровой помощник агрария</small></span></div>
        <button ref={sidebarCloseRef} className="app-sidebar__close" type="button" aria-label="Закрыть меню" onClick={() => setSidebarOpen(false)}>×</button>
      </div>
      <div className="app-sidebar__top">
        <button className="app-new-chat" type="button" aria-label="Новый диалог" onClick={() => void handleCreateChat()} disabled={busy}><span aria-hidden="true">＋</span> Новый диалог</button>
        <div className="app-sidebar__heading"><h2>История диалогов</h2><span>{chats.length}</span></div>
      </div>
      {chats.length === 0 ? <p className="app-sidebar__empty">Здесь появятся ваши диалоги. Создайте первый, чтобы начать.</p> :
        <nav className="app-chat-list" aria-label="История диалогов"><ul>{chats.map((chat, index) => <li key={chat.id}>
          <button type="button" className={chat.id === selectedChatId ? 'is-selected' : ''}
            onClick={() => void handleSelectChat(chat.id)} aria-current={chat.id === selectedChatId ? 'page' : undefined}>
            <span className="app-chat-list__icon" aria-hidden="true">◫</span>
            <span className="app-chat-list__body"><strong>Диалог {chats.length - index}</strong><small>{chat.point ? `${chat.point.lat.toFixed(3)}, ${chat.point.lon.toFixed(3)}` : 'Участок не выбран'}</small></span>
            <time dateTime={chat.updated_at}>{chatDateFormatter.format(new Date(chat.updated_at))}</time>
          </button>
        </li>)}</ul></nav>}
      <div className="app-sidebar__footer">
        <span className="app-sidebar__avatar" aria-hidden="true">{session.username.slice(0, 1).toUpperCase()}</span>
        <span className="app-sidebar__username">{session.username}<small>Ваш аккаунт</small></span>
        <button type="button" aria-label="Выйти" title="Выйти" onClick={() => void handleLogout()} disabled={busy}>↗</button>
      </div>
    </aside>
    <main className="app-workspace" inert={sidebarOpen}>
      <header className="app-header">
        <div className="app-header__title">
          <button ref={menuButtonRef} className="app-menu-button" type="button" aria-label="Открыть меню" aria-controls="app-sidebar" aria-expanded={sidebarOpen} onClick={() => setSidebarOpen(true)}>☰</button>
          <div><p>АГРОСОВЕТНИК / РАБОЧЕЕ ПРОСТРАНСТВО</p><h1>{workspaceTitle}</h1></div>
        </div>
        <div className="app-header__actions">
          <nav className="app-view-nav" aria-label="Разделы рабочего пространства">
            <button type="button" aria-pressed={showChats} onClick={() => setWorkspaceView('chats')}>Диалоги</button>
            <button type="button" aria-pressed={showCalculator} onClick={() => showEconomics()}>Экономика</button>
          </nav>
          {showChats && (selectedChatId ? <a className="app-header__location" href="#app-map" aria-label={selectedPoint ? `Перейти к карте участка: ${selectedPoint.lat.toFixed(3)}, ${selectedPoint.lon.toFixed(3)}` : 'Выбрать участок на карте'}><span aria-hidden="true">◎</span> {selectedPoint ? `${selectedPoint.lat.toFixed(3)}, ${selectedPoint.lon.toFixed(3)}` : 'Выбрать участок'}</a> : <span className="app-header__location"><span aria-hidden="true">◎</span> Создайте диалог</span>)}
        </div>
      </header>
      <div className="app-workspace__views">
        {error && <p className="app-error" role="alert">{error}</p>}
      <div className="app-workspace__body" inert={!showChats} aria-hidden={!showChats || undefined}>
        {selectedChatId ? <>
          <section className="app-conversation-section" aria-label="Чат с советником">
            <Chat key={session.id} detail={detail} live={live} busy={isSending} retryBlocked={composerBlocked} demoDescription={demoDescription} onRetry={handleRetry} onCheckStatus={(run) => void handleCheckStatus(run)} onEconomics={showEconomics}
              onMessageAction={(messageId, action) => void handleMessageAction(messageId, action)}
              onSuggestionSelect={(suggestion) => {
                setDraftQuestions((current) => ({ ...current, [selectedChatId]: suggestion }));
                composerRef.current?.focus();
              }}
              onCheckLiveStatus={() => {
                const request = pendingRef.current[selectedChatId];
                if (request) void loadRecoveredRun(selectedChatId, request);
              }}
              onRetryLive={() => {
                const request = pendingRef.current[selectedChatId];
                if (request) void sendQuestion(selectedChatId, request.question, request.point, request.key, request.replacement);
              }} />
            <form className="app-composer" onSubmit={handleSubmit}>
              <label htmlFor="advisor-question">Вопрос</label>
              <div className="app-composer__input-row"><textarea ref={composerRef} id="advisor-question" maxLength={4000} rows={2} value={question}
                  onChange={(event) => setDraftQuestions((current) => ({ ...current, [selectedChatId]: event.target.value }))}
                  onKeyDown={(event) => {
                    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                      event.preventDefault();
                      event.currentTarget.form?.requestSubmit();
                    }
                  }}
                  placeholder="Спросите о посевах, почве или погоде…" disabled={composerBlocked} />
                <button type="submit" aria-label="Отправить" title="Отправить" disabled={composerBlocked}><span aria-hidden="true">↑</span></button></div>
              <div className="app-composer__hint"><span>{selectedPoint ? 'Ответы основаны на данных об участке' : 'Выберите участок для персонального анализа'}</span><span>Enter — отправить · Shift+Enter — новая строка</span></div>
            </form>
          </section>
          <section className="app-map-section" id="app-map" aria-label="Участок" ref={mapSectionRef} tabIndex={-1}>
            <div className="app-section-title"><div><span className="app-eyebrow">КОНТЕКСТ ДИАЛОГА</span><h2>Ваш участок</h2></div><span className="app-section-title__aside">Ростовская область</span></div>
            <MapPicker chatId={selectedChatId} point={selectedPoint} onChange={(point) => setDraftPoints((current) => ({ ...current, [selectedChatId]: point }))} disabled={composerBlocked} />
            <div className="app-map-tip"><span aria-hidden="true">✦</span><strong>{selectedPoint ? 'Участок выбран' : 'Выберите точку на карте'}</strong><p>{selectedPoint ? 'Советник учтёт расположение участка в следующем ответе.' : 'Укажите местоположение, чтобы получить рекомендации с учётом климата и почвы.'}</p></div>
          </section>
        </> : <section className="app-conversation-section" aria-label="Чат с советником"><Chat detail={null} onRetry={handleRetry} onCheckStatus={(run) => void handleCheckStatus(run)} /></section>}
      </div>
      {economicsOpened && <EconomicCalculator key={session.id} active={showCalculator} cropId={economicsCropId}
        onCropChange={setEconomicsCropId} point={selectedPoint} onChoosePoint={selectedChatId ? () => {
          setWorkspaceView('chats');
          requestAnimationFrame(() => mapSectionRef.current?.focus());
        } : undefined} />}
      </div>
    </main>
  </div>;
}
