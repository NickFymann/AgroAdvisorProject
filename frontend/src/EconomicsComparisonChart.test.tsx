import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import EconomicsComparisonChart, { type EconomicsComparisonRow } from './EconomicsComparisonChart';

const rows: EconomicsComparisonRow[] = [
  { cropId: 'wheat', name: 'Пшеница', revenue: 850, balance: 500 },
  { cropId: 'corn', name: 'Кукуруза', revenue: 700, balance: -200 },
  { cropId: 'barley', name: 'Ячмень', revenue: 550, balance: 400 },
  { cropId: 'rye', name: 'Рожь', revenue: 600, balance: 300 },
];

afterEach(cleanup);

describe('EconomicsComparisonChart', () => {
  it('immediately compares the selected crop with one distinct crop in horizontal metric groups', () => {
    render(<EconomicsComparisonChart selectedCropId="wheat" rows={[...rows, rows[1]]} />);

    const chart = screen.getByRole('region', { name: 'Сравнение культур' });
    const first = within(chart).getByRole('combobox', { name: 'Сравнить с культурой 1' });
    expect(first).toHaveValue('corn');
    expect(within(chart).getAllByRole('combobox')).toHaveLength(1);
    expect(within(first).queryByRole('option', { name: 'Пшеница' })).toBeNull();
    expect(within(first).getAllByRole('option', { name: 'Кукуруза' })).toHaveLength(1);
    expect(within(chart).getByRole('button', { name: 'Добавить культуру для сравнения' })).toBeEnabled();
    const revenue = within(chart).getByRole('group', { name: 'Выручка' });
    expect(within(revenue).getByText('850 ₽')).toBeVisible();
    expect(within(revenue).getByText('700 ₽')).toBeVisible();
    const balance = within(chart).getByRole('group', { name: 'Остаток после учтённых затрат' });
    expect(within(balance).getByText('-200 ₽')).toBeVisible();
    expect(chart).not.toHaveTextContent('₽/га');
  });

  it('adds a second distinct crop on plus and lets the user change or remove it', () => {
    render(<EconomicsComparisonChart selectedCropId="wheat" rows={rows} />);

    fireEvent.click(screen.getByRole('button', { name: 'Добавить культуру для сравнения' }));
    const first = screen.getByRole('combobox', { name: 'Сравнить с культурой 1' });
    const second = screen.getByRole('combobox', { name: 'Сравнить с культурой 2' });
    expect(first).toHaveValue('corn');
    expect(second).toHaveValue('barley');
    expect(within(second).queryByRole('option', { name: 'Кукуруза' })).toBeNull();
    expect(within(first).queryByRole('option', { name: 'Ячмень' })).toBeNull();
    expect(screen.getByRole('group', { name: 'Выручка' })).toHaveTextContent('550 ₽');

    fireEvent.change(second, { target: { value: 'rye' } });
    expect(screen.getByRole('group', { name: 'Выручка' })).toHaveTextContent('600 ₽');
    expect(screen.getByRole('group', { name: 'Выручка' })).not.toHaveTextContent('550 ₽');

    fireEvent.click(screen.getByRole('button', { name: 'Убрать вторую культуру' }));
    expect(screen.getAllByRole('combobox')).toHaveLength(1);
    expect(screen.getByRole('group', { name: 'Выручка' })).not.toHaveTextContent('600 ₽');
  });

  it('replaces a comparison when that crop becomes selected and preserves another valid comparison', () => {
    const { rerender } = render(<EconomicsComparisonChart selectedCropId="wheat" rows={rows} />);
    const first = screen.getByRole('combobox', { name: 'Сравнить с культурой 1' });
    fireEvent.click(screen.getByRole('button', { name: 'Добавить культуру для сравнения' }));
    const second = screen.getByRole('combobox', { name: 'Сравнить с культурой 2' });

    rerender(<EconomicsComparisonChart selectedCropId="corn" rows={rows} />);
    expect(first).toHaveValue('wheat');
    expect(second).toHaveValue('barley');
    expect(screen.getByRole('group', { name: 'Выручка' })).toHaveTextContent('850 ₽');

    rerender(<EconomicsComparisonChart selectedCropId="wheat" rows={rows} />);
    expect(first).toHaveValue('corn');
    expect(second).toHaveValue('barley');
  });

  it('shows an empty state when the selected crop has no finite comparison data', () => {
    render(<EconomicsComparisonChart selectedCropId="wheat" rows={[
      { ...rows[0], balance: Number.NaN }, rows[1],
    ]} />);

    const chart = screen.getByRole('region', { name: 'Сравнение культур' });
    expect(within(chart).getByText('Нет данных для сравнения выбранной культуры.')).toBeInTheDocument();
    expect(within(chart).queryByRole('combobox')).toBeNull();
  });

  it('does not offer a second crop when only one alternative exists', () => {
    render(<EconomicsComparisonChart selectedCropId="wheat" rows={rows.slice(0, 2)} />);
    expect(screen.getByRole('button', { name: 'Добавить культуру для сравнения' })).toBeDisabled();
  });

  it('keeps the remaining crop when comparison data narrows to one alternative', () => {
    const { rerender } = render(<EconomicsComparisonChart selectedCropId="wheat" rows={rows} />);
    fireEvent.click(screen.getByRole('button', { name: 'Добавить культуру для сравнения' }));
    const second = screen.getByRole('combobox', { name: 'Сравнить с культурой 2' });
    fireEvent.change(second, { target: { value: 'rye' } });
    fireEvent.change(second, { target: { value: 'barley' } });

    rerender(<EconomicsComparisonChart selectedCropId="wheat" rows={[rows[0], rows[2]]} />);
    expect(screen.getByRole('combobox', { name: 'Сравнить с культурой 1' })).toHaveValue('barley');
    expect(screen.getAllByRole('combobox')).toHaveLength(1);
    expect(screen.getByRole('group', { name: 'Выручка' })).toHaveTextContent('550 ₽');
  });

  it('draws large positive and negative totals on opposite sides of zero', () => {
    render(<EconomicsComparisonChart selectedCropId="wheat" rows={[
      { ...rows[0], balance: 1e308 },
      { ...rows[1], balance: -1e308 },
    ]} />);

    const balance = screen.getByRole('group', { name: 'Остаток после учтённых затрат' });
    const [positive, negative] = balance.querySelectorAll('.economics-comparison__bar');
    expect(positive).toHaveStyle({ left: '50%', width: '50%' });
    expect(negative).toHaveStyle({ left: '0%', width: '50%' });
  });
});
