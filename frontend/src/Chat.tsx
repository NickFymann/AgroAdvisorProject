import { useId, useLayoutEffect, useRef, useState } from 'react';
import CropCards, { selectedCropIds, useCropDirectory } from './CropCards';
import Results from './Results';
import { readableSavedText, sourceReasonText } from './sourceReason';
import type { ChatDetail, ChatRun, DemoDescription, Point, SourceStatus } from './types';
import './Chat.css';

export type LiveProgress = {
  question: string;
  point: Point | null;
  runId: string | null;
  serverAccepted: boolean;
  phase: 'running' | 'recovering' | 'interrupted';
  statuses: SourceStatus[];
  message: string | null;
  canRetry?: boolean;
  replacementMessageId?: string;
};

export type MessageAction = { kind: 'regenerate' } | { kind: 'rollback' } | { kind: 'edit'; text: string };

export type ChatProps = {
  detail: ChatDetail | null;
  onRetry: (run: ChatRun) => void;
  onCheckStatus: (run: ChatRun) => void;
  live?: LiveProgress | null;
  onCheckLiveStatus?: () => void;
  onRetryLive?: () => void;
  busy?: boolean;
  retryBlocked?: boolean;
  demoDescription?: DemoDescription;
  onSuggestionSelect?: (suggestion: string) => void;
  onEconomics?: (cropId: string) => void;
  onMessageAction?: (messageId: string, action: MessageAction) => void;
  messageActionsBlocked?: boolean;
};

const sourceNames: Record<string, string> = {
  climate: 'Климат NASA POWER',
  forecast: 'Прогноз Open-Meteo',
  soil: 'Почва SoilGrids',
  crop_search: 'Поиск по культурам',
  model: 'Пояснение модели',
};

function pointText(point: Point): string {
  return `${point.lat.toFixed(4)}, ${point.lon.toFixed(4)}`;
}

function runStatus(status: ChatRun['status']): string {
  return ({ pending: 'Ожидает', running: 'Выполняется', completed: 'Готово',
    failed: 'Ошибка', cancelled: 'Прервано' })[status];
}

function matchMessageRuns(detail: ChatDetail | null) {
  const runs = detail?.runs.filter(run => run.status === 'completed') ?? [];
  const messages = detail?.messages ?? [];
  const byId = new Map(runs.map(run => [run.id, run]));
  const linked = new Set(messages.filter(message => message.role === 'assistant').map(message => message.run_id));
  // Early histories lack run IDs. Match each untagged reply to a single saved answer in chronological order.
  const unmatched = runs.filter(run => !linked.has(run.id)).reverse();
  return messages.map((message, index) => {
    if (message.role !== 'assistant') return undefined;
    if (message.run_id) return byId.get(message.run_id);
    const previous = messages[index - 1];
    const match = unmatched.findIndex(run => run.result_snapshot?.result.answer === message.text &&
      (previous?.role !== 'user' || previous.text === run.question));
    return match < 0 ? undefined : unmatched.splice(match, 1)[0];
  });
}

const suggestions = [
  { title: 'Подобрать культуры', text: 'Что лучше посеять на моём участке?' },
  { title: 'Оценить условия', text: 'Расскажи о климате и почве на моём участке.' },
  { title: 'Уточнить уход', text: 'Как ухаживать за посевами в этом сезоне?' },
];

const MAX_MESSAGE_LENGTH = 4000;

const messageActions = [
  { kind: 'regenerate', label: 'Перегенерировать ответ', path: 'M20 5v5h-5 M4.9 9a7.5 7.5 0 0 1 12.4-3l2.7 4 M4 19v-5h5 M19.1 15a7.5 7.5 0 0 1-12.4 3L4 14' },
  { kind: 'rollback', label: 'Откатиться к сообщению', path: 'm9 6-5 5 5 5 M4 11h10a5 5 0 0 1 5 5v2' },
  { kind: 'edit', label: 'Редактировать', path: 'm14.5 6.5 3 3 M4 20l4-.8L20 7.2a1.4 1.4 0 0 0 0-2l-1.2-1.2a1.4 1.4 0 0 0-2 0L4.8 16Z' },
] as const;

function UserMessage({ text, panel, onPanelChange, disabled, onAction }: {
  text: string;
  panel: MessageAction['kind'] | null;
  onPanelChange: (panel: MessageAction['kind'] | null) => void;
  disabled: boolean;
  onAction: (action: MessageAction) => void;
}) {
  const [draft, setDraft] = useState(text);
  const trigger = useRef<HTMLButtonElement>(null);
  const editor = useRef<HTMLTextAreaElement>(null);
  const cancel = useRef<HTMLButtonElement>(null);
  const panelId = useId();
  const changedText = draft.trim();
  const editValid = Boolean(changedText) && changedText !== text && changedText.length <= MAX_MESSAGE_LENGTH;

  useLayoutEffect(() => {
    if (panel === 'edit') editor.current?.focus();
    else if (panel) cancel.current?.focus();
  }, [panel]);

  function closePanel() {
    onPanelChange(null);
    trigger.current?.focus();
  }

  function apply(action: MessageAction) {
    if (disabled) return;
    if (action.kind !== 'edit') closePanel();
    onAction(action);
  }

  return <div onKeyDown={(event) => {
    if (panel && event.key === 'Escape') {
      event.stopPropagation();
      closePanel();
    }
  }}>
    <div className="message-user__bubble">
      <span className="message-role">Вы</span>
      <p>{text}</p>
    </div>
    <div className="message-action-bar" role="group" aria-label="Действия с сообщением">
      {messageActions.map(({ kind, label, path }) => <button key={kind} type="button" className="message-action-trigger"
        disabled={disabled} aria-label={label} title={label} aria-expanded={panel === kind}
        aria-controls={panel === kind ? panelId : undefined} onClick={(event) => {
          if (panel === kind) {
            closePanel();
            return;
          }
          trigger.current = event.currentTarget;
          if (kind === 'edit') setDraft(text);
          onPanelChange(kind);
        }}>
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75"
          strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={path} /></svg>
      </button>)}
    </div>
    {panel && <div id={panelId} className="message-action-panel">
      {panel === 'edit' && <form className="message-edit" onSubmit={(event) => {
        event.preventDefault();
        if (editValid) apply({ kind: 'edit', text: changedText });
      }}>
        <label htmlFor={`${panelId}-text`}>Текст сообщения</label>
        <textarea id={`${panelId}-text`} ref={editor} value={draft} rows={4} maxLength={MAX_MESSAGE_LENGTH} disabled={disabled}
          aria-describedby={`${panelId}-note`} onChange={(event) => setDraft(event.target.value)} />
        <p id={`${panelId}-note`}>Сообщения после этого будут удалены. Советник ответит на изменённый текст.</p>
        <div className="message-action-buttons">
          <button type="button" className="secondary-button" onClick={closePanel}>Отмена</button>
          <button type="submit" className="message-action-primary" disabled={disabled || !editValid}>Сохранить и отправить</button>
        </div>
      </form>}
      {(panel === 'rollback' || panel === 'regenerate') && <>
        <p id={`${panelId}-note`} role="status">{panel === 'rollback'
          ? 'Выбранное сообщение останется. Всё после него будет удалено.'
          : 'Всё после этого сообщения будет удалено. Советник ответит заново.'}</p>
        <div className="message-action-buttons">
          <button ref={cancel} type="button" className="secondary-button" onClick={closePanel}>Отмена</button>
          <button type="button" className="message-action-primary" disabled={disabled}
            aria-describedby={`${panelId}-note`} onClick={() => apply({ kind: panel })}>
            {panel === 'rollback' ? 'Подтвердить откат' : 'Подтвердить перегенерацию'}
          </button>
        </div>
      </>}
    </div>}
  </div>;
}

export default function Chat({
  detail, onRetry, onCheckStatus, live: progress, onCheckLiveStatus, onRetryLive,
  busy = false, retryBlocked = false, demoDescription, onSuggestionSelect, onEconomics,
  onMessageAction, messageActionsBlocked = false,
}: ChatProps) {
  const [openAction, setOpenAction] = useState<{ messageId: string; kind: MessageAction['kind'] } | null>(null);
  const scrollRef = useRef<HTMLElement>(null);
  const latestMessageRef = useRef<HTMLLIElement>(null);
  const liveHeadingRef = useRef<HTMLDivElement>(null);
  const previousActivityRef = useRef({ chatId: null as string | null, messageCount: 0, liveKey: null as string | null });
  const archived = detail?.runs.filter(run => run.status !== 'completed' || run.result_snapshot?.result.kind !== 'conversation') ?? [];
  const messageRuns = matchMessageRuns(detail);
  const displayedRuns = new Set(messageRuns.filter(run => run !== undefined).map(run => run.id));
  const needsCrops = archived.some(run => run.status === 'completed' && selectedCropIds(run.result_snapshot?.result).length) ||
    Boolean(detail?.messages.some(message => message.role === 'assistant' && selectedCropIds(message).length));
  const directory = useCropDirectory(needsCrops);
  const chatId = detail?.id ?? null;
  const messageCount = detail?.messages.length ?? 0;
  const live = progress?.runId && displayedRuns.has(progress.runId) ? null : progress;
  const showPendingMessage = live && !detail?.messages.some(message =>
    message.role === 'user' && ((live.runId !== null && message.run_id === live.runId)
      || (live.replacementMessageId && message.id === live.replacementMessageId)));
  const liveKey = live ? `${live.phase}:${live.runId ?? ''}:${live.question}` : null;

  useLayoutEffect(() => {
    const previous = previousActivityRef.current;
    const chatChanged = previous.chatId !== chatId;
    const messagesChanged = previous.chatId === chatId && messageCount !== previous.messageCount;
    const liveChanged = liveKey !== previous.liveKey;
    previousActivityRef.current = { chatId, messageCount, liveKey };

    const panel = scrollRef.current;
    if (chatChanged) setOpenAction(null);
    if (!panel || (!chatChanged && !messagesChanged && !liveChanged)) return;
    if (chatChanged) panel.scrollTop = 0;
    const target = live ? liveHeadingRef.current : latestMessageRef.current;
    if (!target) return;
    const panelBounds = panel.getBoundingClientRect();
    const targetBounds = target.getBoundingClientRect();
    if (targetBounds.height > panelBounds.height - 24) {
      panel.scrollTop += targetBounds.top - panelBounds.top - 12;
    } else if (targetBounds.bottom > panelBounds.bottom) {
      panel.scrollTop += targetBounds.bottom - panelBounds.bottom + 12;
    } else if (targetBounds.top < panelBounds.top) {
      panel.scrollTop += targetBounds.top - panelBounds.top - 12;
    }
  }, [chatId, messageCount, liveKey]);

  if (!detail) {
    return <section ref={scrollRef} className="conversation empty-chat">
      <div className="empty-illustration" aria-hidden="true"><img src="/harvest-mark.svg" alt="" /></div>
      <h2>Начните диалог</h2>
      <p>Создайте диалог, чтобы написать агрономическому советнику.</p>
    </section>;
  }

  return <section ref={scrollRef} className="conversation" aria-label="Диалог и результаты">
    {(detail.messages.length > 0 || archived.length > 0 || live) && <div className="section-heading">
      <div><h2>Чат с советником</h2></div>
      <span className="section-count">{detail.messages.length} сообщений</span>
    </div>}
    {detail.messages.length > 0 ? <ol className="messages">
      {detail.messages.map((message, index) => {
        const messageId = message.id;
        const user = message.role === 'user';
        const hasActions = Boolean(user && messageId && onMessageAction);
        const panel = hasActions && openAction && openAction.messageId === messageId ? openAction.kind : null;
        return <li ref={index === detail.messages.length - 1 ? latestMessageRef : undefined}
          className={`message ${user ? 'message-user' : 'message-assistant'}${hasActions ? ' message-user--with-actions' : ''}${panel ? ' message-user--actions-open' : ''}`}
          key={`${chatId}:${messageId ?? `${index}-${message.role}`}`}>
          {user && messageId && onMessageAction ? <UserMessage
            text={message.text} panel={panel} disabled={busy || retryBlocked || messageActionsBlocked}
            onPanelChange={(kind) => setOpenAction(kind ? { messageId, kind } : null)}
            onAction={(action) => onMessageAction(messageId, action)} /> : <>
            <span className="message-role">{user ? 'Вы' : 'Советник'}
              {messageRuns[index]?.result_snapshot?.result.kind !== 'conversation' &&
                messageRuns[index]?.result_snapshot?.result.model?.available === false && ' · резервный ответ'}</span>
            <p>{user ? message.text : readableSavedText(message.text)}</p>
            {!user && <CropCards directory={directory} onEconomics={onEconomics}
              selection={messageRuns[index]?.result_snapshot?.result ?? message} />}
          </>}
        </li>;
      })}
    </ol> : !live && archived.length === 0 && <div className="chat-welcome">
      <div className="chat-welcome__mark" aria-hidden="true"><img src="/harvest-mark.svg" alt="" /></div>
      <span className="eyebrow">АГРОСОВЕТНИК</span>
      <h2>С чего начнём?</h2>
      <p>Спросите о культурах, погоде или условиях вашего участка. Советник поможет разобраться в данных и выбрать следующий шаг.</p>
      {onSuggestionSelect && <div className="chat-suggestions" aria-label="Примеры вопросов">
        {suggestions.map((suggestion) => <button key={suggestion.title} type="button" onClick={() => onSuggestionSelect(suggestion.text)}>
          <strong>{suggestion.title}</strong><span>{suggestion.text}</span><b aria-hidden="true">↗</b>
        </button>)}
      </div>}
    </div>}

    {showPendingMessage && live && <div className="message message-user pending-message"><span className="message-role">Вы</span><p>{live.question}</p></div>}
    {live && <section className={live.phase === 'running' && !live.statuses.length ? 'live-panel live-panel-brief' : 'live-panel'} aria-live="polite">
      {demoDescription?.enabled && <p className="live-demo">DEMO · сохранённые данные на {demoDescription.as_of.split('-').reverse().join('.')}</p>}
      <div ref={liveHeadingRef} className="live-heading"><span className="live-pulse" aria-hidden="true" />
        <div><strong>{live.phase === 'running' ? (live.statuses.length ? 'Проверяю данные участка' : 'Готовлю ответ…') : live.phase === 'recovering' ? 'Проверяем сохранённый результат' : 'Связь прервалась'}</strong>

          {live.serverAccepted && <small className="live-accepted">Сервер принял запрос</small>}</div></div>

      {live.statuses.length > 0 && <ul className="source-steps">
        {live.statuses.map((status) => {
          const complete = status.available && !status.partial;
          return <li key={status.name} className={complete ? 'step-done' : 'step-warning'}>
            <span className="step-mark" aria-hidden="true">{complete ? '✓' : '!'}</span>
            <div><strong>{sourceNames[status.name]}</strong><small>{complete ? 'Данные получены' : status.partial ? 'Получены частично' : 'Недоступно'}</small>
              {status.reason && <small className="step-reason">{sourceReasonText(status.reason)}</small>}</div>
          </li>;
        })}
      </ul>}
      {live.message && <p className="inline-alert">{live.message}</p>}
      {live.phase === 'interrupted' && onCheckLiveStatus && <button className="secondary-button" type="button" onClick={onCheckLiveStatus}>Проверить статус</button>}
      {live.phase === 'interrupted' && live.canRetry && onRetryLive && <button className="secondary-button" type="button" disabled={busy} onClick={onRetryLive}>Повторить</button>}
    </section>}

    {archived.length > 0 && <section className="saved-runs" aria-label="Сохранённые анализы">
      <div className="section-heading compact"><div><h3>Сохранённые анализы</h3></div>
        <span className="section-count">{archived.length}</span></div>
      {archived.map((run, index) => <details className="run-card" key={run.id} open={index === 0 && run.status !== 'completed'}>
        <summary><span className="run-summary-main"><strong>{run.question}</strong>{run.point && <small>Точка анализа: {pointText(run.point)}</small>}</span>
          <span className={`run-badge run-${run.status}`}>{runStatus(run.status)}</span></summary>
        <div className="run-body">
          {run.status === 'completed' && !displayedRuns.has(run.id) && <>
            {run.result_snapshot?.result.answer && <p className="run-answer">{readableSavedText(run.result_snapshot.result.answer)}</p>}
            <CropCards directory={directory} selection={run.result_snapshot?.result} onEconomics={onEconomics} />
          </>}
          {run.result_snapshot?.result.model?.available === false && <p className="run-note">Резервная сводка по данным участка.</p>}
          {run.result_snapshot?.result.forecast && <Results
            forecast={run.result_snapshot.result.forecast}
            demo={run.result_snapshot.result.demo}
            model={run.result_snapshot.result.model} />}
          {(run.status === 'failed' || run.status === 'cancelled') && <div className="run-actions">
            <span>Запрос не завершился. Можно выполнить его снова.</span>
            <button type="button" className="secondary-button" aria-label={`Повторить: ${run.question}`} disabled={busy || retryBlocked} onClick={() => onRetry(run)}>Повторить</button>
          </div>}
          {(run.status === 'pending' || run.status === 'running') && <div className="run-actions">
            <span>Результат ещё формируется.</span>
            <button type="button" className="secondary-button" onClick={() => onCheckStatus(run)}>Проверить статус</button>
          </div>}
        </div>
      </details>)}
    </section>}
  </section>;
}
