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
