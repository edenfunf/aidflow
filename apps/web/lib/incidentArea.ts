import { categoryHex, layerHex, PHASE_HEX } from "./labels";
import type { MapFeature, Phase } from "./types";

// Share the original af-case-disc inputs with the console. The layer
// interpolates a screen radius from zoom and distinct reporters.
export function caseDiscProperties(row: MapFeature) {
  const p = row.properties;
  return {
    id: row.id,
    color: p.category_layer ? layerHex(p.category_layer) : categoryHex(p.category),
    phaseColor: PHASE_HEX[p.phase as Phase] || "#667085",
    n: Math.max(1, Number(p.unique_reporter_count) || 1),
  };
}

// The current API supplies points. Only use a public polygon explicitly
// attached to this case if one is provided; the official alert overlays
// and the clustering radius describe different things.
function validPolygon(value: GeoJSON.Polygon | undefined): value is GeoJSON.Polygon {
  return value?.type === "Polygon" && Array.isArray(value.coordinates) && value.coordinates.length > 0 &&
    value.coordinates.every(ring => Array.isArray(ring) && ring.length >= 4 &&
      ring.every(p => Array.isArray(p) && Number.isFinite(p[0]) && Math.abs(p[0]) <= 180 &&
        Number.isFinite(p[1]) && Math.abs(p[1]) <= 90) &&
      ring[0][0] === ring[ring.length - 1][0] && ring[0][1] === ring[ring.length - 1][1]);
}

export function incidentArea(row: MapFeature | undefined) {
  if (row?.properties.layer !== "incident_cases") return null;
  const published = row.properties.public_impact_area;
  const polygon = validPolygon(published) ? published : null;
  const props = caseDiscProperties(row);
  const color = polygon && row.properties.severity === "critical" ? "#b92e1c" : props.color;
  const data: GeoJSON.FeatureCollection = { type: "FeatureCollection", features: [] };
  if (polygon) {
    data.features.push({ type: "Feature", properties: { color }, geometry: polygon });
  } else {
    data.features.push({ type: "Feature", geometry: row.geometry,
      properties: { ...props, selected: 1, dim: 0, pulse: 0 } });
  }
  const label = polygon ? "本案影響範圍" : "圓圈大小代表回報人數";
  return { data, label, color, polygon };
}
