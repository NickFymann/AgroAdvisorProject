import { useEffect, useRef, useState } from 'react';
import { getEconomicsBaselines, getEconomicsContext } from './api';
import { useCropDirectory } from './CropCards';
import { calculateEconomics } from './economics';
import EconomicsOverviewCharts from './EconomicsOverviewCharts';
import EconomicsComparisonChart, { type EconomicsComparisonRow } from './EconomicsComparisonChart';
import type { EconomicsBaseline, EconomicsContext, Point } from './types';
import './Economics.css';

const costFields = [
  ['seeds', 'Семена', 'seed_cost_rub_ha'],
  ['fertilizer', 'Удобрения', 'fertilizer_cost_rub_ha'],
] as const;

type Field = 'area' | 'yield' | 'price' | typeof costFields[number][0];
type AreaUnit = 'ha' | 'sotka';
type Draft = Partial<Record<Field, string>> & { areaUnit?: AreaUnit };
type Calculation = ReturnType<typeof calculateEconomics>;
const numbers = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 2 });
const displayValue = (value: number | null, unit: string) => value === null ? '—' : `${numbers.format(value)} ${unit}`;
const baselineInput = (value: number | null | undefined) => value == null ? '' : String(value);

function NumberField({ label, value, onChange, positive = false }: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  positive?: boolean;
}) {
  const parsed = Number(value);
  const invalid = value !== '' && (!Number.isFinite(parsed) || parsed < 0 || (positive && parsed === 0));
  const error = positive ? 'Введите число больше нуля.' : 'Введите число от 0.';
  return <div className="economics-field">
    <label>
      <span>{label}</span>
      <input type="number" step="any" min={0} inputMode="decimal"
        value={value === 'invalid' ? '' : value} aria-invalid={invalid || undefined}
        onChange={(event) => onChange(event.target.validity.badInput ? 'invalid' : event.target.value)} />
    </label>
    {invalid && <small className="economics-field__error" role="alert">{error}</small>}
  </div>;
}

function PointContext({ lat, lon, context }: Point & { context: EconomicsContext | null | undefined }) {
  const values = context ? [
    { label: 'pH почвы', value: context.soil_ph, unit: '' },
    { label: 'Осадки за год', value: context.annual_precipitation_mm, unit: 'мм' },
    { label: 'Средняя температура', value: context.mean_temperature_c, unit: '°C' },
  ].filter(({ value }) => value !== null) : [];

  return <>
    <p className="economics-context__point">{lat.toFixed(3)}, {lon.toFixed(3)}</p>
    {context?.demo_as_of && <p>Демонстрационные данные</p>}
    {context === undefined ? <p role="status">Загружаем данные участка…</p> :
      values.length === 0 ? <p role="status">Данные участка недоступны. Расчёт можно продолжить.</p> :
        <dl>{values.map(({ label, value, unit }) => <div key={label}>
          <dt>{label}</dt>
          <dd>{displayValue(value, unit).trimEnd()}</dd>
        </div>)}</dl>}
  </>;
}

function EconomicsResults({ base, hasRequiredInputs }: {
  base: Calculation;
  hasRequiredInputs: boolean;
}) {
  if (!base) return <p className="economics-results__notice">
    {hasRequiredInputs ? 'Проверьте значения в полях расчёта.' : 'Укажите площадь, урожайность и цену, чтобы увидеть расчёт.'}
  </p>;

  return <>
    <dl className="economics-results__headline">
      <div><dt>Валовой сбор</dt><dd>{displayValue(base.harvest, 'т')}</dd></div>
      <div><dt>Выручка</dt><dd>{displayValue(base.revenue, '₽')}</dd></div>
    </dl>
    {base.totalCosts === null ? <p className="economics-results__notice">Укажите затраты на семена или удобрения, чтобы оценить остаток после них.</p> : <>
      <dl className="economics-results__detail">
        <div><dt>Учтённые затраты на семена и удобрения</dt><dd>{displayValue(base.totalCosts, '₽')}</dd></div>
        <div><dt>Остаток после затрат на семена и удобрения</dt><dd>{displayValue(base.balance, '₽')}</dd></div>
        <div><dt>Эти затраты на тонну</dt><dd>{displayValue(base.costPerTon, '₽/т')}</dd></div>
        <div><dt>Отдача на семена и удобрения</dt><dd>{displayValue(base.profitability, '%')}</dd></div>
        <div><dt>Цена для покрытия этих затрат</dt><dd>{displayValue(base.breakEvenPrice, '₽/т')}</dd></div>
        <div><dt>Урожайность для покрытия этих затрат</dt><dd>{displayValue(base.breakEvenYield, 'ц/га')}</dd></div>
      </dl>
      <p className="economics-results__caveat">Другие расходы не учтены. Остаток не является прибылью.</p>
    </>}
  </>;
}

export default function Economics({ active, cropId, onCropChange, point, onChoosePoint }: {
  active: boolean;
  cropId: string;
  onCropChange: (cropId: string) => void;
  point: Point | null;
  onChoosePoint?: () => void;
}) {
  const directory = useCropDirectory(true);
  const [baselines, setBaselines] = useState<EconomicsBaseline[] | null | undefined>(undefined);
  const [baselineAttempt, setBaselineAttempt] = useState(0);
  const [drafts, setDrafts] = useState<Record<string, Draft>>({});
  const [contexts, setContexts] = useState<Record<string, EconomicsContext | null>>({});
  const headingRef = useRef<HTMLHeadingElement>(null);
  const lat = point?.lat;
  const lon = point?.lon;
  const pointKey = lat !== undefined && lon !== undefined ? `${lat},${lon}` : null;
  const context = pointKey === null ? undefined : contexts[pointKey];

  useEffect(() => {
    if (active) headingRef.current?.focus();
  }, [active]);

  useEffect(() => {
    if (!active || lat === undefined || lon === undefined || pointKey === null || context !== undefined) return;
    const controller = new AbortController();
    getEconomicsContext({ lat, lon }, controller.signal).then(result => {
      if (!controller.signal.aborted) setContexts(current => ({ ...current, [pointKey]: result }));
    }).catch(() => {
      if (!controller.signal.aborted) setContexts(current => ({ ...current, [pointKey]: null }));
    });
    return () => controller.abort();
  }, [active, lat, lon, pointKey, context]);

  useEffect(() => {
    const controller = new AbortController();
    getEconomicsBaselines(controller.signal).then(result => {
      if (!controller.signal.aborted) setBaselines(result);
    }).catch(() => {
      if (!controller.signal.aborted) setBaselines(null);
    });
    return () => controller.abort();
  }, [baselineAttempt]);

  const crops = directory.profiles ? [...directory.profiles.values()] : [];
  const baseline = baselines?.find(item => item.crop_id === cropId);
  const draft = drafts[cropId] ?? {};
  const area = draft.area ?? '';
  const areaUnit = draft.areaUnit ?? 'ha';
  const yieldPerHa = draft.yield ?? baselineInput(baseline?.yield_c_ha);
  const price = draft.price ?? baselineInput(baseline?.price_rub_t);
  const costInputs = costFields.map(([name, , key]) => draft[name] ?? baselineInput(baseline?.[key]));
  const costs = costInputs.filter(value => value !== '').map(Number);
  const hasRequiredInputs = [area, yieldPerHa, price].every(value => value !== '');
  const areaHectares = Number(area) * (areaUnit === 'sotka' ? 0.01 : 1);
  const hasValidArea = Number.isFinite(areaHectares) && areaHectares > 0;
  const base = hasRequiredInputs ? calculateEconomics({
    area: areaHectares,
    yieldPerHa: Number(yieldPerHa), price: Number(price), costs,
  }) : null;
  const comparisonRows = hasValidArea ? crops.flatMap((crop): EconomicsComparisonRow[] => {
    const item = baselines?.find(baseline => baseline.crop_id === crop.id);
    const cropDraft = drafts[crop.id] ?? {};
    const cropYield = cropDraft.yield ?? baselineInput(item?.yield_c_ha);
    const cropPrice = cropDraft.price ?? baselineInput(item?.price_rub_t);
    const cropSeeds = cropDraft.seeds ?? baselineInput(item?.seed_cost_rub_ha);
    const cropFertilizer = cropDraft.fertilizer ?? baselineInput(item?.fertilizer_cost_rub_ha);
    if ([cropYield, cropPrice, cropSeeds, cropFertilizer].some(value => value === '')) return [];
    const result = calculateEconomics({
      area: areaHectares, yieldPerHa: Number(cropYield), price: Number(cropPrice),
      costs: [Number(cropSeeds), Number(cropFertilizer)],
    });
    if (!result || result.balance === null) return [];
    return [{ cropId: crop.id, name: crop.name,
      revenue: result.revenue, balance: result.balance }];
  }) : [];

  function setField(field: Field, value: string | undefined) {
    setDrafts(current => ({ ...current, [cropId]: { ...current[cropId], [field]: value } }));
  }

  function setAreaUnit(nextUnit: AreaUnit) {
    setDrafts(current => {
      const currentDraft = current[cropId] ?? {};
      const previousUnit = currentDraft.areaUnit ?? 'ha';
      if (previousUnit === nextUnit) return current;
      const previousArea = currentDraft.area ?? '';
      const converted = Number(previousArea) * (nextUnit === 'sotka' ? 100 : 0.01);
      const nextArea = previousArea === '' || previousArea === 'invalid' ? previousArea :
        Number.isFinite(converted) ? String(Number(converted.toPrecision(12))) : 'invalid';
      return { ...current, [cropId]: { ...currentDraft, area: nextArea, areaUnit: nextUnit } };
    });
  }

  return <div className="economics" hidden={!active}>
    <div className="economics__content">
      <header className="economics__intro">
        <h2 tabIndex={-1} ref={headingRef}>Экономика посевов</h2>
      </header>
      <div className="economics__grid">
        <div className="economics__inputs">
          <section className="economics-card" aria-labelledby="economics-input-title">
            <h3 id="economics-input-title">Исходные данные</h3>
            <div className="economics-fields">
              <label className="economics-field economics-field--wide"><span>Культура</span>
                <select value={cropId} onChange={(event) => onCropChange(event.target.value)}>
                  <option value="">Выберите культуру</option>
                  {cropId && !directory.profiles?.has(cropId) && <option value={cropId}>{cropId}</option>}
                  {crops.map(crop => <option value={crop.id} key={crop.id}>{crop.name}</option>)}
                </select>
              </label>
              <div className="economics-area">
                <NumberField label="Площадь" value={area} onChange={value => setField('area', value)} positive />
                <label className="economics-field"><span>Единица площади</span>
                  <select value={areaUnit} onChange={event => setAreaUnit(event.target.value as AreaUnit)}>
                    <option value="ha">Гектары</option>
                    <option value="sotka">Сотки</option>
                  </select>
                </label>
              </div>
            </div>
            {directory.failed ? <p role="status">Каталог культур недоступен. <button className="economics-action" type="button" onClick={directory.retry}>Повторить загрузку каталога</button></p> :
              !directory.profiles && <p role="status">Загружаем каталог культур…</p>}
          </section>
          <section className="economics-card" aria-labelledby="economics-indicators-title">
            <h3 id="economics-indicators-title">Расчётные показатели</h3>
            <p>Ориентировочные данные за 2026 год</p>
            <div className="economics-fields">
              <NumberField label="Урожайность, ц/га" value={yieldPerHa} onChange={value => setField('yield', value)} />
              <NumberField label="Цена продажи, ₽/т" value={price} onChange={value => setField('price', value)} />
              {costFields.map(([name, label, key]) => <NumberField key={name} label={`${label}, ₽/га`}
                value={draft[name] ?? baselineInput(baseline?.[key])} onChange={value => setField(name, value)} />)}
            </div>
            {baselines === null ? <p role="status">Исходные ориентиры недоступны. <button className="economics-action" type="button" onClick={() => {
              setBaselines(undefined);
              setBaselineAttempt(attempt => attempt + 1);
            }}>Обновить ориентиры</button></p> : baselines === undefined && <p role="status">Загружаем исходные ориентиры…</p>}
            {(baseline?.yield_c_ha != null && draft.yield !== undefined || baseline?.price_rub_t != null && draft.price !== undefined ||
              costFields.some(([name, , key]) => baseline?.[key] != null && draft[name] !== undefined)) &&
              <button type="button" className="economics-action" onClick={() => {
                if (baseline?.yield_c_ha != null) setField('yield', undefined);
                if (baseline?.price_rub_t != null) setField('price', undefined);
                for (const [name, , key] of costFields) if (baseline?.[key] != null) setField(name, undefined);
              }}>Подставить ориентиры</button>}
          </section>
        </div>
        <div className="economics__outputs">
          <section className="economics-card economics-results" aria-labelledby="economics-result-title">
            <h3 id="economics-result-title">Результаты расчёта</h3>
            <EconomicsResults base={base} hasRequiredInputs={hasRequiredInputs} />
          </section>
        </div>
      </div>
      {base && base.balance !== null && <div className="economics__visual-grid">
        <EconomicsOverviewCharts
            revenue={base.revenue} balance={base.balance}
            seedCostTotal={costInputs[0] === '' ? null : Number(costInputs[0]) * areaHectares}
            fertilizerCostTotal={costInputs[1] === '' ? null : Number(costInputs[1]) * areaHectares}
            yieldPerHa={Number(yieldPerHa)} pricePerTon={Number(price)}
            breakEvenYield={base.breakEvenYield} breakEvenPrice={base.breakEvenPrice}
        />
      </div>}
      {cropId && <div className="economics__comparison" hidden={!hasValidArea}>
        <EconomicsComparisonChart selectedCropId={cropId} rows={comparisonRows} />
      </div>}
      <section className="economics-card economics-context" aria-labelledby="economics-context-title">
        <h3 id="economics-context-title">Условия участка</h3>
        <p>Исторические данные для указанной координаты</p>
        {point ? <PointContext {...point} context={context} /> : <>
          <p>Выберите точку в диалоге, чтобы посмотреть климат и pH участка.</p>
          {onChoosePoint && <button className="economics-action" type="button" onClick={onChoosePoint}>Перейти к карте</button>}
        </>}
      </section>
    </div>
  </div>;
}
