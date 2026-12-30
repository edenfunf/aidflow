import type { MapFeature, Phase } from "./types";

// A layer can contain several categories. Count cases once, and keep each
// report attached to its parent case when filtering a mixed-category merge.
export function portalFilters(rows: MapFeature[], phase: Phase | "all", visible: Record<string, boolean>, hidden: string[]) {
  const categories: Record<string, number> = {};
  const parents = new Set<string>();
  const included = new Set<string>();
  for (const { properties: p } of rows) {
    if (p.layer !== "incident_cases" || (phase !== "all" && p.phase !== phase)) continue;
    if (visible[p.category_layer] === false) continue;
    if (!hidden.includes(p.category)) parents.add(p.case_id);
    if (visible.incident_cases === false) continue;
    categories[p.category] = (categories[p.category] ?? 0) + 1;
    if (!hidden.includes(p.category)) included.add(p.case_id);
  }
  const features = rows.filter(({ properties: p }) => {
    if (visible[p.layer] === false || visible[p.category_layer] === false) return false;
    if (p.case_id) return parents.has(p.case_id);
    return phase === "all" && !hidden.includes(p.category);
  });
  return { categories, features, included };
}

export const mapViews = {
  incident_cases: { label: "案件", unit: "件" },
  report_clusters: { label: "待確認", unit: "處" },
  citizen_reports: { label: "單筆通報", unit: "筆" },
};
export type MapView = keyof typeof mapViews;

export function townName(feature: MapFeature): string {
  return feature.properties.town?.trim() || "鄉鎮待確認";
}

// Filtering the list must leave the marker's total and location intact.
export function incidentList(rows: MapFeature[], category: string) {
  const totals = new Map<string, { label: string; count: number }>();
  for (const { properties: p } of rows) {
    const entry = totals.get(p.category) ?? { label: p.category_label || "其他", count: 0 };
    entry.count++;
    totals.set(p.category, entry);
  }
  const options = totals.size > 1 ? [...totals.entries()] : [];
  const active = options.length && totals.has(category) ? category : "";
  const time = ({ properties: p }: MapFeature) => Date.parse(p.last_reported_at || p.updated_at || p.created_at) || 0;
  const listed = rows.filter(row => !active || row.properties.category === active).sort((a, b) =>
    Number(b.properties.severity === "critical") - Number(a.properties.severity === "critical") ||
    time(b) - time(a) || a.id.localeCompare(b.id));
  return { listed, options, active };
}
