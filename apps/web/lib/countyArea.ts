// Is a position in the platform's county? Decided on the device, so checking a
// position does not send it anywhere. Same rule as outside_county() in
// apps/api/app/utils/geo.py.

const MARGIN_M = 500; // positioning error and the simplified outline

/** `boundary`: rings of [lon, lat]. Without one nothing counts as outside. */
export function outsideCounty(boundary: [number, number][][] | null | undefined, lat: number, lon: number): boolean {
  if (!boundary?.length) return false;
  const kx = 111320 * Math.cos((lat * Math.PI) / 180);
  const ky = 110574;
  let inside = false;
  let nearest = Infinity;
  for (const ring of boundary) {
    for (let i = 0, j = ring.length - 1; i < ring.length; j = i, i += 1) {
      const x1 = (ring[j][0] - lon) * kx, y1 = (ring[j][1] - lat) * ky;
      const x2 = (ring[i][0] - lon) * kx, y2 = (ring[i][1] - lat) * ky;
      if (y1 > 0 !== y2 > 0 && x1 - (y1 * (x2 - x1)) / (y2 - y1) > 0) inside = !inside;
      const dx = x2 - x1, dy = y2 - y1;
      const length = dx * dx + dy * dy;
      const t = length ? Math.max(0, Math.min(1, -(x1 * dx + y1 * dy) / length)) : 0;
      nearest = Math.min(nearest, Math.hypot(x1 + t * dx, y1 + t * dy));
    }
  }
  return !inside && nearest > MARGIN_M;
}
