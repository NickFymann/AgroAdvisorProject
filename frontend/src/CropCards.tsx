import { useEffect, useState } from 'react';
import { getCrops } from './api';
import type { CropProfile, CropSelection } from './types';

export function selectedCropIds(selection?: CropSelection): string[] {
  const { recommendation_ids, care_advice } = selection ?? {};
  return [...new Set(recommendation_ids)].filter(id => !care_advice || Object.hasOwn(care_advice, id));
}

export function useCropDirectory(needed: boolean) {
  const [profiles, setProfiles] = useState<Map<string, CropProfile> | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!needed || profiles) return;
    const controller = new AbortController();
    setFailed(false);
    getCrops(controller.signal).then(crops => {
      if (!controller.signal.aborted) setProfiles(new Map(crops.map(crop => [crop.id, crop])));
    }).catch(() => {
      if (!controller.signal.aborted) setFailed(true);
    });
    return () => controller.abort();
  }, [needed, profiles, attempt]);

  return { profiles, failed, retry: () => setAttempt(n => n + 1) };
}

const conditions = [
  { metric: 'temperature', label: 'Температура роста', unit: ' °C' },
  { metric: 'annual_precipitation', label: 'Осадки за год', unit: ' мм' },
  { metric: 'soil_ph', label: 'pH почвы', unit: '' },
] as const;
const numbers = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 2 });

export default function CropCards({ selection, directory, onEconomics }: {
  selection?: CropSelection;
  directory: ReturnType<typeof useCropDirectory>;
  onEconomics?: (cropId: string) => void;
}) {
  const ids = selectedCropIds(selection);
  if (!ids.length) return null;
  const { profiles } = directory;
  if (!profiles) {
    return <div className="crop-cards-status" role="status">{directory.failed
      ? <>Не удалось загрузить карточки культур. <button type="button" onClick={directory.retry}>Попробовать ещё раз</button></>
      : 'Загружаем карточки культур…'}</div>;
  }

  const crops = ids.map(id => profiles.get(id)).filter(crop => crop !== undefined);
  if (!crops.length) return null;
  return <ul className="crop-cards" aria-label="Культуры из ответа">
    {crops.map(crop => {
      const available = conditions.flatMap(({ metric, label, unit }) => {
        const range = crop.optimal[metric];
        return range ? [{ label, value: range.map(n => numbers.format(n)).join('–') + unit }] : [];
      });
      return <li className="crop-card" key={crop.id}>
        <h3>{crop.name}</h3>
        {crop.form && <span className="crop-card-form">{crop.form} форма</span>}
        {available.length > 0 && <>
          <h4>Предпочтительные условия</h4>
          <dl>{available.map(({ label, value }) =>
            <div key={label}>
              <dt>{label}</dt>
              <dd>{value}</dd>
            </div>)}</dl>
        </>}
        <h4>Уход</h4>
        <p>{selection?.care_advice?.[crop.id]?.trim() || crop.care}</p>
        {onEconomics && <button className="crop-card__economics" type="button"
          aria-label={`Рассчитать экономику · ${crop.name}`} onClick={() => onEconomics(crop.id)}>
          Рассчитать экономику <span aria-hidden="true">↗</span>
        </button>}
      </li>;
    })}
  </ul>;
}
