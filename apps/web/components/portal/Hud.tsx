"use client";

// Public map tools, legend and selected case details.

import Link from "next/link";
import { useRef } from "react";
import { Icon } from "@/components/portal/Civic";
import CaseTimeline, { ProgressSteps } from "@/components/CaseTimeline";
import LayerPanel from "@/components/LayerPanel";
import { SeverityTag, StatusPill } from "@/components/ui";
import { api } from "@/lib/api";
import { sheetSwipe } from "@/lib/atlasLayout";
import { CATEGORY_LABEL, categoryHex, LAYERS } from "@/lib/labels";
import type { LayerResponse, LayerStatusItem, Phase, PublicCase, PublicCaseDetail } from "@/lib/types";
import { portalHref } from "@/lib/safeUrl";

// ── layer chips ──────────────────────────────────────────────────────
export function LayerChips({ enabledLayers, visible, onToggle, statuses, official, threeD, onToggle3D,
  tool, onTool, counts = {}, categories, hidden, onCategory, onReports }: {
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
  onReports: () => void;
}) {
  const open = tool === "layers";
  const legendOpen = tool === "legend";
  const quick = Object.keys(categories).sort((a, b) => categories[b] - categories[a]);
  const officialKeys = enabledLayers.filter((k) => LAYERS[k]?.kind === "official");
  const officialOn = officialKeys.filter((k) => visible[k] === true);
  const alerts = officialOn.reduce((n, k) => n + (official[k]?.features.filter((f) => f.properties?.alert || f.layer === "official_alert").length || 0), 0);
  return (
    <div className="relative min-w-0">
      <button type="button" className="map-tools-trigger" onClick={() => onTool(tool ? null : "layers")} aria-expanded={!!tool}>
        <Icon name={tool ? "close" : "filter"} size={21}/>{tool ? "關閉" : "圖層"}
        {alerts > 0 && <span className="sr-only">{alerts} 則警戒</span>}
      </button>
      {legendOpen && <div className="map-options"><MapLegend onClose={() => onTool("layers")} /></div>}
      {open ? (
        <div data-layer-panel className="map-options af-hud">
          <div className="flex flex-wrap gap-2 mb-3">
            <button type="button" className="af-hud-chip" onClick={onToggle3D} aria-pressed={threeD}>{threeD ? "看平面" : "看立體"}</button>
            <button type="button" className="af-hud-chip" onClick={() => onTool("legend")}>看圖例</button>
            <button type="button" className="af-hud-chip" onClick={onReports}>單筆通報</button>
          </div>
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
          <LayerPanel enabledLayers={[...officialKeys, ...enabledLayers.filter(key => key === "heatmap")]} visible={visible} onToggle={onToggle} counts={counts} officialLayers={official} statuses={statuses} compact />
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

export function SheetHeader({ summary, collapsed, onCollapse, onBack, onDismiss }: {
  summary: string;
  collapsed: boolean;
  onCollapse: (collapsed: boolean) => void;
  onBack?: () => void;
  onDismiss: () => void;
}) {
  const start = useRef<{ id: number; x: number; y: number } | null>(null);
  const dragged = useRef(false);
  return <div className="atlas-sheet-head"
    onPointerDown={e => {
      if (!e.isPrimary || e.button !== 0) return;
      dragged.current = false;
      start.current = { id: e.pointerId, x: e.clientX, y: e.clientY };
      // Capture on the original button so a tap still activates that button.
      ((e.target as Element).closest("button") ?? e.currentTarget).setPointerCapture(e.pointerId);
    }}
    onPointerCancel={() => { start.current = null; }}
    onPointerUp={e => {
      const origin = start.current;
      if (!origin || origin.id !== e.pointerId) return;
      start.current = null;
      const dx = e.clientX - origin.x, dy = e.clientY - origin.y;
      dragged.current = Math.hypot(dx, dy) > 10;
      const action = sheetSwipe(dx, dy);
      if (action) onCollapse(action === "collapsed");
    }}
    onClickCapture={e => {
      if (e.detail && dragged.current) { e.preventDefault(); e.stopPropagation(); }
    }}>
    {onBack && !collapsed && <button type="button" className="atlas-sheet-back" onClick={onBack}>
      <Icon name="back" size={19}/>回到清單
    </button>}
    <button type="button" className="atlas-sheet-toggle" aria-expanded={!collapsed}
      aria-label={collapsed ? "展開災情資訊：" + summary : "收合災情資訊"} onClick={() => onCollapse(!collapsed)}>
      {(!onBack || collapsed) && <strong>{summary}</strong>}
      <span>{collapsed ? "展開" : "收合"}<Icon name="down" size={20}/></span>
    </button>
    <button type="button" className="atlas-sheet-close" aria-label="關閉災情資訊，返回地圖" onClick={onDismiss}>
      <Icon name="close" size={23}/>
    </button>
  </div>;
}

export function SelectedCase({ slug, c, detail, onClose, onCollapse }: {
  slug: string; c: PublicCase; detail: PublicCaseDetail | null; onClose: () => void; onCollapse: () => void;
}) {
  const timeline = detail?.timeline || [];
  const pull = useRef<{ x: number; y: number } | null>(null);
  return (
    <div className="atlas-case flex h-full flex-col"
      onTouchStart={e => {
        const touch = e.touches[0];
        pull.current = e.touches.length === 1 && e.currentTarget.scrollTop <= 0 &&
          e.currentTarget.parentElement?.querySelector(".atlas-sheet-head")?.clientHeight
          ? { x: touch.clientX, y: touch.clientY } : null;
      }}
      onTouchCancel={() => { pull.current = null; }}
      onTouchEnd={e => {
        const origin = pull.current, end = e.changedTouches[0];
        pull.current = null;
        if (origin && end && e.currentTarget.scrollTop <= 0 &&
          sheetSwipe(end.clientX - origin.x, end.clientY - origin.y, true) === "collapsed") onCollapse();
      }}>
      <div className="atlas-case-top flex justify-between gap-2 border-b px-3 py-2.5" style={{ borderColor: "var(--line)" }}>
        <span className="font-mono text-[16px] text-[var(--muted)]">{c.case_number}</span>
        <button type="button" onClick={onClose} className="af-hud-chip" aria-label="回到清單">
          <Icon name="back" size={19}/>回到清單
        </button>
      </div>
      <div className="atlas-case-body px-3 py-3">
        <div className="c-case-title">{c.title}<span className="atlas-mobile-number">{c.case_number}</span></div>
        <div className="mt-1 flex flex-wrap items-center gap-2 text-[16px]">
          <StatusPill status={c.status} phase={c.phase} />
          <SeverityTag severity={c.severity} />
          <span className="text-[var(--muted)]">{c.unique_reporter_count} 人回報</span>
        </div>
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
        <li>圓形圖示搭配文字顯示災情類別。右上角的黑色數字是回報人數，紅色驚嘆號表示含極高風險災情。</li>
        <li>圓圈中央的數字是附近災情的總數，點一下就能逐筆查看。放大地圖可分開附近的災點，同一位置會保留在一起。</li>
        <li>點選單一案件後，圓圈大小會隨回報人數及地圖縮放改變。實際影響範圍請以主管機關公告為準。</li>
        <li>地圖只顯示災點的大致位置。</li>
        <li className="flex items-center gap-2">
          <span className="inline-block h-0 w-5 flex-none border-t-[3px]" style={{ borderColor: "#dc2626" }} />
          <span>土石流潛勢溪流：粗紅＝紅色警戒、粗黃＝黃色警戒（水保署）</span>
        </li>
        <li className="flex items-center gap-2">
          <span className="inline-block h-3.5 w-5 flex-none rounded-sm" style={{ background: "linear-gradient(90deg,#93c5fd,#22c55e,#facc15,#ef4444)" }} />
          <span>雷達回波（氣象署）</span>
        </li>
        <li className="text-[16px] text-[var(--muted)]">已結案請到「災情總覽」查看。</li>
      </ul>
    </div>
  );
}
