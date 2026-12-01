// Popup builders for the MapLibre map. The strings built here are markup (the
// map turns them into nodes through the allow-list in lib/popupDom.ts), and
// their content comes from citizens' reports and third-party open data. The
// rule, without exception: every interpolated value goes through esc(), num(),
// count(), percent() or one of the URL helpers. The only raw text is the
// literal markup written in this file.

import { CATEGORY_LABEL, LAYERS } from "./labels";
import { fmtTime } from "./format";
import { esc, pick, safeHttpUrl, safeImageUrl } from "./safeUrl";
import type { GeoFeature } from "./types";

const categoryLabel = (p: Record<string, any>): string => esc(p.category_label || pick(CATEGORY_LABEL, p.category) || p.category);

export function clusterPopup(p: Record<string, any>): string {
  return `<div style="min-width:160px">
    <div style="font-size:13px;font-weight:600;color:#101828">${categoryLabel(p)}</div>
    <div style="color:#344054">${esc(p.unique_reporter_count)} 位回報者 · ${esc(p.report_count)} 筆通報</div>
    <div style="color:#667085;font-size:11px">尚未達成案門檻 · ${esc(p.town || "")}</div>
    <div style="margin-top:4px;font-size:11px;color:#98a2b3">最近 ${esc(fmtTime(p.last_reported_at))}</div>
  </div>`;
}

export function reportPopup(p: Record<string, any>): string {
  return `<div style="min-width:160px">
    <div style="font-size:13px;font-weight:600;color:#101828">${categoryLabel(p)}</div>
    ${p.description ? `<div style="color:#344054">${esc(p.description)}</div>` : ""}
    <div style="color:#667085;font-size:11px">${esc(p.location_label || p.address || p.town || "")}</div>
    <div style="margin-top:4px;font-size:11px;color:#98a2b3">${esc(fmtTime(p.created_at))}${p.photo_count ? ` · ${esc(p.photo_count)} 張照片` : ""}</div>
  </div>`;
}

// Upstream open data is third-party content: coerce every value and escape it,
// and only ever emit a checked http(s) address into an attribute.
const num = (v: unknown): string => (v === null || v === undefined || v === "" ? "—" : esc(String(v)));
/** A whole number with thousands separators; "—" for anything that is not a number. */
const count = (v: unknown): string => {
  const n = Number(v);
  return Number.isFinite(n) ? esc(n.toLocaleString("en-US")) : "—";
};
/** A 0–1 share as a percentage with one decimal. */
const percent = (v: unknown): string => {
  const n = Number(v);
  return Number.isFinite(n) ? esc((n * 100).toFixed(1)) : "—";
};
/** A list property. MapLibre hands nested values of a clicked feature back as
 * JSON text, so accept that form too; anything else is an empty list. */
const list = (v: unknown): unknown[] => {
  if (Array.isArray(v)) return v;
  if (typeof v !== "string" || v.charAt(0) !== "[") return [];
  try {
    const parsed: unknown = JSON.parse(v);
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
};
const linkAttr = (v: unknown): string => esc(safeHttpUrl(v));
const imageAttr = (v: unknown): string => esc(safeImageUrl(v));

export function officialPopup(f: GeoFeature | { layer: string; properties: Record<string, any> }): string {
  const p = f.properties || {};
  const rows: string[] = [];
  if (f.layer === "shelter") {
    rows.push(`容納 ${esc(p.capacity ?? "—")} 人`, esc(p.address || ""), p.phone ? `電話 ${esc(p.phone)}` : "", esc(list(p.hazards).join("、")));
  } else if (f.layer === "fire_station") {
    rows.push(esc(p.address || ""), p.phone ? `電話 ${esc(p.phone)}` : "");
  } else if (f.layer === "water") {
    rows.push(`${esc(p.river || "")} · 水位 ${num(p.water_level_m)} m`, `警戒 一級 ${num(p.alert_level_1)} / 二級 ${num(p.alert_level_2)} / 三級 ${num(p.alert_level_3)}`, `觀測 ${esc(fmtTime(p.observed_at))}`);
  } else if (f.layer === "rainfall") {
    rows.push(`1 小時 ${num(p.rain_1h_mm)} mm · 3 小時 ${num(p.rain_3h_mm)} mm`, `24 小時 ${num(p.rain_24h_mm)} mm`, `觀測 ${esc(fmtTime(p.observed_at))}`);
  } else if (f.layer === "official_alert") {
    rows.push(esc(p.headline || ""), esc(p.description || ""), p.valid_to ? `有效至 ${esc(fmtTime(p.valid_to))}` : "", `發布：${esc(p.issuer || "")}`);
  } else if (f.layer === "debris_flow") {
    const alert = p.alert === "red" ? '<b style="color:#dc2626">紅色警戒</b>' : p.alert === "yellow" ? '<b style="color:#b45309">黃色警戒</b>' : "潛勢溪流（未發布警戒）";
    rows.push(`${alert}${p.alert_time ? ` · ${esc(p.alert_time)}` : ""}`, `${esc(p.debris_no || "")} · ${esc(p.town || "")}${esc(p.vill || "")}`, p.kind === "impact" ? `影響範圍 · 保全 ${esc(p.households ?? p.households_class ?? "—")} 戶` : `風險 ${esc(p.risk || "—")} · 保全 ${esc(p.households_class || "—")} · 長 ${num(p.length_km)} km`, [p.road, p.landmark].filter(Boolean).map(esc).join(" · "), "農村發展及水土保持署");
  } else if (f.layer === "landslide_zone") {
    rows.push(p.alert ? `<b style="color:${p.alert === "red" ? "#dc2626" : "#b45309"}">${p.alert === "red" ? "紅色" : "黃色"}警戒</b> · ${esc(p.alert_time || "")}` : "大規模崩塌潛勢區", `${esc(p.zone_no || "")} · ${esc(p.town || "")}${esc(p.vill || "")} · ${esc(p.hazard_type || "")}`, `風險 ${esc(p.risk || "—")} · 保全 ${esc(p.households ?? "—")} 戶 · ${num(p.area_ha)} 公頃`, [p.road, p.landmark].filter(Boolean).map(esc).join(" · "));
  } else if (f.layer === "reservoir") {
    const st = p.status === "releasing" ? `<b style="color:#b91c1c">洩洪中 ${num(p.spillway_cms)} cms</b>` : p.status === "high" ? '<b style="color:#d97706">接近滿水位</b>' : p.status === "low" ? "蓄水偏低" : "正常";
    rows.push(st, `蓄水率 ${num(p.storage_pct)}% · 水位 ${num(p.water_level_m)} m`, `有效蓄水 ${num(p.effective_storage)} / ${num(p.effective_capacity)} 萬 m³`, p.inflow_cms != null || p.outflow_cms != null ? `入流 ${num(p.inflow_cms)} · 出流 ${num(p.outflow_cms)} cms` : "", `${esc(p.agency || "")} · 觀測 ${esc(fmtTime(p.observed_at))}`, "位置為鄉鎮示意，非壩址座標");
  } else if (f.layer === "population") {
    const month = String(p.statistic_month || "");
    rows.push(`人口 ${count(p.population)} 人（全縣 ${percent(p.share)}%）`, `男 ${count(p.male)} · 女 ${count(p.female)} · ${num(p.villages)} 村里`, p.indigenous_mountain ? `山地原住民 ${count(p.indigenous_mountain)} 人（${percent(p.indigenous_share)}%）` : "", `戶政司 民國 ${esc(month.slice(0, 3))} 年 ${esc(month.slice(3))} 月`);
  } else if (f.layer === "road_traffic") {
    if (p.kind === "cctv") {
      const img = imageAttr(p.image_url);
      const stream = linkAttr(p.stream_url);
      rows.push(img ? `<img src="${img}" alt="" style="width:240px;max-width:100%;border-radius:4px;margin:4px 0" loading="lazy"/>` : "無靜態影像", `${esc(p.road || "")} ${esc(p.mile || "")} · ${p.authority === "highway" ? "公路局" : "縣市"}`, stream ? `<a href="${stream}" target="_blank" rel="noopener noreferrer" style="color:#2e5aac">開啟即時串流 ↗</a>` : "");
    } else {
      rows.push(esc(p.description || ""), `${esc(fmtTime(p.published_at))} · ${p.authority === "highway" ? "公路局" : "縣市"}`);
    }
  } else if (f.layer === "power_outage") {
    rows.push(...list(p.items).slice(0, 4).map((i: any) => `${esc(i?.when || "")} · ${esc(i?.area || "")}（${esc(i?.work || "")}）`), `計畫性工作停電（非事故） · 查詢 ${esc(p.phone || "1911")}`);
  }
  return `<div style="min-width:170px">
    <div style="font-size:11px;color:#667085">${esc(pick(LAYERS, f.layer)?.label || f.layer)}</div>
    <div style="font-size:13px;font-weight:600;color:#101828">${esc(p.name || "")}</div>
    ${rows.filter(Boolean).map((r) => `<div style="color:#344054">${r}</div>`).join("")}
  </div>`;
}
