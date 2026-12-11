import { useEffect, useId, useRef, useState } from 'react';
import * as L from 'leaflet';
import { GeoJSON, MapContainer, Marker, TileLayer, useMap, useMapEvents } from 'react-leaflet';

import type { Point } from './types';
import { isRegion, regionCoversPoint, type Region } from './regionGeometry';

import 'leaflet/dist/leaflet.css';
import './MapPicker.css';

type Props = {
  chatId: string;
  point: Point | null;
  onChange: (point: Point) => void;
  disabled?: boolean;
  readOnly?: boolean;
};

const markerIcon = L.divIcon({
  className: 'map-picker__marker',
  html: '<span aria-hidden="true"></span>',
  iconSize: [20, 20],
  iconAnchor: [10, 10],
});

function MapClick({ onChange, disabled }: Pick<Props, 'onChange' | 'disabled'>) {
  useMapEvents({
    click(event) {
      if (!disabled) {
        onChange({ lat: event.latlng.lat, lon: event.latlng.lng });
      }
    },
  });
  return null;
}

function FitRegion({ region }: { region: Region }) {
  const map = useMap();
  useEffect(() => {
    const bounds = L.geoJSON(region).getBounds();
    if (bounds.isValid()) {
      map.fitBounds(bounds, { padding: [20, 20], animate: false });
    }
  }, [map, region]);
  return null;
}

function SyncMapView({ chatId, point, region }: Pick<Props, 'chatId' | 'point'> & { region: Region | null }) {
  const map = useMap();
  const previousChatId = useRef(chatId);
  useEffect(() => {
    const chatChanged = previousChatId.current !== chatId;
    previousChatId.current = chatId;
    if (!point && (!region || !chatChanged)) return;
    const zoomInProgress = map.getPane('mapPane')?.classList.contains('leaflet-zoom-anim');
    const showSelection = () => {
      if (point) {
        map.panInside([point.lat, point.lon], { padding: [24, 24] });
      } else if (region) {
        const bounds = L.geoJSON(region).getBounds();
        if (bounds.isValid()) map.fitBounds(bounds, { padding: [20, 20], animate: false });
      }
    };
    showSelection();
    // A zoom already in progress can finish after a chat switch and move the marker away again.
    if (!zoomInProgress) return;
    map.once('zoomend', showSelection);
    return () => { map.off('zoomend', showSelection); };
  }, [map, chatId, point?.lat, point?.lon, region]);
  return null;
}

export default function MapPicker({ chatId, point, onChange, disabled = false, readOnly = false }: Props) {
  const [region, setRegion] = useState<Region | null>(null);
  const [regionError, setRegionError] = useState(false);
  const [tileError, setTileError] = useState(false);
  const outsideDialog = useRef<HTMLDialogElement>(null);
  const warningTitle = useId();
  const warningText = useId();

  function selectPoint(candidate: Point) {
    if (!region) return;
    if (regionCoversPoint(region, candidate)) onChange(candidate);
    else outsideDialog.current?.showModal();
  }

  useEffect(() => {
    const controller = new AbortController();
    async function loadRegion() {
      try {
        const response = await fetch('/api/region', {
          credentials: 'same-origin',
          signal: controller.signal,
        });
        if (!response.ok) throw new Error('Region request failed');
        const data: unknown = await response.json();
        if (!isRegion(data)) throw new Error('Invalid region boundary');
        if (!controller.signal.aborted) setRegion(data);
      } catch {
        if (!controller.signal.aborted) setRegionError(true);
      }
    }
    void loadRegion();
    return () => controller.abort();
  }, []);

  return (
    <section className="map-picker" aria-label="Выбор точки в Ростовской области">
      {!disabled && !readOnly && <p className="map-picker__hint">Нажмите на карту, чтобы выбрать точку участка.</p>}
      <div className="map-picker__frame" aria-disabled={disabled || !region}>
        <MapContainer
          className="map-picker__canvas"
          center={[47.5, 40.1]}
          zoom={7}
          scrollWheelZoom
        >
          <TileLayer
            url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
            attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
            eventHandlers={{
              tileerror: () => setTileError(true),
              tileload: () => setTileError(false),
            }}
          />
          {region && <>
            <GeoJSON
              data={region}
              style={{ color: '#398233', weight: 3, fillColor: '#50b848', fillOpacity: 0.12 }}
            />
            <FitRegion region={region} />
          </>}
          {point && <Marker position={[point.lat, point.lon]} icon={markerIcon} />}
          <SyncMapView chatId={chatId} point={point} region={region} />
          <MapClick onChange={selectPoint} disabled={disabled || readOnly} />
        </MapContainer>
      </div>
      <dialog ref={outsideDialog} className="map-picker__dialog" role="alertdialog"
        aria-labelledby={warningTitle} aria-describedby={warningText}>
        <h3 id={warningTitle}>Точка вне Ростовской области</h3>
        <p id={warningText}>Выберите участок внутри выделенного контура на карте.</p>
        <button type="button" onClick={() => outsideDialog.current?.close()}>Закрыть</button>
      </dialog>
      {region === null && !regionError && <p role="status">Загружаем границу области…</p>}
      {(regionError || tileError) && (
        <p className="map-picker__error" role="alert">
          {regionError && 'Не удалось загрузить границу области. Обновите страницу, чтобы выбрать точку. '}
          {tileError && 'Подложка карты недоступна.'}
        </p>
      )}
      <output className="map-picker__coordinates" aria-live="polite">
        {point
          ? `Широта ${point.lat.toFixed(4)}°, долгота ${point.lon.toFixed(4)}°`
          : 'Точка не выбрана'}
      </output>
      {region?.properties?.attribution && (
        <p className="map-picker__credit">Граница: {region.properties.attribution}</p>
      )}
    </section>
  );
}
