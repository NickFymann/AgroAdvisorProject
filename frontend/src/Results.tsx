import { useId } from 'react';
import type { AdvisorResult, DemoSnapshot, Forecast, SourceStatus } from './types';
import { sourceReasonText } from './sourceReason';
import './Results.css';

type ResultsProps = {
  forecast?: Forecast | null;
  forecastStatus?: SourceStatus | null;
  demo?: DemoSnapshot;
  model?: AdvisorResult['model'];
};

const numberFormatter = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 2 });
function valueWithUnit(value: number | null, unit: string | null): string {
  return value === null ? 'Нет данных' : `${numberFormatter.format(value)}${unit ? ` ${unit}` : ''}`;
}

function isoDate(iso: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso);
  return match ? `${match[3]}.${match[2]}.${match[1]}` : iso;
}

function retrievedTime(iso: string, timeZone: string): string {
  const timestamp = new Date(iso);
  if (Number.isNaN(timestamp.getTime())) return iso;
  try {
    return new Intl.DateTimeFormat('ru-RU', {
      timeZone,
      day: '2-digit',
      month: '2-digit',
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    }).format(timestamp);
  } catch {
    return iso;
  }
}

function ForecastPanel({ forecast, forecastStatus }: { forecast?: Forecast | null; forecastStatus?: SourceStatus | null }) {
  const titleId = useId();
  const isDemo = /DEMO|ДЕМО/i.test(forecast?.source ?? forecastStatus?.source ?? '');
  const eyebrow = isDemo
    ? (forecast?.available || forecastStatus?.available
      ? 'Сохранённый демонстрационный прогноз' : 'Демонстрационные погодные данные')
    : forecast?.available ? 'Погода по выбранной точке' : 'Погодные данные';
  return (
    <section className="results-forecast" aria-labelledby={titleId}>
      <div className="results-forecast__header">
        <div>
          <p className="results__eyebrow">{eyebrow}</p>
          <h2 id={titleId}>Прогноз на 3 дня</h2>
        </div>
      </div>
      {!forecast && forecastStatus?.available && isDemo && forecastStatus.source && (
        <p className="results-forecast__message">Источник: {forecastStatus.source}</p>
      )}
      {!forecast ? (
        forecastStatus?.available === false ? (
          <div className="results-forecast__notice" role="status">
            <strong>Прогноз недоступен.</strong>
            {forecastStatus.reason && <p>{sourceReasonText(forecastStatus.reason)}</p>}
          </div>
        ) : forecastStatus?.available ? (
          <p className="results-forecast__message">
            {forecastStatus.partial ? 'Прогноз получен частично.' : 'Прогноз получен.'} Ожидаем итоговый ответ.
          </p>
        ) : <p className="results-forecast__message">Прогноз загружается.</p>
      ) : (
        <>
          {forecast.available && <p className="results-forecast__time">
            Получен: <time dateTime={forecast.retrieved_at}>{retrievedTime(forecast.retrieved_at, forecast.timezone)}</time>
            {' · '}{forecast.timezone}
          </p>}
          {!forecast.available ? (
            <div className="results-forecast__notice" role="status">
              <strong>Прогноз недоступен.</strong>
              {forecast.reason && <p>{sourceReasonText(forecast.reason)}</p>}
            </div>
          ) : (
            <>
              {forecast.partial && (
                <div className="results-forecast__notice" role="status">
                  <strong>Частичный прогноз.</strong> Некоторые значения отсутствуют.
                </div>
              )}
              <ul className="results-forecast__days">
                {forecast.days.map((day) => (
                  <li className="results-forecast__day" key={day.date}>
                    <h3>{isoDate(day.date)}</h3>
                    <dl>
                      <div><dt>Максимум</dt><dd>{valueWithUnit(day.temperature_max_c, forecast.temperature_unit)}</dd></div>
                      <div><dt>Минимум</dt><dd>{valueWithUnit(day.temperature_min_c, forecast.temperature_unit)}</dd></div>
                      <div><dt>Осадки</dt><dd>{valueWithUnit(day.precipitation_mm, forecast.precipitation_unit)}</dd></div>
                    </dl>
                  </li>
                ))}
              </ul>
            </>
          )}
        </>
      )}
    </section>
  );
}

export default function Results({ forecast, forecastStatus, demo, model }: ResultsProps) {
  return (
    <div className="results">
      {demo?.enabled && <aside className="results-demo" aria-label="Демонстрационные сохранённые данные">
        <strong>DEMO · Демонстрационные сохранённые данные</strong>
        <span>Дата снимка: {isoDate(demo.as_of)}</span>
        {model?.available === true
          ? <span>Ответ демонстрационной модели</span>
          : model?.available === false
            ? <span>Сводка по сохранённым данным</span>
            : null}
      </aside>}
      <ForecastPanel forecast={forecast} forecastStatus={forecastStatus} />
    </div>
  );
}
