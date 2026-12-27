"use client";

// Heads-up overlays for the map-first public portal: status strip, layer
// chips, case panel (list + selected case) and the legend.

import Link from "next/link";
import { Icon } from "@/components/portal/Civic";
import CaseTimeline, { ProgressSteps } from "@/components/CaseTimeline";
import LayerPanel from "@/components/LayerPanel";
import { CategoryBadge } from "@/lib/categoryIcons";
import { SeverityTag, StatusPill } from "@/components/ui";
import { api } from "@/lib/api";
import { fmtAgo, fmtClock } from "@/lib/format";
import { CATEGORY_LABEL, categoryHex, LAYERS, PHASE_HEX, PHASE_LABEL, TREND_LABEL } from "@/lib/labels";
import type { LayerResponse, LayerStatusItem, Phase, PublicCase, PublicCaseDetail, Situation } from "@/lib/types";
import { portalHref } from "@/lib/safeUrl";

// ── status strip ─────────────────────────────────────────────────────
export function StatusStrip({ situation, county }: { situation: Situation | null; county: string | null }) {
  const items: { v: number; label: string; color?: string }[] = situation
    ? [
        { v: situation.cases_open, label: "目前災情" },
        { v: situation.cases_pending, label: "審核中", color: PHASE_HEX.pending },
        { v: situation.cases_active, label: "處理中", color: PHASE_HEX.active },
        { v: situation.cases_community - situation.cases_community_submitted, label: "可協助", color: PHASE_HEX.community },
        { v: situation.cases_community_submitted, label: "待確認", color: PHASE_HEX.community },
        { v: situation.cases_high_risk, label: "高風險", color: "#d92d20" },
      ]
    : [];
  return (
    <div className="af-hud af-status-strip grid grid-cols-3 items-center gap-x-1 gap-y-1 px-2 py-2 sm:flex sm:flex-wrap sm:gap-x-6 sm:px-4 sm:py-2.5">
      <div className="col-span-full mr-1 flex items-center justify-between sm:block">
        <div className="hidden text-[14px] tracking-[0.12em] text-[var(--muted)] sm:block">{county ? `${county}災情即時態勢` : "災情即時態勢"}</div>
        <div className="text-[16px] text-[var(--ink-2)]">
          {situation ? (
            <>
              更新 <span className="font-mono">{fmtClock(situation.last_update_at || situation.generated_at)}</span>
              {" · "}
              <span className={situation.trend_direction === "rising" ? "font-medium text-[#b42318]" : situation.trend_direction === "falling" ? "font-medium text-[#067647]" : ""}>{TREND_LABEL[situation.trend_direction]}</span>
            </>
          ) : (
            "載入中…"
          )}
        </div>
      </div>
      {items.map((it) => (
        <div key={it.label} className="flex items-baseline gap-1.5">
          <span className="text-[20px] font-semibold leading-none tabular-nums sm:text-[26px]" style={{ color: it.color || "var(--ink)" }}>
            {it.v}
          </span>
          <span className="text-[14px] text-[var(--muted)] sm:text-[16px]">{it.label}</span>
        </div>
      ))}
    </div>
  );
}

// ── layer chips ──────────────────────────────────────────────────────
export function LayerChips({ enabledLayers, visible, onToggle, statuses, official, threeD, onToggle3D,
  tool, onTool, counts = {}, categories, hidden, onCategory }: {
  enabledLayers: string[];
  visible: Record<string, boolean>;
  onToggle: (k: string) => void;
  statuses: LayerStatusItem[];
  official: Record<string, LayerResponse | undefined>;
  threeD: boolean;
  onToggle3D: () => void;
  tool: "legend" | "layers" | null;
  onTool: (tool: "legend" | "layers" | null) => void;
  counts?: Record<string, number>;
  categories: Record<string, number>;
  hidden: string[];
  onCategory: (k: string) => void;
}) {
  const open = tool === "layers";
  const legendOpen = tool === "legend";
  const quick = Object.keys(categories).sort((a, b) => categories[b] - categories[a]);
  const officialKeys = enabledLayers.filter((k) => LAYERS[k]?.kind === "official");
  const officialOn = officialKeys.filter((k) => visible[k] === true);
  const alerts = officialOn.reduce((n, k) => n + (official[k]?.features.filter((f) => f.properties?.alert || f.layer === "official_alert").length || 0), 0);
  return (
    <div className="relative min-w-0">
      <div className="c-tools">
        <div className="pointer-events-auto flex max-w-full flex-wrap items-center gap-1.5">
          <button type="button" className={`af-hud-chip ${threeD ? "af-hud-chip-on" : ""}`} onClick={onToggle3D} aria-pressed={threeD} title="切換平面或立體地圖">
            {threeD ? "看平面" : "看立體"}
          </button>
          <button type="button" className={`af-hud-chip ${legendOpen ? "af-hud-chip-on" : ""}`} onClick={() => onTool(legendOpen ? null : "legend")} aria-pressed={legendOpen}>
            {legendOpen ? "收起圖例" : "看圖例"}
          </button>
          <button type="button" className={`af-hud-chip ${open ? "af-hud-chip-on" : ""}`} onClick={() => onTool(open ? null : "layers")} aria-expanded={open} title="選擇要顯示的資料圖層">
            {open ? "收起圖層" : "選擇圖層"} <span className="hidden opacity-70 lg:inline">{officialOn.length}/{officialKeys.length}</span>
            {alerts > 0 ? <span className="ml-0.5 rounded-full bg-[#dc2626] px-1.5 text-[14px] text-white">{alerts}<span className="max-sm:sr-only"> 警戒</span></span> : null}
            <Icon name="down" size={18}/>
          </button>
        </div>
      </div>
      {legendOpen && <div className="pointer-events-auto mt-1 w-fit max-w-full"><MapLegend onClose={() => onTool(null)} /></div>}
      {open ? (
        <div data-layer-panel className="af-hud af-layer-panel pointer-events-auto sticky left-0 mt-1.5 w-[354px] max-w-[calc(100vw-24px)] max-h-[max(160px,min(560px,calc(100dvh-420px)))] overflow-y-auto overscroll-contain p-3 lg:max-h-[max(160px,min(560px,calc(100dvh-290px)))]">
          <button type="button" onClick={() => onTool(null)} className="af-btn af-btn-secondary sticky top-0 mb-2 hidden min-h-11 w-full [@media(max-height:480px)]:flex">關閉資料圖層</button>
          {quick.length > 0 && <h3 className="mb-2">想看哪些災情？</h3>}
        {quick.length > 0 && (
          <div role="group" aria-label="顯示或隱藏災情類別" className="c-category-filter">
            {quick.map((k) => {
              const label = CATEGORY_LABEL[k] ?? k;
              const on = !hidden.includes(k);
              return (
                <button key={k} type="button" onClick={() => onCategory(k)} className={`af-hud-chip ${on ? "af-hud-chip-on" : ""}`} aria-pressed={on} title={`${label}：顯示／隱藏此類災情`}>
                  <span className="c-layer-check" style={{ borderColor: on ? "white" : categoryHex(k) }}>{on && <Icon name="check" size={15}/>}</span>
                  {label}
                  {categories[k] ? <span className="opacity-70">{categories[k]}</span> : null}
                </button>
              );
            })}
          </div>
        )}
          <LayerPanel enabledLayers={enabledLayers} visible={visible} onToggle={onToggle} counts={counts} officialLayers={official} statuses={statuses} compact />
          <div className="mt-2 border-t pt-1.5 text-base leading-snug text-[var(--muted)]" style={{ borderColor: "var(--line)" }}>
            圖層使用政府開放資料。無法選擇的項目目前沒有資料。
          </div>
        </div>
      ) : null}
    </div>
  );
}

// ── case panel ───────────────────────────────────────────────────────
export const PORTAL_PHASES: (Phase | "all")[] = ["all", "pending", "active", "community"];

export function CasePanel({ slug, cases, phase, onPhase, selectedId, onSelect, detail, onClose }: { slug: string; cases: PublicCase[]; phase: Phase | "all"; onPhase: (p: Phase | "all") => void; selectedId: string | null; onSelect: (id: string | null) => void; detail: PublicCaseDetail | null; onClose: () => void }) {
  const selected = cases.find((c) => "case:" + c.id === selectedId) ||
    (detail && "case:" + detail.case.id === selectedId ? detail.case : null);
  return (
    <div className="af-hud flex h-full flex-col overflow-hidden">
      {selected ? (
        <SelectedCase slug={slug} c={selected} detail={detail} onClose={onClose} />
      ) : (
        <>
          <div className="grid grid-cols-[1fr_1.25fr_1.25fr_1.6fr] items-center gap-1 border-b px-2 py-2" style={{ borderColor: "var(--line)" }}>
            <span className="col-span-full hidden font-semibold text-[var(--ink)] lg:block">最新災情</span>
            {PORTAL_PHASES.map((p) => (
              <button key={p} type="button" onClick={() => onPhase(p)} aria-pressed={phase === p} className={`af-hud-chip justify-center !px-0 ${phase === p ? "af-hud-chip-on" : ""}`}>
                {p === "all" ? "全部" : p === "active" ? "處理中" : PHASE_LABEL[p]}
              </button>
            ))}
          </div>
          <ul className="flex-1 divide-y overflow-y-auto" style={{ borderColor: "var(--line)" }}>
            {cases.length === 0 ? (
              <li className="p-4 text-sm text-[var(--muted)]">目前沒有符合條件的災情。</li>
            ) : (
              cases.map((c) => (
                <li key={c.id}>
                  <button type="button" onClick={() => onSelect(`case:${c.id}`)} className="af-row-hover c-map-row flex w-full items-start gap-3 px-3 py-2.5 text-left">
                    <CategoryBadge category={c.category} size={36} />
                    <span className="min-w-0 flex-1">
                      <span className="flex items-center justify-between gap-2">
                        <span className="text-[18px] font-semibold text-[var(--ink)]">{c.title}</span>
                        <span className="flex-none text-[16px] text-[var(--muted)]">{fmtAgo(c.updated_at)}</span>
                      </span>
                      <span className="mt-1 flex flex-wrap items-center gap-2 text-[16px] text-[var(--muted)]">
                        <StatusPill status={c.status} phase={c.phase} />
                        <span>{c.unique_reporter_count} 人回報</span>
                        <span>{c.location_label || c.town}</span>
                      </span>
                      {c.status === "community_open" ? <span className="mt-1 block text-[16px] font-medium text-[var(--st-community)]">可協助處理</span> : null}
                    </span>
                    <Icon name="next" size={21}/>
                  </button>
                </li>
              ))
            )}
          </ul>
          <div className="border-t px-3 py-2 text-right" style={{ borderColor: "var(--line)" }}>
            <Link href={portalHref(slug, "cases")} className="c-action c-wide">
              <Icon name="list" size={22}/>看全部災情
            </Link>
          </div>
        </>
      )}
    </div>
  );
}

function SelectedCase({ slug, c, detail, onClose }: { slug: string; c: PublicCase; detail: PublicCaseDetail | null; onClose: () => void }) {
  const timeline = detail?.timeline || [];
  return (
    <div className="flex h-full flex-col">
      <div className="flex items-start justify-between gap-2 border-b px-3 py-2.5" style={{ borderColor: "var(--line)" }}>
        <div className="min-w-0">
          <div className="font-mono text-[16px] text-[var(--muted)]">{c.case_number}</div>
          <div className="c-case-title">{c.title}</div>

          <div className="mt-1 flex flex-wrap items-center gap-2 text-[16px]">
            <StatusPill status={c.status} phase={c.phase} />
            <SeverityTag severity={c.severity} />
            <span className="text-[var(--muted)]">{c.unique_reporter_count} 人回報</span>
          </div>
        </div>
        <button type="button" onClick={onClose} className="af-hud-chip" aria-label="回到清單">
          <Icon name="back" size={19}/>回到清單
        </button>
      </div>
      <div className="flex-1 overflow-y-auto px-3 py-3">
        <p className="c-location !mt-0 mb-4"><Icon name="pin" size={21}/>{c.location_label || c.town}</p>
        {detail ? (
          <>
            <ProgressSteps steps={detail.progress} />
            {c.emic_status ? <div className="mt-3 text-[16px] text-[var(--ink-2)]">政府處理進度：<b>{c.emic_status}</b></div> : null}
            {c.assigned_unit ? <div className="mt-1 text-[16px] text-[var(--ink-2)]">處理單位：{c.assigned_unit}</div> : null}
            {c.public_summary ? (
              <div className="af-usertext mt-2 rounded border-l-2 bg-[var(--surface-2)] px-2.5 py-2 text-[16px] text-[var(--ink-2)]" style={{ borderColor: "var(--st-active)" }}>
                {c.public_summary}
              </div>
            ) : null}
            {detail.can_assist ? (
              <Link href={`${portalHref(slug, "cases", c.id)}?from=map#assist`} className="af-btn af-btn-lg mt-3 w-full text-white" style={{ background: "var(--st-community)" }}>
                我來協助處理
              </Link>
            ) : null}
            {c.status === "community_submitted" ? <div className="mt-3 rounded bg-[var(--surface-2)] px-2.5 py-2 text-[16px] text-[var(--ink-2)]">已有民眾回報處理完成，等待承辦人員確認。</div> : null}
            <h3 className="mt-4 mb-2 text-[19px] font-bold">處理紀錄</h3>
            <CaseTimeline items={timeline.slice(-7)} dense />
            {detail.photos.length ? (
              <div className="mt-3 flex gap-1.5 overflow-x-auto">
                {detail.photos.slice(0, 4).map((p) => (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img key={p.id} src={api.mediaUrl(p.url)} alt={p.kind} className="h-16 w-24 flex-none rounded object-cover" />
                ))}
              </div>
            ) : null}
          </>
        ) : (
          <div className="text-sm text-[var(--muted)]">載入中…</div>
        )}
      </div>
      <div className="border-t px-3 py-2 text-right" style={{ borderColor: "var(--line)" }}>
        <Link href={portalHref(slug, "cases", c.id) + "?from=map"} className="c-action c-green c-wide">
          查看完整進度 <Icon name="right" size={22}/>
        </Link>
      </div>
    </div>
  );
}

// ── legend ───────────────────────────────────────────────────────────
function MapLegend({ onClose }: { onClose: () => void }) {
  return (
    <div data-layer-panel className="af-hud af-layer-panel max-h-[max(150px,calc(100dvh-370px))] w-[335px] max-w-full overflow-y-auto overscroll-contain px-3 py-2.5 text-[16px] text-[var(--ink-2)]">
      <button type="button" onClick={onClose} className="af-btn af-btn-secondary sticky top-0 mb-2 hidden min-h-11 w-full [@media(max-height:480px)]:flex">關閉圖例</button>
      <h3 className="mb-2 text-[19px] [@media(max-height:480px)]:hidden">怎麼看地圖？</h3>
      <ul className="space-y-2">
        <li className="flex items-center gap-2">
          <svg width="18" height="28" viewBox="0 0 40 64" aria-hidden="true"><path d="M20 62V33" stroke="#1d2939" strokeWidth="2.4" strokeLinecap="round" /><circle cx="20" cy="18" r="16" fill="none" stroke="#1d4ed8" strokeWidth="3" /><circle cx="20" cy="18" r="13" fill="#ea580c" /><circle cx="31.5" cy="6.5" r="6.5" fill="#101828" /></svg>
          <span>災情案件：圖案代表災情，外圈顏色代表進度。標有「幾件」的圖釘可點開逐一查看</span>
        </li>
        <li className="flex items-center gap-2">
          <span className="inline-block h-4 w-4 flex-none rounded-full border-2 bg-white" style={{ borderColor: "#ca8a04" }} />
          <span>已受理的災點（概略位置）</span>
        </li>
        <li className="flex items-center gap-2">
          <span className="inline-block h-2.5 w-2.5 flex-none rounded-full" style={{ background: "#667085" }} />
          <span>民眾通報的大約位置</span>
        </li>
        <li className="flex items-center gap-2">
          <span className="inline-block h-0 w-5 flex-none border-t-[3px]" style={{ borderColor: "#dc2626" }} />
          <span>土石流潛勢溪流：粗紅＝紅色警戒、粗黃＝黃色警戒（水保署）</span>
        </li>
        <li className="flex items-center gap-2">
          <span className="inline-block h-3.5 w-5 flex-none rounded-sm" style={{ background: "linear-gradient(90deg,#93c5fd,#22c55e,#facc15,#ef4444)" }} />
          <span>雷達回波（氣象署）</span>
        </li>
        <li className="flex flex-wrap gap-x-3 gap-y-1 pt-0.5">
          {(["pending", "active", "community"] as const).map((p) => (
            <span key={p} className="inline-flex items-center gap-1">
              <span className="h-2.5 w-2.5 rounded-full" style={{ background: PHASE_HEX[p] }} />
              {p === "active" ? "處理中" : PHASE_LABEL[p]}
            </span>
          ))}
        </li>
        <li className="text-[16px] text-[var(--muted)]">已結案請到「災情總覽」查看。</li>
      </ul>
    </div>
  );
}
