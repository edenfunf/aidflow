import type { MapFeature } from "./types";
import { townName } from "./portalFilters";
import { CATEGORY_LABEL } from "./labels";

// Group by distance on screen, not rounded coordinates. Check adjacent cells
// as well so two pins a pixel apart across a cell boundary stay together.
export function pinGroups<T>(items: T[], project: (item: T) => { x: number; y: number }, radius = 52) {
  type Group = { x: number; y: number; items: T[] };
  const cells = new Map<string, Group[]>();
  const groups: T[][] = [];
  for (const item of items) {
    const { x, y } = project(item);
    const col = Math.floor(x / radius), row = Math.floor(y / radius);
    let nearest: Group | undefined;
    let distance = radius;
    for (let i = -1; i <= 1; i++) {
      for (let j = -1; j <= 1; j++) {
        const bucket = cells.get([col + i, row + j].join(","));
        if (!bucket) continue;
        for (const group of bucket) {
          const d = Math.hypot(x - group.x, y - group.y);
          if (d <= distance) { nearest = group; distance = d; }
        }
      }
    }
    if (nearest) nearest.items.push(item);
    else {
      const key = [col, row].join(",");
      const group = { x, y, items: [item] };
      const bucket = cells.get(key) ?? [];
      bucket.push(group);
      cells.set(key, bucket);
      groups.push(group.items);
    }
  }
  return groups;
}

function categoryCaption(feature: GeoJSON.Feature): string {
  const p = feature.properties;
  return p?.category_label || CATEGORY_LABEL[p?.category] || "其他";
}

export function groupCaption(group: GeoJSON.Feature[]) {
  return [...new Set(group.map(categoryCaption))].join("\n");
}

// A map group is temporary. Its number counts cases, never reporters.
export function consoleGroup(group: GeoJSON.Feature[]) {
  const urgent = group.some(row => row.properties?.critical === 1);
  const counts = new Map<string, number>();
  for (const row of group) {
    const name = categoryCaption(row);
    counts.set(name, (counts.get(name) ?? 0) + 1);
  }
  const types = [...counts].sort((a, b) => b[1] - a[1]);
  const showSplit = types.length > 1 && group.length !== types.length;
  const caption = types.map(([name, n]) => showSplit ? `${name} ${n} 件` : name);
  return {
    caseCount: group.length,
    category_label: caption.join("\n"),
    critical: urgent ? 1 : 0,
    title: `${group.length} 件災情，${urgent ? "含極高風險，" : ""}${types.map(([name, n]) => `${name} ${n} 件`).join("、")}`,
    status_label: "點選查看各案",
  };
}

// A case, a cluster and its reports can share public coordinates. One copy
// of each category is enough at that point, including at county zoom.
export function reportCaptions(
  cases: GeoJSON.Feature[], reports: GeoJSON.Feature[],
  project: (coordinates: [number, number]) => { x: number; y: number },
  width: number, height: number,
) {
  const coordinates = (f: GeoJSON.Feature) => (f.geometry as GeoJSON.Point).coordinates as [number, number];
  const key = (f: GeoJSON.Feature) => coordinates(f).join(",") + ":" + categoryCaption(f);
  const seen = new Set(cases.map(key));
  // Staff see precise coordinates. A case can be a few pixels away from
  // its own reports. Reuse the case caption until zoom separates them.
  const parents = new Map<string, GeoJSON.Feature>();
  for (const row of cases) {
    if (row.properties?.case_id) parents.set(row.properties.case_id, row);
  }
  const points = [];
  for (const feature of reports) {
    const id = key(feature);
    if (seen.has(id)) continue;
    const position = coordinates(feature);
    const { x, y } = project(position);
    if (x < -12 || x > width + 12 || y < -12 || y > height + 12) continue;
    const parent = parents.get(feature.properties?.case_id);
    if (parent && categoryCaption(parent) === categoryCaption(feature)) {
      const point = project(coordinates(parent));
      if (Math.hypot(point.x - x, point.y - y) < 24) continue;
    }
    seen.add(id);
    points.push({ feature, position, x, y });
  }
  return pinGroups(points, point => point, 24).map(group => ({
    position: group[0].position,
    text: groupCaption(group.map(point => point.feature)),
  }));
}

export interface PinLabelBox {
  x: number; y: number; width: number; height: number;
  labelWidth: number; labelHeight: number;
  /** Vertical distance from the top to the centre of a console pin's head. */
  head?: number;
}

// Positions are in screen pixels. Keep the tip fixed and move only its caption.
// At a crowded bend in the map the caption may fit better below the pin.
export function pinLabelOffsets(
  pins: PinLabelBox[], mapWidth: number, mapHeight = Infinity,
  overlays: { left: number; right: number; top: number; bottom: number }[] = [],
) {
  const occupied = pins.map(p => ({
    left: p.x - p.width / 2, right: p.x + p.width / 2, top: p.y, bottom: p.y + p.height,
  }));
  occupied.push(...overlays);
  const offsets: { x: number; y: number; side?: boolean }[] = pins.map(() => ({ x: 0, y: 0 }));
  const visible = pins.map((p, i) => ({...p, i})).filter(p =>
    p.x + p.width / 2 >= 0 && p.x - p.width / 2 <= mapWidth && p.y + p.height >= 0 && p.y <= mapHeight);
  // Place the tall, clickable case pins before secondary report captions.
  visible.sort((a,b) => Number(b.height > 24) - Number(a.height > 24) || a.y - b.y || a.x - b.x);
  for (const p of visible) {
    // Geometry without a caption still reserves space.
    if (!p.labelWidth || !p.labelHeight) continue;
    const half = p.labelWidth / 2;
    const clamp = (x: number) => Math.max(half + 6, Math.min(mapWidth - half - 6, x));
    const center = clamp(p.x);
    offsets[p.i].x = center - p.x;
    const below = p.height + p.labelHeight + 6;
    const step = p.labelHeight + 5;
    const shifts = [0, -step, below, -2 * step, below + step, below + 2 * step];
    // Try close positions first. A second pass allows a longer leader when
    // several categories occupy the same small area on a phone.
    const fallback = shifts.flatMap(dy => [dy, dy + (dy > 0 ? 1 : -1) * step / 2]);
    for (const panel of overlays) {
      const abovePanel = panel.top - p.y - 2;
      const belowPanel = panel.bottom - p.y + p.labelHeight + 8;
      if (abovePanel < 0 && abovePanel >= -180) fallback.push(abovePanel, abovePanel - step);
      if (belowPanel > below && belowPanel - below <= 180) fallback.push(belowPanel, belowPanel + step);
    }
    for (const [index, dy] of [...shifts, ...fallback].entries()) {
      // In a column of pins, try the free space beside the head before
      // drawing a long vertical leader through another case's count.
      if (index === 1 && p.head !== undefined) {
        const mid = p.y + p.head;
        const gap = p.width / 2 + 8 + half;
        const sides = [p.x + gap, p.x - gap].filter(x => x >= half + 6 && x <= mapWidth - half - 6);
        const beside = sides.flatMap(x => {
          const obstacles = occupied.filter(b => b.right + 4 > x - half && b.left < x + half + 4);
          const tops = [mid - p.labelHeight / 2, ...obstacles.flatMap(b => [b.bottom + 5, b.top - p.labelHeight - 5])];
          return tops.filter(t => t >= 4 && t + p.labelHeight <= mapHeight - 4 &&
            Math.abs(t + p.labelHeight / 2 - mid) <= p.height / 2 &&
            obstacles.every(b => t >= b.bottom + 4 || t + p.labelHeight + 4 <= b.top)
          ).map(top => ({ x, top, distance: Math.abs(top + p.labelHeight / 2 - mid) }));
        }).sort((a, b) => a.distance - b.distance)[0];
        if (beside) {
          const { x, top } = beside;
          offsets[p.i] = { x: x - p.x, y: top - p.y + p.labelHeight + 3, side: true };
          occupied.push({left:x-half, right:x+half, top, bottom:top+p.labelHeight});
          break;
        }
      }
      const top = p.y - p.labelHeight - 3 + dy;
      if (top < 4 || top + p.labelHeight > mapHeight - 4) continue;
      const others = occupied.filter((b, i) => i !== p.i && b.bottom + 4 > top && b.top < top + p.labelHeight + 4);
      const choices = [center, ...others.flatMap(b => [clamp(b.left - half - 5), clamp(b.right + half + 5)])];
      choices.sort((a,b) => Math.abs(a-center) - Math.abs(b-center));
      const reach = index < shifts.length ? half + 16 : half + 100;
      const x = choices.find(c => Math.abs(c-center) <= reach &&
        others.every(b => c + half + 4 <= b.left || c - half - 4 >= b.right));
      if (x === undefined) continue;
      offsets[p.i] = { x: Math.round(x - p.x), y: dy };
      occupied.push({left:x-half, right:x+half, top, bottom:top+p.labelHeight});
      break;
    }
  }
  return offsets;
}

// A pin normally stacks its caption above the round head. In a short
// viewport put the caption to one side so the stem still has a visible tip.
type LocationGroup = { x: number; y: number; rows: MapFeature[] };
export type ScreenBox = { left: number; right: number; top: number; bottom: number };
const headSpace = 48;
const shortHeight = 52;
export const publicPinHeight = (font: number) => Math.ceil(font * 1.35) + 6 + 66;

function clearsControls(x: number, y: number, width: number, height: number, overlays: ScreenBox[]) {
  return overlays.every(r => x + width + 8 <= r.left || x >= r.right + 8 ||
    y + height + 6 <= r.top || y >= r.bottom + 8);
}

function markerBox(group: LocationGroup, width: number, height: number, overlays: ScreenBox[], font: number,
  side?: "left" | "right") {
  const { rows, x, y } = group;
  const first = rows.find(row => row.properties.severity === "critical") ?? rows[0];
  const urgent = first.properties.severity === "critical";
  const singleCategory = rows.every(row => row.properties.category === first.properties.category);
  const sameTown = rows.every(row => townName(row) === townName(first));
  const [lon, lat] = first.geometry.coordinates;
  const samePoint = rows.length > 1 && rows.every(({ geometry: g }) => g.coordinates[0] === lon && g.coordinates[1] === lat);
  const text = singleCategory ? categoryCaption(first) : samePoint ? "多種災情" : sameTown ? townName(first)
    : first.properties.layer === "incident_cases" ? "災情" : first.properties.layer === "report_clusters" ? "待確認" : "通報";

  const stacked = publicPinHeight(font);
  const inset = Math.max(0, ...overlays.filter(r => r.top <= 0 && r.right >= width && r.left <= 0).map(r => r.bottom));
  const compact = !!side || height < 245 || y < inset + stacked + 7;
  const pinHeight = compact ? shortHeight : stacked;
  const labelWidth = Math.min(width - 16, Math.max(56, Math.ceil(font * text.length) + (compact ? headSpace + 14 : 16)));
  const clampX = (v: number) => Math.max(8, Math.min(width - labelWidth - 8, v));
  const clampY = (v: number) => Math.max(8, Math.min(height - pinHeight - 6, v));
  const cy = y - pinHeight;
  // Test both sides of a short pin before shifting its head off the anchor.
  const offsets = compact ? [headSpace / 2, labelWidth - headSpace / 2] : [labelWidth / 2];
  if (side === "left") offsets.reverse();
  let left = 0, top = 0, head = offsets[0], best = Infinity;
  for (const offset of offsets) {
    const cx = x - offset;
    const xs = [clampX(cx), ...overlays.flatMap(r => [clampX(r.left - labelWidth - 8), clampX(r.right + 8)])];
    const ys = [clampY(cy), ...overlays.flatMap(r => [clampY(r.top - pinHeight - 6), clampY(r.bottom + 8)])];
    for (const l of xs) for (const t of ys) {
      const distance = Math.hypot(l - cx, t - cy);
      if (distance < best && clearsControls(l, t, labelWidth, pinHeight, overlays)) {
        left = l; top = t; head = offset; best = distance;
      }
    }
    if (!best) break;
  }
  if (!Number.isFinite(best)) { left = clampX(x - head); top = clampY(cy); }
  return { ...group, text, urgent, samePoint, left, top, width: labelWidth, height: pinHeight, compact, head };
}

type PublicPin = ReturnType<typeof markerBox>;
function overlaps(a: PublicPin, b: PublicPin) {
  return a.top < b.top + b.height + 10 && b.top < a.top + a.height + 10 &&
    a.left < b.left + b.width + 10 && b.left < a.left + a.width + 10;
}

export function publicMarkers(
  features: MapFeature[], project: (coordinates: [number, number]) => { x: number; y: number },
  width: number, height: number,
  overlays: ScreenBox[] = [{ left: width - 58, right: width, top: height - 192, bottom: height }],
  font = 17,
) {
  const locations = new Map<string, LocationGroup>();
  for (const row of features) {
    const coords = row.geometry.coordinates;
    const key = coords.join(",");
    const existing = locations.get(key);
    if (existing) { existing.rows.push(row); continue; }
    const { x, y } = project(coords);
    if (x >= 0 && x <= width && y >= 0 && y <= height) locations.set(key, { x, y, rows: [row] });
  }
  const groups: PublicPin[] = [];
  for (const point of locations.values()) {
    let next = markerBox(point, width, height, overlays, font);
    // Recheck after every merge: a wider label or a shifted centre can
    // intersect a third group. The final boxes are always disjoint.
    for (;;) {
      const index = groups.findIndex(g => overlaps(g, next));
      if (index < 0) break;
      const [other] = groups.splice(index, 1);
      const weight = other.rows.length / (other.rows.length + next.rows.length);
      next = markerBox({
        x: next.x + (other.x - next.x) * weight,
        y: next.y + (other.y - next.y) * weight,
        rows: other.rows.concat(next.rows),
      }, width, height, overlays, font);
    }
    groups.push(next);
  }
  // A chain of intersecting captions can leave the same cluster after a
  // zoom. Try the widest gaps on both axes with the labels facing outwards.
  if (groups.length === 1 && locations.size > 1) {
    const points = [...locations.values()];
    const cluster = (part: LocationGroup[]) => {
      const rows = part.flatMap(p => p.rows);
      const mean = (key: "x" | "y") => part.reduce((sum,p) => sum + p[key] * p.rows.length, 0) / rows.length;
      return { rows, x: mean("x"), y: mean("y") };
    };
    const fits = (pin: PublicPin) => Math.abs(pin.left + pin.head - pin.x) < 6 &&
      Math.abs(pin.top + pin.height - pin.y) < 6 &&
      clearsControls(pin.left, pin.top, pin.width, pin.height, overlays);
    for (const axis of ["x","y"] as const) {
      points.sort((a,b) => a[axis] - b[axis]);
      let split = 1;
      for (let i = 2; i < points.length; i++) {
        if (points[i][axis] - points[i - 1][axis] > points[split][axis] - points[split - 1][axis]) split = i;
      }
      const parts = [cluster(points.slice(0, split)), cluster(points.slice(split))].sort((a,b) => a.x - b.x);
      const west = markerBox(parts[0], width, height, overlays, font, "left");
      const east = markerBox(parts[1], width, height, overlays, font, "right");
      if (fits(west) && fits(east) && !overlaps(west, east)) return [west, east];
    }
  }
  return groups;
}
