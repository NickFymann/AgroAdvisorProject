import type { Feature, MultiPolygon, Polygon, Position } from 'geojson';
import type { Point } from './types';

export type Region = Feature<Polygon | MultiPolygon, { attribution?: string; shapeName?: string }>;

function isRing(value: unknown): value is Position[] {
  if (!Array.isArray(value) || value.length < 4 || !value.every((p: unknown) =>
    Array.isArray(p) && Number.isFinite(p[0]) && Number.isFinite(p[1]))) return false;
  const first = value[0];
  const last = value[value.length - 1];
  return first[0] === last[0] && first[1] === last[1];
}

function isPolygon(value: unknown): value is Position[][] {
  return Array.isArray(value) && value.length > 0 && value.every(isRing);
}

export function isRegion(value: unknown): value is Region {
  if (!value || typeof value !== 'object' || !('type' in value) || value.type !== 'Feature' ||
      !('geometry' in value) || !value.geometry || typeof value.geometry !== 'object') return false;
  const geometry = value.geometry;
  if (!('coordinates' in geometry) || !('type' in geometry)) return false;
  const coords = geometry.coordinates;
  return geometry.type === 'Polygon' ? isPolygon(coords) :
    geometry.type === 'MultiPolygon' && Array.isArray(coords) && coords.length > 0 && coords.every(isPolygon);
}

function locateInRing({ lon, lat }: Point, ring: Position[]): 'inside' | 'outside' | 'boundary' {
  let inside = false;
  for (let i = 1; i < ring.length; i++) {
    const [ax, ay] = ring[i - 1];
    const [bx, by] = ring[i];
    const cross = (bx - ax) * (lat - ay) - (by - ay) * (lon - ax);
    if (cross === 0 && lon >= Math.min(ax, bx) && lon <= Math.max(ax, bx) &&
        lat >= Math.min(ay, by) && lat <= Math.max(ay, by)) return 'boundary';
    // Count crossings of an eastward ray, including only one end of each edge.
    if ((ay > lat) !== (by > lat) && (by > ay ? cross > 0 : cross < 0)) inside = !inside;
  }
  return inside ? 'inside' : 'outside';
}

export function regionCoversPoint(region: Region, point: Point): boolean {
  const geometry = region.geometry;
  const polygons = geometry.type === 'Polygon' ? [geometry.coordinates] : geometry.coordinates;
  return polygons.some(([outer, ...holes]) => {
    const position = locateInRing(point, outer);
    if (position === 'boundary') return true;
    return position === 'inside' && holes.every((hole) => locateInRing(point, hole) !== 'inside');
  });
}
