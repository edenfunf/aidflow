import type { CaseItem, Severity } from "./types";
import { SEVERITY_ORDER } from "./labels";

// Same groups as SIMILAR_GROUPS in apps/api/app/domain/categories.py (a test compares them).
export const SIMILAR_GROUPS = [
  ["road_collapse", "road_blocked", "landslide", "fallen_tree"],
  ["flooding", "embankment_damage"],
  ["bridge_damage", "road_blocked"],
  ["building_damage", "fire", "gas_leak"],
  ["trapped_person", "medical_need"],
  ["power_outage", "water_outage"],
];
export const GROUP_RADIUS_M = 500;
export const GROUP_HOURS = 24;

type Row = Pick<CaseItem, "id" | "category" | "severity" | "lat" | "lon" | "created_at">;

// Only a complete list across all statuses can give counts for each tab.
export function statusCounts(rows: Pick<CaseItem, "phase" | "status">[], total: number) {
  if (rows.length !== total) return null;
  const counts = { all: 0, open: 0, pending: 0, active: 0, community: 0, submitted: 0, done: 0 };
  for (const { phase, status } of rows) {
    if (phase === "dismissed" || phase === "merged") continue;
    counts.all++;
    counts[phase]++;
    if (phase !== "done") counts.open++;
    if (status === "community_submitted") counts.submitted++;
  }
  return counts;
}

function meters(a: Row, b: Row) {
  const rad = Math.PI / 180;
  const dLat = (b.lat - a.lat) * rad, dLon = (b.lon - a.lon) * rad;
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(a.lat * rad) * Math.cos(b.lat * rad) * Math.sin(dLon / 2) ** 2;
  return 2 * 6371008.8 * Math.asin(Math.sqrt(h));
}

const gapMs = (a: Row, b: Row) => Math.abs(Date.parse(a.created_at) - Date.parse(b.created_at));
const similar = (a: string, b: string) => a === b || SIMILAR_GROUPS.some((g) => g.includes(a) && g.includes(b));
const rank = (s: Severity) => SEVERITY_ORDER.indexOf(s);

/** Cases that may be the same incident, kept together for the officer to compare.
 * The first (most severe) case leads its group; the others follow by distance band, then time.
 * Every member is near the lead itself, so a chain of cases cannot stretch along a valley. */
export function groupNearbyCases<T extends Row>(cases: T[]): T[][] {
  const waiting = cases
    .map((c, i) => ({ c, i }))
    .sort((a, b) => rank(a.c.severity) - rank(b.c.severity) || a.i - b.i)
    .map(({ c }) => c);
  const groups: T[][] = [];
  while (waiting.length) {
    const lead = waiting.shift() as T;
    const near = waiting.filter((c) => similar(lead.category, c.category)
      && meters(lead, c) <= GROUP_RADIUS_M && gapMs(lead, c) <= GROUP_HOURS * 3600_000);
    near.sort((a, b) => Math.floor(meters(lead, a) / 100) - Math.floor(meters(lead, b) / 100) || gapMs(lead, a) - gapMs(lead, b));
    for (const c of near) waiting.splice(waiting.indexOf(c), 1);
    groups.push([lead, ...near]);
  }
  return groups;
}
