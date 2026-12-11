import { cleanup, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import Results from './Results';
import type { Forecast } from './types';

const forecast: Forecast = {
  source: 'Open-Meteo',
  available: true,
  timezone: 'Europe/Moscow',
  retrieved_at: '2026-11-29T09:30:00Z',
  days: [
    { date: '2026-11-29', temperature_max_c: 10, temperature_min_c: 2, precipitation_mm: 0 },
    { date: '2026-11-30', temperature_max_c: null, temperature_min_c: null, precipitation_mm: null },
    { date: '2026-12-01', temperature_max_c: 8, temperature_min_c: -1, precipitation_mm: 3.4 },
  ],
  temperature_unit: '°C',
  precipitation_unit: 'mm',
  reason: 'Missing forecast values for 2026-11-30',
  partial: true,
};

afterEach(cleanup);

describe('Results', () => {
  it('dates the saved comparison and identifies the fixture model', () => {
    render(<Results
      demo={{ enabled: true, as_of: '2026-11-29', scenario: 'west_field' }}
      model={{ name: 'demo-fixture-model', available: true }} />);

    expect(screen.getByText(/демонстрационные сохранённые данные/i)).toBeTruthy();
    expect(screen.getByRole('complementary', { name: 'Демонстрационные сохранённые данные' }).textContent).toContain('DEMO');
    expect(screen.getByText(/29\.11\.2026/)).toBeTruthy();
    expect(screen.getByText(/демонстрационной модели/i)).toBeTruthy();
  });

  it('identifies a server explanation when the demo fixture model is unavailable', () => {
    render(<Results demo={{ enabled: true, as_of: '2026-11-29', scenario: 'west_field' }}
      model={{ name: 'demo-fixture-model', available: false, reason: 'irrelevant_model_focus' }} />);

    const banner = screen.getByRole('complementary', { name: 'Демонстрационные сохранённые данные' });
    expect(banner.textContent).toContain('29.11.2026');
    expect(banner.textContent).toContain('Сводка по сохранённым данным');
    expect(banner.textContent).not.toContain('Ответ: демонстрационной модели');
  });

  it('renders three dated forecast days while marking null values as missing', () => {
    render(<Results forecast={forecast} />);

    const region = screen.getByRole('region', { name: /прогноз на 3 дня/i });
    expect(within(region).getAllByRole('listitem')).toHaveLength(3);
    expect(within(region).getAllByText(/29\.11\.2026/).length).toBeGreaterThanOrEqual(1);
    expect(within(region).getByText(/30\.11\.2026/)).toBeTruthy();
    expect(within(region).getByText(/01\.12\.2026/)).toBeTruthy();
    expect(within(region).getByText(/12:30/)).toBeTruthy();
    expect(within(region).getByText(/0 mm/)).toBeTruthy();
    expect(within(region).getByText(/частичн/i)).toBeTruthy();
    expect(within(region).getAllByText(/нет данных/i).length).toBeGreaterThanOrEqual(3);
    expect(within(region).queryByRole('link')).toBeNull();
  });

  it('identifies a demonstration forecast as a saved Rostov snapshot for another field', () => {
    render(<Results forecast={{
      ...forecast,
      source: 'Open-Meteo (DEMO: снимок для Ростова-на-Дону, 47.235, 39.717)',
    }} />);

    const region = screen.getByRole('region', { name: /прогноз на 3 дня/i });
    expect(within(region).getByText(/сохранённый демонстрационный прогноз/i)).toBeTruthy();
    expect(within(region).queryByRole('link')).toBeNull();
    expect(within(region).queryByText(/погода по выбранной точке/i)).toBeNull();
  });

  it('shows an unavailable forecast without inventing daily values', () => {
    render(<Results forecast={{ ...forecast, available: false, partial: false, days: [], reason: '503 Service Unavailable' }} />);

    const region = screen.getByRole('region', { name: /прогноз на 3 дня/i });
    expect(within(region).getByText(/прогноз недоступен/i)).toBeTruthy();
    expect(within(region).getByText(/не удалось получить данные источника/i)).toBeTruthy();
    expect(within(region).queryByText(/503 Service Unavailable/)).toBeNull();
    expect(within(region).queryAllByRole('listitem')).toHaveLength(0);
  });

  it('explains a missing demonstration fixture without claiming that a forecast was retrieved', () => {
    render(<Results forecast={{
      ...forecast,
      source: 'Open-Meteo (DEMO fixture)',
      available: false,
      days: [],
      reason: 'demo_point_not_in_fixture',
    }} />);

    const region = screen.getByRole('region', { name: /прогноз на 3 дня/i });
    expect(within(region).getByText(/для выбранной точки нет демонстрационных данных/i)).toBeTruthy();
    expect(within(region).queryByText(/получен:/i)).toBeNull();
    expect(within(region).queryByText(/demo_point_not_in_fixture/)).toBeNull();
  });

  it('distinguishes a forecast still loading from a failed forecast', () => {
    render(<Results />);

    const region = screen.getByRole('region', { name: /прогноз на 3 дня/i });
    expect(within(region).getByText(/прогноз загружается/i)).toBeTruthy();
    expect(within(region).queryByText(/прогноз недоступен/i)).toBeNull();
  });

  it('waits for the final payload after the forecast source has succeeded', () => {
    render(<Results forecastStatus={{
      name: 'forecast', source: 'Open-Meteo', available: true,
    }} />);

    const region = screen.getByRole('region', { name: /прогноз на 3 дня/i });
    expect(within(region).getByText(/прогноз получен.*ожидаем итоговый ответ/i)).toBeTruthy();
    expect(within(region).queryByText(/прогноз загружается/i)).toBeNull();
  });

  it('shows a live forecast source failure before the final forecast payload exists', () => {
    render(<Results forecastStatus={{
      name: 'forecast', source: 'Open-Meteo', available: false, reason: 'timeout',
    }} />);

    const region = screen.getByRole('region', { name: /прогноз на 3 дня/i });
    expect(within(region).getByText(/прогноз недоступен/i)).toBeTruthy();
    expect(within(region).getByText(/время ожидания источника истекло/i)).toBeTruthy();
    expect(within(region).queryByText(/timeout/i)).toBeNull();
    expect(within(region).queryByText(/прогноз загружается/i)).toBeNull();
  });

  it('explains provider unavailability without exposing the source code', () => {
    render(<Results forecastStatus={{
      name: 'forecast', source: 'Open-Meteo', available: false, reason: 'provider_unavailable',
    }} />);

    const region = screen.getByRole('region', { name: /прогноз на 3 дня/i });
    expect(within(region).getByText(/источник данных временно недоступен/i)).toBeTruthy();
    expect(within(region).queryByText(/provider_unavailable/i)).toBeNull();
  });

});
