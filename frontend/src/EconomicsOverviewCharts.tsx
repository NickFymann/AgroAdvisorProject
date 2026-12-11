import { useId } from 'react';
import { normalizeBalance } from './economics';
import './EconomicsOverviewCharts.css';

type OverviewProps = {
  revenue: number;
  balance: number;
  seedCostTotal: number | null;
  fertilizerCostTotal: number | null;
  yieldPerHa: number;
  pricePerTon: number;
  breakEvenYield: number | null;
  breakEvenPrice: number | null;
};

const numbers = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 2 });

function ThresholdColumns({ title, chartName, currentLabel, value, threshold, unit }: {
  title: string;
  chartName: string;
  currentLabel: string;
  value: number;
  threshold: number | null;
  unit: string;
}) {
  const maximum = Math.max(value, threshold ?? 0) || 1;

  return <div className="economics-overview__threshold">
    <h4>{title}</h4>
    <div className="economics-overview__columns" role="img" aria-label={`Столбчатая диаграмма ${chartName}`}>
      <div className="economics-overview__column">
        <span className={`economics-overview__column-fill economics-overview__column-fill--current${threshold !== null && value < threshold ? ' economics-overview__column-fill--short' : ''}`}
          style={{ height: `${Math.max(0, value) / maximum * 100}%` }} />
      </div>
      <div className="economics-overview__column">
        {threshold !== null && <span className="economics-overview__column-fill economics-overview__column-fill--threshold"
          style={{ height: `${Math.max(0, threshold) / maximum * 100}%` }} />}
      </div>
    </div>
    <dl className="economics-overview__values">
      <div><dt>{currentLabel}</dt><dd>{numbers.format(value)} {unit}</dd></div>
      <div><dt>Порог покрытия</dt><dd>{threshold === null ? '—' : `${numbers.format(threshold)} ${unit}`}</dd></div>
    </dl>
  </div>;
}

export default function EconomicsOverviewCharts({
  revenue, balance, seedCostTotal, fertilizerCostTotal,
  yieldPerHa, pricePerTon, breakEvenYield, breakEvenPrice,
}: OverviewProps) {
  const flowTitle = useId();
  const thresholdsTitle = useId();
  const recordedCosts = (seedCostTotal ?? 0) + (fertilizerCostTotal ?? 0);
  const displayedBalance = normalizeBalance(balance, revenue, recordedCosts);
  const isDeficit = displayedBalance < 0;
  const items = [
    { label: 'Выручка', amount: revenue, kind: 'revenue' },
    ...(seedCostTotal === null ? [] : [{ label: 'Семена', amount: seedCostTotal, kind: 'seeds' }]),
    ...(fertilizerCostTotal === null ? [] : [{ label: 'Удобрения', amount: fertilizerCostTotal, kind: 'fertilizer' }]),
    { label: 'Остаток после учтённых затрат', amount: displayedBalance, kind: isDeficit ? 'deficit' : 'residual' },
  ];
  const parts = (isDeficit ? [
    { label: 'Покрыто выручкой', amount: revenue, kind: 'covered' },
    { label: 'Не покрыто выручкой', amount: -displayedBalance, kind: 'deficit' },
  ] : [
    { label: 'Семена', amount: Math.max(0, seedCostTotal ?? 0), kind: 'seeds' },
    { label: 'Удобрения', amount: Math.max(0, fertilizerCostTotal ?? 0), kind: 'fertilizer' },
    { label: 'Остаток после учтённых затрат', amount: displayedBalance, kind: 'residual' },
  ]).filter(part => part.amount > 0);
  const total = parts.reduce((sum, part) => sum + part.amount, 0);
  let running = 0;
  const slices = parts.map(part => {
    const start = running / total * 100;
    running += part.amount;
    return { ...part, start, percentage: running / total * 100 - start };
  });

  return <>
    <section className={`economics-card economics-overview economics-overview--structure${isDeficit ? ' economics-overview--deficit' : ''}`} aria-labelledby={flowTitle}>
      <h3 id={flowTitle}>Структура расчёта</h3>
      <div className="economics-overview__structure">
        <div className="economics-overview__donut-area">
          <div className={`economics-overview__donut${isDeficit ? ' economics-overview__donut--deficit' : ''}`}>
            <svg className="economics-overview__donut-svg" viewBox="0 0 200 200" role="img" aria-label="Круговая диаграмма структуры расчёта">
              <circle className="economics-overview__donut-track" cx="100" cy="100" r="72" />
              {slices.map(({ label, amount, kind, start, percentage }) =>
                <circle key={kind} className={`economics-overview__donut-segment economics-overview__donut-segment--${kind}`}
                  cx="100" cy="100" r="72" pathLength="100"
                  strokeDasharray={`${percentage} ${100 - percentage}`} strokeDashoffset={-start}>
                  <title>{label}: {numbers.format(amount)} ₽</title>
                </circle>,
              )}
            </svg>
            <div className="economics-overview__donut-center" aria-hidden="true">
              <span>После затрат</span>
              <strong>{numbers.format(displayedBalance)} ₽</strong>
            </div>
          </div>
          <p className="economics-overview__donut-caption">{isDeficit ? 'Покрытие учтённых затрат выручкой' : 'Доли выручки'}</p>
        </div>
        <dl className="economics-overview__flow">
          {items.map(({ label, amount, kind }) => <div key={label} className={`economics-overview__step economics-overview__step--${kind}`}>
            <dt>{label}</dt>
            <dd>{(kind === 'seeds' || kind === 'fertilizer') && amount > 0 ? '−' : ''}{numbers.format(amount)} ₽</dd>
          </div>)}
        </dl>
      </div>
    </section>
    <section className="economics-card economics-overview economics-overview--thresholds" aria-labelledby={thresholdsTitle}>
      <h3 id={thresholdsTitle}>Порог покрытия затрат</h3>
      <div className="economics-overview__thresholds">
        <ThresholdColumns title="Урожайность" chartName="урожайности" currentLabel="Расчётная урожайность" value={yieldPerHa} threshold={breakEvenYield} unit="ц/га" />
        <ThresholdColumns title="Цена" chartName="цены" currentLabel="Цена продажи" value={pricePerTon} threshold={breakEvenPrice} unit="₽/т" />
      </div>
    </section>
  </>;
}
