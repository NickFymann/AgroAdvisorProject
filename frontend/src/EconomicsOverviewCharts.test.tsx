import '@testing-library/jest-dom/vitest';
import { cleanup, render, screen, within } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import EconomicsOverviewCharts from './EconomicsOverviewCharts';

afterEach(cleanup);

const calculation = {
  revenue: 0,
  balance: -1600,
  seedCostTotal: 700,
  fertilizerCostTotal: 900,
  yieldPerHa: 0,
  pricePerTon: 8000,
  breakEvenYield: 2,
  breakEvenPrice: null,
};

it('shows each cost and the signed residual for the selected area', () => {
  render(<EconomicsOverviewCharts {...calculation} />);

  const flow = within(screen.getByRole('region', { name: 'Структура расчёта' }));
  expect(flow.getAllByRole('term').map(term => term.textContent)).toEqual([
    'Выручка', 'Семена', 'Удобрения', 'Остаток после учтённых затрат',
  ]);
  expect(flow.getAllByRole('definition').map(value => value.textContent)).toEqual([
    '0 ₽', '−700 ₽', '−900 ₽', '-1\u00a0600 ₽',
  ]);
});

it('omits absent costs and shows a supplied zero cost', () => {
  render(<EconomicsOverviewCharts {...calculation} balance={0} seedCostTotal={null} fertilizerCostTotal={0} />);

  const flow = within(screen.getByRole('region', { name: 'Структура расчёта' }));
  expect(flow.queryByText('Семена')).toBeNull();
  expect(flow.getAllByRole('definition').map(value => value.textContent)).toEqual(['0 ₽', '0 ₽', '0 ₽']);
  expect(screen.getByRole('img', { name: /круговая диаграмма структуры расчёта/i }).querySelectorAll('.economics-overview__donut-segment')).toHaveLength(0);
});

it('shows the current yield and price alongside their available coverage thresholds', () => {
  render(<EconomicsOverviewCharts {...calculation} />);

  const scales = within(screen.getByRole('region', { name: 'Порог покрытия затрат' }));
  expect(scales.getByRole('heading', { name: 'Урожайность' })).toBeVisible();
  expect(scales.getByRole('heading', { name: 'Цена' })).toBeVisible();
  expect(scales.getAllByRole('definition').map(value => value.textContent)).toEqual([
    '0 ц/га', '2 ц/га', '8\u00a0000 ₽/т', '—',
  ]);
});

it('draws a donut whose slices allocate revenue between costs and remaining balance', () => {
  render(<EconomicsOverviewCharts {...calculation} revenue={1000} balance={500} seedCostTotal={200} fertilizerCostTotal={300} />);

  const chart = screen.getByRole('img', { name: /круговая диаграмма структуры расчёта/i });
  const slices = chart.querySelectorAll('.economics-overview__donut-segment');
  expect(Array.from(slices, slice => Number(slice.getAttribute('stroke-dasharray')?.split(' ')[0]))).toEqual([20, 30, 50]);
});

it('shows how much spending is covered by revenue when costs exceed it', () => {
  render(<EconomicsOverviewCharts {...calculation} />);

  const chart = screen.getByRole('img', { name: /круговая диаграмма структуры расчёта/i });
  const slices = chart.querySelectorAll('.economics-overview__donut-segment');
  expect(Array.from(slices, slice => Number(slice.getAttribute('stroke-dasharray')?.split(' ')[0]))).toEqual([100]);
  expect(slices[0]).toHaveClass('economics-overview__donut-segment--deficit');
  expect(screen.getByRole('region', { name: 'Структура расчёта' }).querySelector('.economics-overview__donut-center strong')).toHaveTextContent(/-1\s600 ₽/);
  expect(screen.getByText('Покрытие учтённых затрат выручкой')).toBeVisible();
});

it('changes deficit slices when revenue covers part of the costs', () => {
  render(<EconomicsOverviewCharts {...calculation} revenue={800} balance={-800} />);

  const chart = screen.getByRole('img', { name: /круговая диаграмма структуры расчёта/i });
  const slices = chart.querySelectorAll('.economics-overview__donut-segment');
  expect(Array.from(slices, slice => Number(slice.getAttribute('stroke-dasharray')?.split(' ')[0]))).toEqual([50, 50]);
  expect(slices[0]).toHaveClass('economics-overview__donut-segment--covered');
  expect(slices[1]).toHaveClass('economics-overview__donut-segment--deficit');
  expect(screen.getByRole('region', { name: 'Структура расчёта' })).toHaveTextContent('−700 ₽');
  expect(screen.getByRole('region', { name: 'Структура расчёта' })).toHaveTextContent('−900 ₽');
});

it('treats floating-point dust as zero', () => {
  render(<EconomicsOverviewCharts {...calculation} revenue={0.3} balance={-5.551115123125783e-17}
    seedCostTotal={0.1} fertilizerCostTotal={0.2} />);

  const chart = screen.getByRole('img', { name: /круговая диаграмма структуры расчёта/i });
  expect(chart.querySelectorAll('.economics-overview__donut-segment')).toHaveLength(2);
  expect(screen.getByRole('region', { name: 'Структура расчёта' })).not.toHaveTextContent('-0 ₽');
  expect(screen.getByText('Доли выручки')).toBeVisible();
});

it('keeps a genuine small residual as a separate slice', () => {
  render(<EconomicsOverviewCharts {...calculation} revenue={1.004} balance={0.004}
    seedCostTotal={1} fertilizerCostTotal={0} />);

  const chart = screen.getByRole('img', { name: /круговая диаграмма структуры расчёта/i });
  const slices = chart.querySelectorAll('.economics-overview__donut-segment');
  expect(slices).toHaveLength(2);
  expect(slices[1]).toHaveClass('economics-overview__donut-segment--residual');
  expect(Number(slices[1].getAttribute('stroke-dasharray')?.split(' ')[0])).toBeGreaterThan(0);
});

it('draws separate current and threshold columns with proportional heights', () => {
  render(<EconomicsOverviewCharts {...calculation} yieldPerHa={20} breakEvenYield={10} pricePerTon={8000} breakEvenPrice={4000} />);

  const yieldChart = screen.getByRole('img', { name: /столбчатая диаграмма урожайности/i });
  expect(Array.from(yieldChart.querySelectorAll('.economics-overview__column-fill'), bar => (bar as HTMLElement).style.height)).toEqual(['100%', '50%']);
  const priceChart = screen.getByRole('img', { name: /столбчатая диаграмма цены/i });
  expect(Array.from(priceChart.querySelectorAll('.economics-overview__column-fill'), bar => (bar as HTMLElement).style.height)).toEqual(['100%', '50%']);
});
