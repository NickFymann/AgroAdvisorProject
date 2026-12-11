import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ReactNode } from 'react';

import MapPicker from './MapPicker';
import FieldCalendar from './FieldCalendar';
import { regionCoversPoint, type Region } from './regionGeometry';

const mapEvents = vi.hoisted(() => ({
  click: null as null | ((event: { latlng: { lat: number; lng: number } }) => void),
  zoomend: null as null | (() => void),
}));
const mapStatus = vi.hoisted(() => ({ zooming: false }));
const mapNavigation = vi.hoisted(() => ({
  fitBounds: vi.fn(),
  panInside: vi.fn(),
  once: vi.fn(),
  off: vi.fn(),
  getPane: vi.fn(() => ({ classList: {
    contains: (name: string) => name === 'leaflet-zoom-anim' && mapStatus.zooming,
  } })),
}));

vi.mock('react-leaflet', async () => {
  const React = await import('react');
  return {
    MapContainer: ({ children }: { children: ReactNode }) =>
      React.createElement('div', { 'aria-label': 'Карта', role: 'group' }, children,
        React.createElement('button', {
          type: 'button',
          onClick: () => mapEvents.click?.({ latlng: { lat: 47.2357, lng: 39.7015 } }),
        }, 'Выбрать точку на карте'),
        React.createElement('button', {
          type: 'button',
          onClick: () => { const callback = mapEvents.zoomend; mapEvents.zoomend = null; callback?.(); },
        }, 'Завершить масштабирование')),
    TileLayer: ({ eventHandlers }: { eventHandlers?: {
      tileerror?: () => void;
      load?: () => void;
      tileload?: () => void;
    } }) => React.createElement('div', null,
      React.createElement('button', {
        type: 'button',
        onClick: () => eventHandlers?.tileerror?.(),
      }, 'Сбой подложки'),
      React.createElement('button', {
        type: 'button',
        onClick: () => eventHandlers?.load?.(),
      }, 'Все плитки обработаны'),
      React.createElement('button', {
        type: 'button',
        onClick: () => eventHandlers?.tileload?.(),
      }, 'Плитка загружена')),
    GeoJSON: ({ data }: { data: { properties: { shapeName: string } } }) =>
      React.createElement('div', {
        role: 'img',
        'aria-label': `Контур ${data.properties.shapeName}`,
      }),
    Marker: () => null,
    useMap: () => mapNavigation,
    useMapEvents: (handlers: typeof mapEvents) => {
      mapEvents.click = handlers.click;
      return null;
    },
  };
});

const region = {
  type: 'Feature',
  properties: { shapeName: 'Ростовской области' },
  geometry: {
    type: 'Polygon',
    coordinates: [[[39, 47], [40, 47], [40, 48], [39, 47]]],
  },
};

function respondWithRegion(boundary: unknown = region) {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
    ok: true,
    json: async () => boundary,
  }));
}

beforeEach(() => {
  mapEvents.click = null;
  mapEvents.zoomend = null;
  mapStatus.zooming = false;
  mapNavigation.fitBounds.mockReset();
  mapNavigation.panInside.mockReset();
  mapNavigation.once.mockClear();
  mapNavigation.off.mockClear();
  mapNavigation.getPane.mockClear();
  mapNavigation.once.mockImplementation((name: string, handler: () => void) => {
    if (name === 'zoomend') mapEvents.zoomend = handler;
  });
  mapNavigation.off.mockImplementation((name: string, handler: () => void) => {
    if (name === 'zoomend' && mapEvents.zoomend === handler) mapEvents.zoomend = null;
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('MapPicker', () => {
  it('accepts both parts and their boundaries and excludes holes and gaps', () => {
    const boundary: Region = {
      type: 'Feature', properties: region.properties,
      geometry: { type: 'MultiPolygon', coordinates: [
        [
          [[0, 0], [8, 0], [8, 8], [0, 8], [0, 0]],
          [[3, 3], [3, 5], [5, 5], [5, 3], [3, 3]],
        ],
        [[[10, 0], [12, 0], [12, 2], [10, 0]]],
      ] },
    };
    for (const [lat, lon] of [[1, 2], [4, 3], [0, 0], [1, 11], [1, 11.5]]) {
      expect(regionCoversPoint(boundary, { lat, lon })).toBe(true);
    }
    for (const [lat, lon] of [[4, 4], [1, 9], [9, 0]]) {
      expect(regionCoversPoint(boundary, { lat, lon })).toBe(false);
    }
  });

  it('passes a clicked point to the parent and shows the selected coordinates', async () => {
    respondWithRegion();
    const onChange = vi.fn();
    const { rerender } = render(<MapPicker chatId="first" point={null} onChange={onChange} />);

    await screen.findByRole('img', { name: 'Контур Ростовской области' });
    fireEvent.click(screen.getByRole('button', { name: 'Выбрать точку на карте' }));
    expect(onChange).toHaveBeenCalledWith({ lat: 47.2357, lon: 39.7015 });

    rerender(<MapPicker chatId="first" point={{ lat: 47.2357, lon: 39.7015 }} onChange={onChange} />);
    expect(screen.getByText(/47\.2357.*39\.7015/)).not.toBeNull();

    rerender(<MapPicker chatId="first" point={null} onChange={onChange} disabled />);
    fireEvent.click(screen.getByRole('button', { name: 'Выбрать точку на карте' }));
    expect(onChange).toHaveBeenCalledTimes(1);
  });

  it('moves an already mounted map to a distant point selected from another chat', async () => {
    respondWithRegion();
    const pointA = { lat: 47.2357, lon: 39.7015 };
    const pointB = { lat: 48.9876, lon: 42.3456 };
    const onChange = vi.fn();
    const { rerender } = render(<MapPicker chatId="first" point={pointA} onChange={onChange} />);

    await screen.findByRole('img', { name: 'Контур Ростовской области' });
    await waitFor(() => expect(mapNavigation.fitBounds).toHaveBeenCalled());
    mapNavigation.panInside.mockClear();

    mapStatus.zooming = true;
    rerender(<MapPicker chatId="second" point={pointB} onChange={onChange} />);

    expect(mapNavigation.panInside.mock.calls.at(-1)?.[0]).toEqual([48.9876, 42.3456]);
    expect(screen.getByText(/48\.9876.*42\.3456/)).not.toBeNull();
    const zoomHandler = mapNavigation.once.mock.calls.at(-1)?.[1] as (() => void) | undefined;
    expect(mapNavigation.once.mock.calls.at(-1)?.[0]).toBe('zoomend');
    mapNavigation.panInside.mockClear();
    zoomHandler?.();
    expect(mapNavigation.panInside.mock.calls.at(-1)?.[0]).toEqual([48.9876, 42.3456]);
  });

  it('does not pull the map back on a later zoom when no zoom was active at selection', async () => {
    respondWithRegion();
    const { rerender } = render(<MapPicker chatId="first" point={{ lat: 47.2357, lon: 39.7015 }} onChange={vi.fn()} />);
    await screen.findByRole('img', { name: 'Контур Ростовской области' });
    rerender(<MapPicker chatId="second" point={{ lat: 48.9876, lon: 42.3456 }} onChange={vi.fn()} />);

    mapNavigation.panInside.mockClear();
    fireEvent.click(screen.getByRole('button', { name: 'Завершить масштабирование' }));
    expect(mapNavigation.panInside).not.toHaveBeenCalled();
  });

  it('shows the same selected point again after switching chats', async () => {
    respondWithRegion();
    const point = { lat: 47.2357, lon: 39.7015 };
    const onChange = vi.fn();
    const { rerender } = render(<MapPicker chatId="first" point={point} onChange={onChange} />);

    await screen.findByRole('img');
    mapNavigation.panInside.mockClear();
    rerender(<MapPicker chatId="second" point={point} onChange={onChange} />);

    expect(mapNavigation.panInside).toHaveBeenCalledWith([point.lat, point.lon], { padding: [24, 24] });
  });

  it('shows the region after switching to an empty chat', async () => {
    respondWithRegion();
    const onChange = vi.fn();
    const { rerender } = render(<MapPicker chatId="first" point={{ lat: 47.2357, lon: 39.7015 }} onChange={onChange} />);

    await screen.findByRole('img');
    await waitFor(() => expect(mapNavigation.fitBounds).toHaveBeenCalled());
    mapNavigation.fitBounds.mockClear();
    rerender(<MapPicker chatId="empty" point={null} onChange={onChange} />);

    expect(mapNavigation.fitBounds).toHaveBeenCalledTimes(1);
  });

  it('keeps the selected point view when the boundary arrives later', async () => {
    let viewport = 'initial';
    let finishScheduledFit = () => {};
    mapNavigation.fitBounds.mockImplementation((_bounds: unknown, options?: { animate?: boolean }) => {
      if (options?.animate === false) viewport = 'region';
      else finishScheduledFit = () => { viewport = 'region'; };
    });
    mapNavigation.panInside.mockImplementation(() => { viewport = 'point'; });
    let resolveRegion!: () => void;
    const gate = new Promise<void>((resolve) => { resolveRegion = resolve; });
    vi.stubGlobal('fetch', vi.fn(async () => {
      await gate;
      return { ok: true, json: async () => region };
    }));
    const point = { lat: 47.2357, lon: 39.7015 };
    render(<MapPicker chatId="first" point={point} onChange={vi.fn()} />);

    expect(mapNavigation.panInside).toHaveBeenCalledWith([point.lat, point.lon], { padding: [24, 24] });
    resolveRegion();
    await screen.findByRole('img');
    finishScheduledFit();

    expect(viewport).toBe('point');
  });

  it('keeps the fetched boundary visible when map tiles fail', async () => {
    respondWithRegion();
    render(<MapPicker chatId="first" point={null} onChange={vi.fn()} />);

    await screen.findByRole('img', { name: 'Контур Ростовской области' });
    fireEvent.click(screen.getByRole('button', { name: 'Сбой подложки' }));
    fireEvent.click(screen.getByRole('button', { name: 'Все плитки обработаны' }));

    expect(screen.getByRole('img', { name: 'Контур Ростовской области' })).not.toBeNull();
    expect(screen.getByRole('alert').textContent).toMatch(/подложк/i);
  });

  it('reports a boundary loading failure accessibly', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('offline')));
    const onChange = vi.fn();
    render(<MapPicker chatId="first" point={null} onChange={onChange} />);

    fireEvent.click(screen.getByRole('button', { name: 'Выбрать точку на карте' }));
    expect((await screen.findByRole('alert')).textContent).toMatch(/границ/i);
    fireEvent.click(screen.getByRole('button', { name: 'Выбрать точку на карте' }));
    expect(onChange).not.toHaveBeenCalled();
  });

  it('blocks selection if the boundary has no valid polygon rings', async () => {
    respondWithRegion({ ...region, geometry: { type: 'Polygon', coordinates: [[]] } });
    const onChange = vi.fn();
    render(<MapPicker chatId="first" point={null} onChange={onChange} />);
    expect((await screen.findByRole('alert')).textContent).toMatch(/границ/i);
    fireEvent.click(screen.getByRole('button', { name: 'Выбрать точку на карте' }));
    expect(onChange).not.toHaveBeenCalled();
  });

  it('only lets the field calendar save a point inside the region', async () => {
    const savedField = { id: 'north', name: 'Северное поле', point: { lat: 47.2357, lon: 39.7015 }, plantings: [] };
    vi.stubGlobal('fetch', vi.fn(async (path: string, init?: RequestInit) => {
      if (path === '/api/region') return Response.json(region);
      if (path === '/api/fields' && init?.method === 'POST') {
        const { point } = JSON.parse(String(init.body));
        if (point.lat === savedField.point.lat && point.lon === savedField.point.lon) {
          return Response.json(savedField, { status: 201 });
        }
        return Response.json({ detail: 'Unexpected point' }, { status: 400 });
      }
      if (path === '/api/fields' || path === '/api/crops') return Response.json([]);
      return Response.json({ detail: 'Unexpected request' }, { status: 400 });
    }));

    render(<FieldCalendar csrf="session" />);
    await screen.findByRole('img', { name: 'Контур Ростовской области' });
    const dialog = screen.getByRole<HTMLDialogElement>('alertdialog', { hidden: true });
    // jsdom does not implement modal dialog methods.
    dialog.showModal = () => { dialog.open = true; };
    dialog.close = () => { dialog.open = false; };
    act(() => mapEvents.click?.({ latlng: { lat: 55, lng: 39.7 } }));

    const warning = screen.getByRole('alertdialog', { name: 'Точка вне Ростовской области' });
    expect(screen.getByRole('button', { name: 'Сохранить поле' })).toHaveProperty('disabled', true);
    fireEvent.click(within(warning).getByRole('button', { name: 'Закрыть' }));
    fireEvent.click(screen.getByRole('button', { name: 'Выбрать точку на карте' }));
    fireEvent.click(screen.getByRole('button', { name: 'Сохранить поле' }));

    await screen.findByRole('heading', { name: 'Северное поле' });
    fireEvent.click(screen.getByRole('button', { name: 'Карта поля' }));
    await screen.findByRole('img', { name: 'Контур Ростовской области' });
    act(() => mapEvents.click?.({ latlng: { lat: 55, lng: 39.7 } }));
    expect(screen.queryByRole('alertdialog')).toBeNull();
    expect(screen.getByText(/47\.2357.*39\.7015/)).toBeTruthy();
  });
});
