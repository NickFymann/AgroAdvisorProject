import { useEffect, useId, useState } from 'react';
import './EconomicsComparisonChart.css';

export type EconomicsComparisonRow = {
  cropId: string;
  name: string;
  revenue: number;
  balance: number;
};

const amounts = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 2 });
const metrics = [
  { field: 'revenue', label: 'Выручка' },
  { field: 'balance', label: 'Остаток после учтённых затрат' },
] as const;

export default function EconomicsComparisonChart({ selectedCropId, rows }: {
  selectedCropId: string;
  rows: EconomicsComparisonRow[];
}) {
  const titleId = useId();
  const [firstChoice, setFirstChoice] = useState('');
  const [secondChoice, setSecondChoice] = useState('');
  const [showSecond, setShowSecond] = useState(false);
  const availableRows = new Map<string, EconomicsComparisonRow>();

  for (const row of rows) {
    if (row.cropId && Number.isFinite(row.revenue) && Number.isFinite(row.balance)
      && !availableRows.has(row.cropId)) {
      availableRows.set(row.cropId, row);
    }
  }

  useEffect(() => {
    setFirstChoice(id => id === selectedCropId ? '' : id);
    setSecondChoice(id => id === selectedCropId ? '' : id);
  }, [selectedCropId]);

  const mainRow = availableRows.get(selectedCropId);
  const alternatives = [...availableRows.values()].filter(row => row.cropId !== selectedCropId);
  const secondVisible = showSecond && alternatives.length > 1;
  const secondPreferred = secondVisible && alternatives.some(row => row.cropId === secondChoice)
    ? secondChoice : '';
  const firstId = alternatives.some(row => row.cropId === firstChoice && row.cropId !== secondPreferred)
    ? firstChoice : alternatives.find(row => row.cropId !== secondPreferred)?.cropId ?? '';
  const secondId = secondVisible
    ? secondPreferred || alternatives.find(row => row.cropId !== firstId)?.cropId || ''
    : '';
  const firstOptions = alternatives.filter(row => row.cropId !== secondId);
  const secondOptions = alternatives.filter(row => row.cropId !== firstId);
  const displayedRows = [selectedCropId, firstId, secondId].flatMap(id => {
    const row = availableRows.get(id);
    return row && id ? [row] : [];
  });

  return (
    <section className="economics-card economics-comparison" aria-labelledby={titleId}>
      <div className="economics-comparison__header">
        <div>
          <h3 id={titleId}>Сравнение культур</h3>
          <p>Выручка и остаток для всей площади участка</p>
        </div>
        <span className="economics-comparison__unit">₽</span>
      </div>
      {!mainRow ? <p>Нет данных для сравнения выбранной культуры.</p>
        : !firstId ? <p>Нет других культур с данными для сравнения.</p>
          : <>
            <div className="economics-comparison__selectors">
              <label className="economics-field">
                <span>Сравнить с культурой 1</span>
                <select value={firstId} onChange={event => setFirstChoice(event.target.value)}>
                  {firstOptions.map(row => <option key={row.cropId} value={row.cropId}>{row.name}</option>)}
                </select>
              </label>
              {secondVisible && <label className="economics-field">
                <span>Сравнить с культурой 2</span>
                <select value={secondId} onChange={event => setSecondChoice(event.target.value)}>
                  {secondOptions.map(row => <option key={row.cropId} value={row.cropId}>{row.name}</option>)}
                </select>
              </label>}
              {secondVisible ? <button className="economics-comparison__add economics-comparison__add--remove"
                type="button" aria-label="Убрать вторую культуру" onClick={() => {
                  setShowSecond(false);
                  setSecondChoice('');
                }}><span aria-hidden="true">×</span><span>Убрать</span></button>
                : <button className="economics-comparison__add" type="button"
                  aria-label="Добавить культуру для сравнения" disabled={alternatives.length < 2}
                  onClick={() => setShowSecond(true)}><span aria-hidden="true">+</span><span>Добавить культуру</span></button>}
            </div>
            <div className="economics-comparison__plots">
              {metrics.map(({ field, label }) => {
                const values = displayedRows.map(row => row[field]);
                const lower = Math.min(0, ...values);
                const upper = Math.max(0, ...values);
                const extent = Math.max(-lower, upper) || 1;
                const start = lower / extent;
                const span = upper / extent - start || 1;
                const position = (value: number) => (value / extent - start) / span * 100;
                const zero = position(0);
                const metricTitleId = `${titleId}-${field}`;

                return <div key={field} className="economics-comparison__plot" role="group" aria-labelledby={metricTitleId}>
                  <div className="economics-comparison__plot-heading">
                    <h4 id={metricTitleId}>{label}</h4>
                  </div>
                  <div className="economics-comparison__bars">
                    {displayedRows.map((row, index) => {
                      const value = row[field];
                      const end = position(value);

                      return <div key={row.cropId} className={`economics-comparison__plot-row economics-comparison__plot-row--${index}`}>
                        <span className="economics-comparison__crop-name"><i aria-hidden="true" />{row.name}</span>
                        <div className="economics-comparison__track" aria-hidden="true">
                          <span className="economics-comparison__zero" style={{ left: `${zero}%` }} />
                          <span className={`economics-comparison__bar${value < 0 ? ' economics-comparison__bar--negative' : ''}`}
                            style={{ left: `${Math.min(zero, end)}%`, width: `${Math.abs(end - zero)}%` }} />
                        </div>
                        <strong>{amounts.format(value)} ₽</strong>
                      </div>;
                    })}
                  </div>
                </div>;
              })}
            </div>
          </>}
    </section>
  );
}
