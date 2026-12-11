import { useEffect, useId, useRef, useState, type FormEvent } from 'react';
import { createPortal } from 'react-dom';

import { createField, createPlanting, getCrops, listFields, renameField } from './api';
import { calendarToday, cropLabel, useCalendarAction } from './calendarUtils';
import type { Field, Planting } from './fieldCalendarTypes';
import MapPicker from './MapPicker';
import PlantingCalendar from './PlantingCalendar';
import type { CropProfile, Point } from './types';
import './FieldCalendar.css';

type Props = {
  csrf: string;
  sidebar?: HTMLElement | null;
  onFieldSelect?: () => void;
  onOpenFields?: () => void;
};

function FieldForm({ field, point, csrf, onSave }: {
  field: Field | null;
  point: Point | null;
  csrf: string;
  onSave: (field: Field, isNew: boolean) => void;
}) {
  const [name, setName] = useState(field?.name ?? '');
  const action = useCalendarAction();

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const title = name.trim();
    if (field && title && title !== field.name) {
      void action.run(() => renameField(field.id, title, csrf), (updated) => {
        setName(updated.name);
        onSave(updated, false);
      });
    } else if (!field && point) {
      void action.run(() => createField(point, title || undefined, csrf), (created) => onSave(created, true));
    }
  }

  return (
    <form className="field-calendar__inline-form" onSubmit={submit}>
      <label className="field-calendar__input">
        <span>Название поля{!field && ' (необязательно)'}</span>
        <input value={name} onChange={(event) => setName(event.target.value)} maxLength={100}
          placeholder="Например, Северное поле" required={Boolean(field)} disabled={action.pending} />
      </label>
      <button className="field-calendar__button" type="submit"
        disabled={action.pending || (field ? !name.trim() || name.trim() === field.name : !point)}>
        {field ? 'Переименовать' : 'Сохранить поле'}
      </button>
      {action.error && <p className="field-calendar__error" role="alert">{action.error}</p>}
    </form>
  );
}

function PlantingForm({ fieldId, csrf, crops, onSave }: {
  fieldId: string;
  csrf: string;
  crops: CropProfile[];
  onSave: (planting: Planting) => void;
}) {
  const [cropId, setCropId] = useState('');
  const [year, setYear] = useState(calendarToday().slice(0, 4));
  const [adding, setAdding] = useState(false);
  const action = useCalendarAction();

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!cropId || !year) return;
    void action.run(() => createPlanting(fieldId, cropId, Number(year), csrf), (planting) => {
      onSave(planting);
      setAdding(false);
      setCropId('');
    });
  }

  if (!adding) {
    return <button className="field-calendar__button" type="button" onClick={() => setAdding(true)}>Добавить посадку</button>;
  }

  return (
    <form className="field-calendar__inline-form field-calendar__new-planting" onSubmit={submit}>
      <label className="field-calendar__input">
        <span>Культура</span>
        <select value={cropId} onChange={(event) => setCropId(event.target.value)} required disabled={action.pending}>
          <option value="">Выберите культуру</option>
          {crops.map((crop) => <option key={crop.id} value={crop.id}>{cropLabel(crop.name, crop.form)}</option>)}
        </select>
      </label>
      <label className="field-calendar__input field-calendar__input--short">
        <span>Год урожая</span>
        <input type="number" min={1} max={9999} value={year} onChange={(event) => setYear(event.target.value)}
          required disabled={action.pending} />
      </label>
      <button className="field-calendar__button field-calendar__button--primary" type="submit"
        disabled={action.pending || !crops.length || !cropId}>
        Сохранить посадку
      </button>
      <button className="field-calendar__button" type="button" onClick={() => setAdding(false)}
        disabled={action.pending}>Отменить</button>
      {action.error && <p className="field-calendar__error" role="alert">{action.error}</p>}
    </form>
  );
}

function PlantingSelect({ active, history, selected, onSelect }: {
  active: Planting[];
  history: Planting[];
  selected: string | null;
  onSelect: (id: string) => void;
}) {
  function option(planting: Planting) {
    return <option key={planting.id} value={planting.id}>
      {cropLabel(planting.crop_name, planting.crop_form)} · {planting.harvest_year}{planting.finished && ' · завершена'}
    </option>;
  }

  return (
    <label className="field-calendar__input field-calendar__planting-select">
      <span>Посадка</span>
      <select aria-label="Посадка" value={selected ?? ''} onChange={(event) => onSelect(event.target.value)}>
        {!selected && <option value="" disabled>Выберите посадку</option>}
        {active.length > 0 && <optgroup label="Активные">{active.map(option)}</optgroup>}
        {history.length > 0 && <optgroup label="Завершённые">{history.map(option)}</optgroup>}
      </select>
    </label>
  );
}

export default function FieldCalendar({ csrf, sidebar, onFieldSelect, onOpenFields }: Props) {
  const [fields, setFields] = useState<Field[] | null>(null);
  const [fieldsError, setFieldsError] = useState(false);
  const [fieldAttempt, setFieldAttempt] = useState(0);
  const [crops, setCrops] = useState<CropProfile[] | null>(null);
  const [cropsError, setCropsError] = useState(false);
  const [cropAttempt, setCropAttempt] = useState(0);
  const [fieldId, setFieldId] = useState<string | null>(null);
  const [selectionByField, setSelectionByField] = useState<Record<string, string | null>>({});
  const [visitedPlantings, setVisitedPlantings] = useState<string[]>([]);
  const [draftPoint, setDraftPoint] = useState<Point | null>(null);
  const [mapOpen, setMapOpen] = useState(false);
  const [chatOpen, setChatOpen] = useState(false);
  const [chatPanel, setChatPanel] = useState<HTMLElement | null>(null);
  const mapId = useId();
  const chatId = useId();
  const advisorButton = useRef<HTMLButtonElement>(null);
  const closeAdvisorButton = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    void listFields(controller.signal).then((values) => {
      if (controller.signal.aborted) return;
      setFields(values);
      setFieldId(values[0]?.id ?? null);
      setSelectionByField(Object.fromEntries(
        values.map((field) => [field.id, field.plantings.find((planting) => !planting.finished)?.id ?? null]),
      ));
    }).catch(() => { if (!controller.signal.aborted) setFieldsError(true); });
    return () => controller.abort();
  }, [fieldAttempt]);

  useEffect(() => {
    const controller = new AbortController();
    void getCrops(controller.signal).then((values) => {
      if (!controller.signal.aborted) setCrops(values);
    }).catch(() => { if (!controller.signal.aborted) setCropsError(true); });
    return () => controller.abort();
  }, [cropAttempt]);

  const field = fields?.find((item) => item.id === fieldId) ?? null;
  const plantingId = field ? selectionByField[field.id] ?? null : null;
  const active = field?.plantings.filter((planting) => !planting.finished) ?? [];
  const history = field?.plantings.filter((planting) => planting.finished) ?? [];
  const advisorOpen = Boolean(plantingId && chatOpen);

  // Keep the opened planting mounted so switching fields or crops preserves in-flight work.
  useEffect(() => {
    if (plantingId) setVisitedPlantings((current) => current.includes(plantingId) ? current : [...current, plantingId]);
  }, [plantingId]);

  useEffect(() => {
    if (advisorOpen) closeAdvisorButton.current?.focus();
  }, [advisorOpen]);

  function selectField(id: string | null) {
    setFieldId(id);
    setMapOpen(false);
    setChatOpen(false);
    onFieldSelect?.();
  }

  function closeAdvisor() {
    setChatOpen(false);
    requestAnimationFrame(() => advisorButton.current?.focus());
  }

  function saveField(updated: Field, isNew: boolean) {
    setFields((current) => {
      if (isNew) return [...(current ?? []), updated];
      return current?.map((item) => item.id === updated.id ? { ...item, name: updated.name } : item) ?? [];
    });
    if (isNew) {
      setDraftPoint(null);
      setFieldId((current) => current ?? updated.id);
    }
  }

  function selectPlanting(forField: string, id: string) {
    setSelectionByField((current) => ({ ...current, [forField]: id }));
  }

  function savePlanting(updated: Planting, isNew = false) {
    setFields((current) => current?.map((item) => {
      if (item.id !== updated.field_id) return item;
      const plantings = isNew
        ? [...item.plantings, updated] : item.plantings.map((planting) => planting.id === updated.id ? updated : planting);
      return { ...item, plantings };
    }) ?? []);
    if (isNew) selectPlanting(updated.field_id, updated.id);
  }

  const fieldList = (
    <nav className="field-calendar__fields" aria-label="Мои поля">
      <h2>Мои поля</h2>
      <button className="field-calendar__button field-calendar__button--primary" type="button"
        onClick={() => selectField(null)} disabled={!fields}>Добавить поле</button>
      {fields && fields.length > 0 && (
        <ul>
          {fields.map((item) => (
            <li key={item.id}>
              <button type="button" aria-pressed={item.id === fieldId} onClick={() => selectField(item.id)}>
                <span aria-hidden="true">⌖</span>
                <strong>{item.name}</strong>
              </button>
            </li>
          ))}
        </ul>
      )}
    </nav>
  );

  return (
    <div className={`field-calendar${sidebar ? '' : ' field-calendar--inline-fields'}`} data-advisor={advisorOpen}
      onKeyDown={(event) => {
        if (advisorOpen && event.key === 'Escape' && (event.target === closeAdvisorButton.current
          || chatPanel?.contains(event.target as Node))) {
          event.stopPropagation();
          closeAdvisor();
        }
      }}>
      {sidebar ? createPortal(fieldList, sidebar) : fieldList}
      <div className="field-calendar__center">
        {!fields && (fieldsError ? (
          <div className="field-calendar__card">
            <p className="field-calendar__error" role="alert">Не удалось загрузить список полей.</p>
            <button type="button" className="field-calendar__button" onClick={() => {
              setFieldsError(false);
              setFieldAttempt((value) => value + 1);
            }}>Повторить</button>
          </div>
        ) : <p role="status">Загружаем поля…</p>)}
        {fields && <div className="field-calendar__content">
          {field && (
            <header className="field-calendar__overview">
              <div className="field-calendar__toolbar">
                <h2>{field.name}</h2>
                <div className="field-calendar__toolbar-actions">
                  {onOpenFields && <button className="field-calendar__button field-calendar__open-fields"
                    type="button" onClick={onOpenFields}>Мои поля</button>}
                  <button className="field-calendar__button" type="button" aria-expanded={mapOpen}
                    aria-controls={mapId} onClick={() => setMapOpen(!mapOpen)}>Карта поля</button>
                  {plantingId && <button className="field-calendar__button field-calendar__advisor-button"
                    ref={advisorButton} type="button" aria-expanded={advisorOpen} aria-controls={chatId}
                    onClick={() => advisorOpen ? closeAdvisor() : setChatOpen(true)}>Советник</button>}
                </div>
              </div>
              <section className="field-calendar__inline-form field-calendar__planting-picker" aria-label="Посадки поля">
                {field.plantings.length > 0 && <PlantingSelect active={active} history={history} selected={plantingId}
                  onSelect={(id) => selectPlanting(field.id, id)} />}
                {crops ? <PlantingForm key={field.id} fieldId={field.id} crops={crops} csrf={csrf}
                  onSave={(planting) => savePlanting(planting, true)} /> : cropsError ? (
                    <div className="field-calendar__form-actions">
                      <p className="field-calendar__error" role="alert">Не удалось загрузить список культур.</p>
                      <button type="button" className="field-calendar__button" onClick={() => {
                        setCropsError(false);
                        setCropAttempt((value) => value + 1);
                      }}>Повторить</button>
                    </div>
                  ) : <p role="status">Загружаем культуры…</p>}
              </section>
            </header>
          )}
          <section className="field-calendar__card field-calendar__map" id={mapId}
            aria-label="Поле на карте" hidden={Boolean(field && !mapOpen)}>
            {!field && <h2>Новое поле</h2>}
            {(!field || mapOpen) && <MapPicker chatId={field?.id ?? 'new-field'} point={field?.point ?? draftPoint}
              onChange={setDraftPoint} readOnly={Boolean(field)} />}
            <FieldForm key={field?.id ?? 'new-field'} field={field} point={draftPoint} csrf={csrf} onSave={saveField} />
          </section>
          {field && !plantingId && <p className="field-calendar__no-planting">
            {field.plantings.length ? 'Выберите посадку из истории или добавьте новую.' : 'Добавьте посадку, чтобы запланировать работы.'}
          </p>}
          {fields.flatMap((item) => item.plantings).filter((planting) =>
            planting.id === plantingId || visitedPlantings.includes(planting.id)).map((planting) => (
            <PlantingCalendar key={planting.id} plantingId={planting.id} active={planting.id === plantingId}
              csrf={csrf} chatPanel={chatPanel} onUpdate={savePlanting} />
          ))}
        </div>}
      </div>
      <aside className="field-calendar__chat" id={chatId} hidden={!advisorOpen} aria-label="Помощник по посеву">
        <button className="field-calendar__button field-calendar__close-advisor" type="button" aria-label="Закрыть советника"
          ref={closeAdvisorButton} onClick={closeAdvisor}>×</button>
        <div className="field-calendar__chat-host" ref={setChatPanel} />
      </aside>
    </div>
  );
}
