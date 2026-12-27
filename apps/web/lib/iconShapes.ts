// One icon per report category, used everywhere a category appears: the map
// beacons, the report form tiles, case lists, status chips, legends and
// timelines. 24×24, stroke-only, drawn in currentColor.
//
// The drawings are data (a list of shapes with their attributes), not markup:
// React renders them as elements (lib/categoryIcons.tsx) and the map markers
// build them with the DOM API (lib/svgDom.ts). Nothing here is ever handed to
// an HTML parser, and a category key that is not in the table gets the
// "other" icon, whatever the key says.

import { pick } from "./safeUrl";

export type IconShape =
  | ["path", { d: string; "stroke-linejoin"?: "round" }]
  | ["circle", { cx: string; cy: string; r: string; fill?: "currentColor"; stroke?: "none" }];

export const CATEGORY_ICONS: Record<string, IconShape[]> = {
  road_collapse: [["path", { d: "M7 20 9.5 4M17 20 14.5 4" }], ["path", { d: "M12.5 7l-1.3 2.6 2 1.9-1.4 2.7 1.7 1.8" }]],
  road_blocked: [["path", { d: "M3 8h18v7H3z" }], ["path", { d: "M6 8l4.5 7M11 8l4.5 7M16 8l4.5 7" }], ["path", { d: "M6 15v5M18 15v5" }]],
  bridge_damage: [["path", { d: "M3 15c4-6 14-6 18 0M3 15v5M21 15v5M8 11.5V20M16 11.5V20" }], ["path", { d: "M11 5l2 2.6-2 2.4" }]],
  heavy_rain: [["path", { d: "M6 14a4 4 0 1 1 .4-8 6 6 0 0 1 11.3 1A3.5 3.5 0 0 1 18 14M8 12l-3 8m8-8-3 9m8-9-3 8" }]],
  earthquake: [["path", { d: "M2 12h4l2-6 3 14 3-17 3 13 2-4h3" }]],
  multi_vehicle_crash: [["path", { d: "M2 17v-6l2-3h3l2 4h1v5H2Zm12 0v-5h1l2-4h3l2 3v6h-8ZM4 17v2m16-2v2M12 7V3M9 6 7 4m8 2 2-2" }]],
  fallen_tree: [["path", { d: "M4 20 19 11" }], ["circle", { cx: "16.5", cy: "8.5", r: "4.2" }], ["path", { d: "M9 17l-2-4" }]],
  flooding: [["path", { d: "M3 9c2-2.2 4-2.2 6 0s4 2.2 6 0 4-2.2 6 0M3 15c2-2.2 4-2.2 6 0s4 2.2 6 0 4-2.2 6 0" }]],
  embankment_damage: [["path", { d: "M4 20V8h6v12M10 13h4" }], ["path", { d: "M4 5c2-2 4-2 6 0s4 2 6 0 4-2 6 0" }]],
  landslide: [["path", { d: "M2 20 10 7l4.5 6.5L17 11l4 9H2z" }], ["circle", { cx: "19", cy: "4.5", r: "1.4", fill: "currentColor", stroke: "none" }], ["circle", { cx: "21.5", cy: "8.5", r: "1.1", fill: "currentColor", stroke: "none" }]],
  trapped_person: [["circle", { cx: "12", cy: "6.5", r: "3" }], ["path", { d: "M6 21v-4.5a6 6 0 0 1 12 0V21" }]],
  medical_need: [["path", { d: "M12 5v14M5 12h14" }]],
  power_outage: [["path", { d: "M13 3 5 13.5h6L10 21l8-10.5h-6z", "stroke-linejoin": "round" }]],
  water_outage: [["path", { d: "M12 3.5c3 4 5.5 6.8 5.5 10.5a5.5 5.5 0 0 1-11 0C6.5 10.3 9 7.5 12 3.5z" }], ["path", { d: "M4.5 19.5 19.5 4.5" }]],
  building_damage: [["path", { d: "M4 11l8-7 8 7v9H4z" }], ["path", { d: "M12 13l-1.4 2.6 1.9 1.8-1.3 2.6" }]],
  fire: [["path", { d: "M12 3c1.2 4 5 5.5 5 10a5 5 0 0 1-10 0c0-2.5 1.5-4 2-6 .8 1.2 1.6 2 3-4z" }]],
  gas_leak: [["path", { d: "M7 18h10a4 4 0 0 0 .2-8 5 5 0 0 0-9.6-1A3.6 3.6 0 0 0 7 18z" }]],
  other: [["path", { d: "M12 5v8M12 17.5v.5" }]],
};

// timeline / feed event glyphs, same drawing rules
export const EVENT_ICONS: Record<string, IconShape[]> = {
  "report.received": [["path", { d: "M4 5h16v10H9l-5 4z" }]],
  threshold_reached: [["circle", { cx: "8.5", cy: "8", r: "3" }], ["circle", { cx: "16.5", cy: "8", r: "3" }], ["path", { d: "M3 20v-2a5 5 0 0 1 5-5h1M13 20v-2a5 5 0 0 1 5-5h1" }]],
  "case.created": [["path", { d: "M5 21V4h11l-2 4 2 4H5" }]],
  status_changed: [["path", { d: "M5 12h12M13 7l5 5-5 5" }]],
  public_update: [["path", { d: "M4 10v4h3l6 4V6l-6 4H4zM16 9a4 4 0 0 1 0 6" }]],
  internal_note: [["path", { d: "M5 4h10l4 4v12H5z" }], ["path", { d: "M8 12h8M8 16h6" }]],
  // EMIC: a document going up to the national system
  emic_updated: [["path", { d: "M6 3h9l4 4v14H6z" }], ["path", { d: "M12 17v-6M9 13l3-3 3 3" }]],
  emic_submitted: [["path", { d: "M6 3h9l4 4v14H6z" }], ["path", { d: "M12 17v-6M9 13l3-3 3 3" }]],
  emic_submit_failed: [["path", { d: "M6 3h9l4 4v14H6z" }], ["path", { d: "M10 11l4 4M14 11l-4 4" }]],
  "platform.created": [["path", { d: "M4 5h16v14H4z" }], ["path", { d: "M4 10h16" }]],
  "platform.published": [["path", { d: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18" }]],
};

const FALLBACK_EVENT: IconShape[] = [["circle", { cx: "12", cy: "12", r: "3" }]];

export function categoryShapes(category: unknown): IconShape[] {
  return pick(CATEGORY_ICONS, category) || CATEGORY_ICONS.other;
}

export function eventShapes(type: unknown): IconShape[] {
  return pick(EVENT_ICONS, type) || FALLBACK_EVENT;
}
