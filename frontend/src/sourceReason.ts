const PUBLIC_REASONS: Record<string, string> = {
  nodata: 'Данных о почве для этой точки нет.',
  timeout: 'Время ожидания источника истекло.',
  provider_unavailable: 'Источник данных временно недоступен.',
  demo_point_not_in_fixture: 'Для выбранной точки нет демонстрационных данных.',
  no_data_at_point: 'Для этой точки нет данных источника.',
  no_matching_profiles: 'Подходящие записи справочника не найдены.',
  irrelevant_model_focus: 'Показана сводка по рассчитанным данным участка.',
  invalid_model_output: 'Не удалось проверить пояснение модели.',
  raster_unavailable: 'Почвенные данные сейчас недоступны.',
  manifest_unavailable: 'Почвенные данные сейчас недоступны.',
  raster_crs_missing: 'Почвенные данные сейчас недоступны.',
  outside_raster: 'Данных о почве для этой точки нет.',
};

const METRIC_NAMES: Record<string, string> = {
  temperature: 'температура',
  annual_precipitation: 'годовые осадки',
  soil_ph: 'кислотность почвы',
};

export function sourceReasonText(reason: string | null | undefined): string | null {
  if (!reason) return null;
  if (Object.hasOwn(PUBLIC_REASONS, reason)) return PUBLIC_REASONS[reason];
  const missingForecast = /^Missing forecast values for (\d{4}-\d{2}-\d{2})$/.exec(reason);
  if (missingForecast) return `В прогнозе нет значений на ${missingForecast[1]}.`;
  if (reason.startsWith('incomplete_climate_data')) return 'Климатические данные за базовый период неполны.';
  if (reason.startsWith('provider_error:')) return PUBLIC_REASONS.provider_unavailable;
  return 'Не удалось получить данные источника.';
}

export function readableSavedText(text: string): string {
  // Older saved replies combined the recommendation and the full provenance report.
  if (/^(Предварительное|Частичное) сравнение для точки /.test(text)) {
    const lines = text.split('\n').filter(line => !line.startsWith('Культуры:')).slice(1);
    const summary = lines.map(line => line.split(/ Период:| Глубина:| Источник | Основание окна:| Окно роста:/)[0])
      .map(line => line.split(';')[0].replace(/(\d+[,.]\d{3,})/g, n =>
        Number(n.replace(',', '.')).toLocaleString('ru-RU', { maximumFractionDigits: 1 })))
      .filter(line => line && !line.includes('://')).slice(0, 4);
    return summary.map(line => readableSavedText(line.replace(/\.+$/, '') + '.')).join('\n');
  }
  return text
    .replace(
      /Значение pH почвы недоступно:\s*([A-Za-z_][A-Za-z0-9_:]*)/g,
      (_match, code: string) => sourceReasonText(code) ?? 'Почвенные данные сейчас недоступны.',
    )
    .replace(
      /Недостаточно сопоставимых данных:\s*([a-z_]+(?:,\s*[a-z_]+)*)/g,
      (_match, codes: string) => {
        const names = codes.split(/,\s*/).map((code) =>
          Object.hasOwn(METRIC_NAMES, code) ? METRIC_NAMES[code] : null);
        return names.every((name) => name !== null)
          ? `Недостаточно сопоставимых данных: ${names.join(', ')}`
          : 'Недостаточно сопоставимых данных.';
      },
    );
}
