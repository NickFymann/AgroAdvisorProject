import { useEffect, useId, useRef, useState, type FormEvent } from 'react';
import { createPortal } from 'react-dom';

import {
  assessPlanting, completeFieldTask, createFieldNote, createFieldTask,
  generateWeeklyPlan, getPlanting, sendPlantingMessage, updatePlanting,
} from './api';
import {
  calendarDay, calendarError, calendarToday, cropLabel, formatDay, formatNoteDate,
  formatSowingMonth, mondayOf, useCalendarAction,
} from './calendarUtils';
import type {
  FieldMessage, FieldNote, FieldTask, Planting, PlantingAssessment, PlantingDetail, PlantingUpdate,
} from './fieldCalendarTypes';

const WEEKDAYS = ['Понедельник', 'Вторник', 'Среда', 'Четверг', 'Пятница', 'Суббота', 'Воскресенье'];
const ASSESSMENT_LABELS: Record<PlantingAssessment['status'], string> = {
  suitable: 'Участок подходит',
  limited: 'Участок подходит с ограничениями',
  unsuitable: 'Участок не подходит',
  insufficient: 'Недостаточно данных',
};

function PlantingSettings({ planting, csrf, onUpdate }: {
  planting: Planting;
  csrf: string;
  onUpdate: (planting: Planting) => void;
}) {
  const [planned, setPlanned] = useState(planting.planned_sowing_date ?? '');
  const [sown, setSown] = useState(planting.sown_date ?? '');
  const [stage, setStage] = useState(planting.stage ?? '');
  const action = useCalendarAction();
  const changes: PlantingUpdate = {};
  if ((planned || null) !== planting.planned_sowing_date) changes.planned_sowing_date = planned || null;
  if ((sown || null) !== planting.sown_date) changes.sown_date = sown || null;
  if ((stage.trim() || null) !== planting.stage) changes.stage = stage.trim() || null;
  const hasChanges = Object.keys(changes).length > 0;

  function save(finish: boolean) {
    const values = finish ? { ...changes, finished: true } : changes;
    void action.run(() => updatePlanting(planting.id, values, csrf), (updated) => {
      setPlanned(updated.planned_sowing_date ?? '');
      setSown(updated.sown_date ?? '');
      setStage(updated.stage ?? '');
      onUpdate(updated);
    });
  }

  return (
    <form className="field-calendar__inline-form" onSubmit={(event) => {
      event.preventDefault();
      if (!planting.finished && hasChanges) save(false);
    }}>
      <label className="field-calendar__input">
        <span>Плановая дата сева</span>
        <input type="date" value={planned} onChange={(event) => setPlanned(event.target.value)}
          readOnly={planting.finished} disabled={action.pending} />
      </label>
      <label className="field-calendar__input">
        <span>Фактическая дата сева</span>
        <input type="date" value={sown} onChange={(event) => setSown(event.target.value)}
          readOnly={planting.finished} disabled={action.pending} />
      </label>
      <label className="field-calendar__input">
        <span>Стадия роста</span>
        <input value={stage} onChange={(event) => setStage(event.target.value)} maxLength={120}
          placeholder="Например, всходы" readOnly={planting.finished} disabled={action.pending} />
      </label>
      {!planting.finished && <div className="field-calendar__form-actions">
        <button type="submit" className="field-calendar__button field-calendar__button--primary"
          disabled={!hasChanges || action.pending}>Сохранить данные</button>
        <button type="button" className="field-calendar__button" onClick={() => save(true)}
          disabled={action.pending}>Завершить посадку</button>
      </div>}
      {action.error && <p className="field-calendar__error" role="alert">{action.error}</p>}
    </form>
  );
}

function Assessment({ planting, csrf }: { planting: Planting; csrf: string }) {
  const [assessment, setAssessment] = useState<PlantingAssessment | null>(null);
  const action = useCalendarAction();

  if (planting.finished && !assessment && !action.pending) return null;

  return (
    <section className="field-calendar__assessment-section" aria-label="Пригодность поля для культуры">
      <header className="field-calendar__section-heading">
        <h3>Пригодность поля</h3>
        {!planting.finished && <button className="field-calendar__button" type="button" disabled={action.pending}
          onClick={() => void action.run(() => assessPlanting(planting.id, csrf), setAssessment)}>
          {action.pending ? 'Оцениваем участок…' : 'Оценить участок'}
        </button>}
      </header>
      {action.error && <p className="field-calendar__error" role="alert">{action.error}</p>}
      {assessment && (
        <div className="field-calendar__assessment" data-status={assessment.status} aria-live="polite">
          <strong>{ASSESSMENT_LABELS[assessment.status]}</strong>
          <p>{assessment.summary}</p>
          {assessment.sowing_month !== null && assessment.sowing_year !== null
            && <p>Ориентировочное начало сева — {formatSowingMonth(assessment.sowing_month, assessment.sowing_year)}.</p>}
        </div>
      )}
    </section>
  );
}

function WeekPlanner({ planting, initialTasks, initialPlannedWeeks, csrf }: {
  planting: Planting;
  initialTasks: FieldTask[];
  initialPlannedWeeks: string[];
  csrf: string;
}) {
  const today = calendarToday();
  const currentWeek = mondayOf(today);
  const [week, setWeek] = useState(currentWeek);
  const [tasks, setTasks] = useState(initialTasks);
  const [plannedWeeks, setPlannedWeeks] = useState(initialPlannedWeeks);
  const [planStates, setPlanStates] = useState<Record<string, { pending: boolean; error?: string }>>({});
  const [title, setTitle] = useState('');
  const [day, setDay] = useState(today);
  const [showTaskForm, setShowTaskForm] = useState(false);
  const taskFormId = useId();
  const taskButton = useRef<HTMLButtonElement>(null);
  const addAction = useCalendarAction();
  const completionAction = useCalendarAction();
  const endOfWeek = calendarDay(week, 6);
  const dueDate = day >= week && day <= endOfWeek ? day : week;
  const weekPlanned = plannedWeeks.includes(week);
  const planState = planStates[week];
  const scheduledDays = WEEKDAYS.map((weekday, index) => {
    const date = calendarDay(week, index);
    return {
      weekday,
      date,
      tasks: tasks.filter((task) => task.due_date === date),
      plannedSowing: planting.planned_sowing_date === date,
      actualSowing: planting.sown_date === date,
    };
  }).filter((entry) => entry.tasks.length || entry.plannedSowing || entry.actualSowing);

  function addTask(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!title.trim()) return;
    const form = event.currentTarget;
    void addAction.run(() => createFieldTask(planting.id, title.trim(), dueDate, csrf), (task) => {
      setTasks((current) => current.some((item) => item.id === task.id) ? current : [...current, task]);
      setTitle('');
      setShowTaskForm(false);
      if (form.contains(document.activeElement) || document.activeElement === document.body) {
        taskButton.current?.focus();
      }
    });
  }

  function toggleTask(task: FieldTask, completed: boolean) {
    void completionAction.run(() => completeFieldTask(planting.id, task.id, completed, csrf), (updated) => {
      setTasks((current) => current.map((item) => item.id === updated.id ? updated : item));
    });
  }

  async function planWeek(weekStart: string) {
    if (plannedWeeks.includes(weekStart) || planStates[weekStart]?.pending) return;
    setPlanStates((current) => ({ ...current, [weekStart]: { pending: true } }));
    try {
      const generated = await generateWeeklyPlan(planting.id, weekStart, csrf);
      setTasks((current) => {
        const existingIds = new Set(current.map((task) => task.id));
        return [...current, ...generated.filter((task) => !existingIds.has(task.id))];
      });
      setPlannedWeeks((current) => [...current, weekStart]);
      setPlanStates((current) => ({ ...current, [weekStart]: { pending: false } }));
    } catch (error) {
      setPlanStates((current) => ({ ...current, [weekStart]: { pending: false, error: calendarError(error) } }));
    }
  }

  return (
    <section className="field-calendar__card field-calendar__agenda" aria-label="План на неделю">
      <header className="field-calendar__section-heading">
        <h2>План на неделю</h2>
        {planting.finished && <span className="field-calendar__status">Посадка завершена</span>}
      </header>
      <div className="field-calendar__week-nav">
        <button type="button" className="field-calendar__button" aria-label="Предыдущая неделя"
          onClick={() => setWeek((current) => calendarDay(current, -7))}>‹</button>
        <strong aria-live="polite">
          {formatDay(week)}{week.slice(0, 4) !== endOfWeek.slice(0, 4) && ` ${week.slice(0, 4)}`}
          {' — '}{formatDay(endOfWeek)} {endOfWeek.slice(0, 4)}
        </strong>
        <button type="button" className="field-calendar__button" aria-label="Следующая неделя"
          onClick={() => setWeek((current) => calendarDay(current, 7))}>›</button>
        {week !== currentWeek && <button type="button" className="field-calendar__button"
          onClick={() => setWeek(currentWeek)}>Текущая неделя</button>}
      </div>
      {!planting.finished && (
        <div className="field-calendar__agenda-actions">
          <button type="button" className="field-calendar__button field-calendar__button--primary"
            onClick={() => void planWeek(week)} disabled={weekPlanned || planState?.pending}>
            {planState?.pending ? 'Составляем план…' : weekPlanned ? 'План недели сохранён' : 'Составить план недели'}
          </button>
          <button type="button" className="field-calendar__button" ref={taskButton}
            aria-expanded={showTaskForm} aria-controls={showTaskForm ? taskFormId : undefined}
            onClick={() => setShowTaskForm((visible) => !visible)}>
            {showTaskForm ? 'Закрыть форму' : 'Добавить задачу'}
          </button>
        </div>
      )}
      {planState?.error && <p className="field-calendar__error" role="alert">{planState.error}</p>}
      {!planting.finished && showTaskForm && (
        <form id={taskFormId} className="field-calendar__inline-form field-calendar__task-form" onSubmit={addTask}>
          <label className="field-calendar__input">
            <span>Задача</span>
            <input value={title} onChange={(event) => setTitle(event.target.value)} maxLength={200}
              placeholder="Что нужно сделать?" required autoFocus disabled={addAction.pending} />
          </label>
          <label className="field-calendar__input">
            <span>Дата задачи</span>
            <input type="date" value={dueDate} min={week} max={endOfWeek}
              onChange={(event) => setDay(event.target.value)} required disabled={addAction.pending} />
          </label>
          <button type="submit" className="field-calendar__button" disabled={addAction.pending || !title.trim()}>
            {addAction.pending ? 'Сохраняем…' : 'Сохранить задачу'}
          </button>
          {addAction.error && <p className="field-calendar__error" role="alert">{addAction.error}</p>}
        </form>
      )}
      {scheduledDays.length ? (
        <ol className="field-calendar__week">
          {scheduledDays.map(({ date, weekday, tasks: dayTasks, plannedSowing, actualSowing }) => (
            <li key={date} className="field-calendar__day" data-today={date === today}>
              <header>
                <time dateTime={date} aria-current={date === today ? 'date' : undefined}>
                  <strong>{formatDay(date)}</strong>
                  <span>{weekday}</span>
                </time>
              </header>
              <div className="field-calendar__day-items">
                {plannedSowing && <p className="field-calendar__sowing">Плановый сев</p>}
                {actualSowing && <p className="field-calendar__sowing">Фактический сев</p>}
                {dayTasks.length > 0 && <ul>
                  {dayTasks.map((task) => <li key={task.id}>
                    <label className="field-calendar__task">
                      <input type="checkbox" checked={task.completed} disabled={planting.finished || completionAction.pending}
                        onChange={(event) => toggleTask(task, event.target.checked)} />
                      <span>{task.title}</span>
                    </label>
                  </li>)}
                </ul>}
              </div>
            </li>
          ))}
        </ol>
      ) : <p className="field-calendar__agenda-empty">На этой неделе работ нет.</p>}
      {completionAction.error && <p className="field-calendar__error" role="alert">{completionAction.error}</p>}
    </section>
  );
}

function Observations({ planting, initialNotes, csrf }: {
  planting: Planting;
  initialNotes: FieldNote[];
  csrf: string;
}) {
  const [notes, setNotes] = useState(initialNotes);
  const [text, setText] = useState('');
  const action = useCalendarAction();

  function addNote(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!text.trim()) return;
    void action.run(() => createFieldNote(planting.id, text.trim(), csrf), (note) => {
      setNotes((current) => [...current, note]);
      setText('');
    });
  }

  return (
    <div className="field-calendar__disclosure-body">
      {notes.length > 0 && <ul className="field-calendar__notes">
        {[...notes].reverse().map((note) => <li key={note.id}>
          <time dateTime={note.created_at}>{formatNoteDate(note.created_at)}</time>
          <p>{note.text}</p>
        </li>)}
      </ul>}
      {!planting.finished && (
        <form className="field-calendar__inline-form" onSubmit={addNote}>
          <label className="field-calendar__input">
            <span>Запись наблюдения</span>
            <textarea rows={2} value={text} onChange={(event) => setText(event.target.value)} maxLength={10000}
              placeholder="Например, когда появились всходы" required disabled={action.pending} />
          </label>
          <button type="submit" className="field-calendar__button" disabled={!text.trim() || action.pending}>
            Сохранить наблюдение
          </button>
          {action.error && <p className="field-calendar__error" role="alert">{action.error}</p>}
        </form>
      )}
      {planting.finished && !notes.length && <p>Записей пока нет.</p>}
    </div>
  );
}

function PlantingChat({ planting, initialMessages, active, csrf }: {
  planting: Planting;
  initialMessages: FieldMessage[];
  active: boolean;
  csrf: string;
}) {
  const [messages, setMessages] = useState(initialMessages);
  const [question, setQuestion] = useState('');
  const scroller = useRef<HTMLDivElement>(null);
  const action = useCalendarAction();

  useEffect(() => {
    const box = scroller.current;
    if (!active || !box || typeof ResizeObserver === 'undefined') return;
    let wasVisible = box.clientHeight > 0;
    const visibility = new ResizeObserver(() => {
      const visible = box.clientHeight > 0;
      if (visible && !wasVisible) box.scrollTop = box.scrollHeight;
      wasVisible = visible;
    });
    visibility.observe(box);
    return () => visibility.disconnect();
  }, [active]);

  useEffect(() => {
    if (active && scroller.current) scroller.current.scrollTop = scroller.current.scrollHeight;
  }, [active, messages, action.pending]);

  function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!question.trim()) return;
    void action.run(() => sendPlantingMessage(planting.id, question.trim(), csrf), (reply) => {
      setMessages((current) => [...current, ...reply]);
      setQuestion('');
    });
  }

  return (
    <div className="field-calendar__chat-content" hidden={!active}>
      <header>
        <h2>Помощник по посеву</h2>
        <p>{cropLabel(planting.crop_name, planting.crop_form)} · {planting.harvest_year}</p>
      </header>
      <div className="field-calendar__messages" ref={scroller} role="log" aria-label="Чат посадки">
        {!messages.length && !action.pending && <p>Здесь появятся вопросы и ответы по этой посадке.</p>}
        {messages.map((message) => (
          <article key={message.id} aria-label={message.role === 'user' ? 'Ваш вопрос' : 'Ответ помощника'}
            data-role={message.role}>
            {message.text}
          </article>
        ))}
        {action.pending && <>
          <article aria-label="Ваш вопрос" data-role="user">{question.trim()}</article>
          <p role="status">Помощник готовит ответ…</p>
        </>}
      </div>
      {action.error && <p className="field-calendar__error field-calendar__chat-error" role="alert">{action.error}</p>}
      {!planting.finished && (
        <form className="field-calendar__composer" onSubmit={send}>
          <label className="field-calendar__input">
            <span>Вопрос по посеву</span>
            <textarea rows={2} value={question} onChange={(event) => setQuestion(event.target.value)} maxLength={2000}
              placeholder="Спросите о посеве, уходе или погоде…" disabled={action.pending}
              onKeyDown={(event) => {
                if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                  event.preventDefault();
                  event.currentTarget.form?.requestSubmit();
                }
              }} />
          </label>
          <button className="field-calendar__button field-calendar__button--primary" type="submit"
            aria-label="Отправить" title="Отправить" disabled={action.pending || !question.trim()}><span aria-hidden="true">↑</span></button>
        </form>
      )}
    </div>
  );
}

function PlantingWorkspace({ detail, active, csrf, chatPanel, onUpdate }: {
  detail: PlantingDetail;
  active: boolean;
  csrf: string;
  chatPanel: HTMLElement | null;
  onUpdate: (planting: Planting) => void;
}) {
  const [planting, setPlanting] = useState(detail.planting);

  return (
    <div className="field-calendar__planting" hidden={!active}>
      <WeekPlanner planting={planting} initialTasks={detail.tasks} initialPlannedWeeks={detail.planned_weeks} csrf={csrf} />
      <details className="field-calendar__card field-calendar__disclosure">
        <summary className="field-calendar__disclosure-summary">Данные посадки</summary>
        <div className="field-calendar__disclosure-body">
          <PlantingSettings planting={planting} csrf={csrf} onUpdate={(updated) => {
            setPlanting(updated);
            onUpdate(updated);
          }} />
          <Assessment planting={planting} csrf={csrf} />
        </div>
      </details>
      <details className="field-calendar__card field-calendar__disclosure">
        <summary className="field-calendar__disclosure-summary">Наблюдения</summary>
        <Observations planting={planting} initialNotes={detail.notes} csrf={csrf} />
      </details>
      {chatPanel && createPortal(
        <PlantingChat planting={planting} initialMessages={detail.messages} active={active} csrf={csrf} />, chatPanel,
      )}
    </div>
  );
}

export default function PlantingCalendar({ plantingId, csrf, active, chatPanel, onUpdate }: {
  plantingId: string;
  csrf: string;
  active: boolean;
  chatPanel: HTMLElement | null;
  onUpdate: (planting: Planting) => void;
}) {
  const [detail, setDetail] = useState<PlantingDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    void getPlanting(plantingId, controller.signal).then((value) => {
      if (!controller.signal.aborted) setDetail(value);
    }).catch((failure) => {
      if (!controller.signal.aborted) setError(calendarError(failure));
    });
    return () => controller.abort();
  }, [attempt, plantingId]);

  if (detail) return <PlantingWorkspace detail={detail} active={active} csrf={csrf} chatPanel={chatPanel} onUpdate={onUpdate} />;
  if (!active) return null;
  const status = error ? <>
    <p className="field-calendar__error" role="alert">{error}</p>
    <button type="button" className="field-calendar__button" onClick={() => {
      setError(null);
      setAttempt((value) => value + 1);
    }}>Повторить</button>
  </> : <p role="status">Загружаем посадку…</p>;
  return <>
    <section className="field-calendar__card" aria-label="Данные посадки">{status}</section>
    {chatPanel && createPortal(
      <div className="field-calendar__chat-content">
        <header><h2>Помощник по посеву</h2></header>
        <div className="field-calendar__chat-state">{status}</div>
      </div>, chatPanel,
    )}
  </>;
}
