"use client";

// Platform console: severity tiers on top, the LINE notification state, the
// map beside the review queue / case queue, then the working tabs below.
//
// Nothing enters the case queue unreviewed: cases wait in 待審核 (sorted by
// severity) until an officer decides 上報 EMIC／民間可處理／不成案.

import dynamic from "next/dynamic";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import ConsoleShell from "@/components/ConsoleShell";
import LayerPanel from "@/components/LayerPanel";
import EventFeed from "@/components/EventFeed";
import IntelPanel from "@/components/console/IntelPanel";
import LocateDialog from "@/components/console/LocateDialog";
import LinePanel, { LineStatusBanner } from "@/components/console/LinePanel";
import { CategoryBadge } from "@/lib/categoryIcons";
import TrendChart, { BreakdownBars } from "@/components/TrendChart";
import { EmptyState, ErrorBox, SeverityTag, Skeleton, StatusPill } from "@/components/ui";
import { api } from "@/lib/api";
import { groupNearbyCases, statusCounts } from "@/lib/caseGroups";
import { useMe } from "@/lib/auth";
import { useDemoMode } from "@/lib/useDemoMode";
import { fmtAgo, fmtDuration, fmtTime } from "@/lib/format";
import { CATEGORY_LABEL, CATEGORY_LAYER, LAYERS, ROLE_LABEL, SEVERITY_HEX, SEVERITY_LABEL, SEVERITY_ORDER } from "@/lib/labels";
import type { AuditEvent, CaseItem, ClusterRow, ConsoleOverview, GeoFeature, LayerStatusItem, LineStatus, MapFeature, MapFeatureCollection, PlatformDetail, ReportInternal, Severity } from "@/lib/types";
import { countsByLayer, keepIfSame, useOfficialLayers, useVisibleLayers } from "@/lib/usePortal";
import { portalHref, consoleHref, routeId } from "@/lib/safeUrl";

const TerrainMap = dynamic(() => import("@/components/TerrainMap"), { ssr: false, loading: () => <Skeleton className="h-full w-full" /> });

const WEATHER_LAYERS = ["radar", "rainfall", "official_alert", "water", "reservoir"];

// 「最新通報」 page size, and how far back one request can reach (the API's maximum)
const REPORTS_PAGE = 60;
const REPORTS_MAX = 500;

type QueueTab = "all" | "open" | "pending" | "active" | "community" | "submitted" | "done";
const queueFilter = (key: QueueTab) => key === "submitted" ? { status: "community_submitted" } : { phase: key };
const QUEUE_TABS: { key: QueueTab; label: string }[] = [
  { key: "all", label: "全部狀態" },
  // every case that is not finished yet: 待審核 + EMIC 處理中 + 民眾協助
  { key: "open", label: "全部未結案" },
  { key: "pending", label: "待審核" },
  { key: "active", label: "EMIC 處理中" },
  { key: "community", label: "民眾協助" },
  { key: "submitted", label: "待確認完成" },
  { key: "done", label: "已結案" },
];

function actionLabel(c: CaseItem): string {
  if (c.status === "pending_review") return "審核";
  if (c.status === "reported_emic" || c.status === "emic_processing") return "更新 EMIC";
  if (c.status === "community_submitted") return "確認完成";
  return "查看";
}

function SeverityCard({ severity, count, pending, active, onClick }: { severity: Severity; count: number; pending: number; active: boolean; onClick: () => void }) {
  const hex = SEVERITY_HEX[severity];
  return (
    <button type="button" onClick={onClick} aria-pressed={active} title="點選以篩選此嚴重度" className={`af-kpi relative overflow-hidden text-left ${active ? "ring-2" : ""}`} style={{ ["--tw-ring-color" as string]: hex }}>
      <span className="absolute inset-y-0 left-0 w-1.5" style={{ background: hex }} />
      <div className="flex items-baseline justify-between gap-2 pl-1.5">
        <span className="text-[16px] font-semibold" style={{ color: `var(--sev-${severity})` }}>
          <span className="max-md:text-[13px]">嚴重度 </span>{SEVERITY_LABEL[severity]}
        </span>
        {pending ? <span className="hidden rounded-full px-2 py-0.5 text-[13px] font-semibold md:inline text-[var(--ink)] bg-[var(--surface-3)]">{pending} 待審核</span> : null}
      </div>
      <div className="mt-1 pl-1.5 text-[34px] font-bold leading-none tabular-nums text-[var(--ink)]">{count}</div>
      <div className="mt-1 pl-1.5 text-[14px] text-[var(--muted)]">全部案件（含已結案）</div>
    </button>
  );
}

export default function PlatformConsolePage() {
  const id = routeId(useParams<{ id: string }>().id);
  const { can } = useMe();
  const demoMode = useDemoMode();
  const [platform, setPlatform] = useState<PlatformDetail | null>(null);
  const [overview, setOverview] = useState<ConsoleOverview | null>(null);
  const [map, setMap] = useState<MapFeatureCollection | null>(null);
  const [cases, setCases] = useState<CaseItem[]>([]);
  // The overview uses the same phase definitions as the unfiltered queue.
  const queueCounts: Record<QueueTab, number> = {
    all: overview?.cases_total ?? 0, open: overview?.cases_open ?? 0,
    pending: overview?.cases_pending ?? 0, active: overview?.cases_active ?? 0,
    community: overview?.cases_community ?? 0, submitted: overview?.cases_community_submitted ?? 0,
    done: overview?.cases_done ?? 0,
  };
  const [clusters, setClusters] = useState<ClusterRow[]>([]);
  const [reports, setReports] = useState<ReportInternal[]>([]);
  const [statuses, setStatuses] = useState<LayerStatusItem[]>([]);
  const [line, setLine] = useState<LineStatus | null>(null);
  const [audit, setAudit] = useState<AuditEvent[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [tab, setTab] = useState<"clusters" | "reports" | "line" | "layers" | "policy" | "intel" | "feed">("clusters");
  const tabsRef = useRef<HTMLDivElement | null>(null);
  const [layerPanel, setLayerPanel] = useState(false);
  // the LINE banner lives at the top of the page, the tabs far below it:
  // switch and scroll, otherwise the click looks like it did nothing
  const openTab = (next: typeof tab) => {
    setTab(next);
    requestAnimationFrame(() => tabsRef.current?.scrollIntoView({ behavior: "smooth", block: "start" }));
  };
  const [busy, setBusy] = useState<string | null>(null);
  const [locating, setLocating] = useState<ReportInternal | null>(null);
  const [locateNote, setLocateNote] = useState("");
  const [threeD, setThreeD] = useState(false);
  // reports with no position never join a spot, so they would otherwise be invisible outside 「最新通報」;
  // they come from their own query, not from the latest-reports page, so older ones stay listed
  const [unlocated, setUnlocated] = useState<ReportInternal[]>([]);
  // 「最新通報」 shows the newest REPORTS_PAGE rows; a pointed-at report further back widens it once
  const [reportLimit, setReportLimit] = useState(REPORTS_PAGE);
  const [reportsLimit, setReportsLimit] = useState(0); // the limit the rows on screen were loaded with
  const reportsSeq = useRef(0);
  // a LINE notification links here with ?tab=reports&report=<id>: open that tab and point at the row
  // (「查看這筆」 in the unlocated list points the same way, without the LINE wording)
  const [focusReport, setFocusReport] = useState<string | null>(null);
  const [focusFromLine, setFocusFromLine] = useState(false);
  useEffect(() => {
    const q = new URLSearchParams(window.location.search);
    const want = q.get("tab");
    if (want && ["clusters", "reports", "line", "layers", "policy", "intel", "feed"].includes(want)) {
      setTab(want as typeof tab);
      setFocusReport(q.get("report"));
      setFocusFromLine(true);
      window.setTimeout(() => tabsRef.current?.scrollIntoView({ behavior: "smooth", block: "start" }), 600);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const focusFound = Boolean(focusReport) && reports.some((r) => r.id === focusReport);
  // loaded as far back as the API goes and still not there
  const focusMissing = Boolean(focusReport) && !focusFound && reportsLimit >= REPORTS_MAX;
  useEffect(() => {
    if (!focusReport || tab !== "reports") return;
    if (!focusFound) {
      // older than the newest page: look further back before giving up
      if (reportsLimit === REPORTS_PAGE) setReportLimit(REPORTS_MAX);
      return;
    }
    document.getElementById(`report-${focusReport}`)?.scrollIntoView({ block: "center" });
    tabsRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  }, [focusReport, focusFound, tab, reportsLimit]);

  const [queue, setQueue] = useState<QueueTab>("all");
  const [category, setCategory] = useState("");
  const [town, setTown] = useState("");
  const [severity, setSeverity] = useState<Severity | "">("");

  const [group, setGroup] = useState<string[]>([]);
  const [restored, setRestored] = useState(false);
  const [limit, setLimit] = useState(200);
  const [total, setTotal] = useState(0);
  const queueKey = JSON.stringify([id, queue, severity, category, town]);
  const [loadedQueue, setLoadedQueue] = useState("");
  const [failedQueue, setFailedQueue] = useState("");
  const changingQueue = loadedQueue !== queueKey;
  const requestSeq = useRef(0);
  const mapRef = useRef<HTMLElement>(null);
  const hasFilters = Boolean(severity || town || category);
  const visibleCounts = !hasFilters ? queueCounts
    : queue === "all" && !changingQueue && failedQueue !== queueKey ? statusCounts(cases, total) : null;
  const queueRef = useRef<HTMLUListElement>(null);
  useEffect(() => {
    const q = new URLSearchParams(window.location.search);
    const initial = QUEUE_TABS.find((t) => t.key === q.get("queue"));
    setQueue(initial?.key || "all");
    setSeverity(SEVERITY_ORDER.find((v) => v === q.get("severity")) || "");
    setTown(q.get("town") || "");
    setCategory(q.get("category") || "");
    setLayerPanel(q.get("panel") === "1");
    setThreeD(q.get("terrain") === "1");
    const focus = routeId(q.get("focus"));
    if (focus) setSelectedId("case:" + focus);
    const selection = q.get("group")?.split(",").slice(0, 32).map(routeId).filter(Boolean);
    if (selection?.length && selection.includes(focus)) setGroup(selection.map((key) => "case:" + key));
    setRestored(true);
  }, [id]);

  const filters = new URLSearchParams({ queue });
  if (severity) filters.set("severity", severity);
  if (town) filters.set("town", town);
  if (category) filters.set("category", category);
  if (threeD) filters.set("terrain", "1");
  if (layerPanel) filters.set("panel", "1");
  const filterText = filters.toString();
  // Carry the visible selection through the detail link, without serialising map data.
  const detailFilters = new URLSearchParams(filters);
  if (group.length && group.length <= 32) detailFilters.set("group", group.map((key) => key.slice(5)).join(","));
  const caseHref = (caseId: string) => consoleHref(id, caseId) + "?" + detailFilters + "&focus=" + routeId(caseId);
  useEffect(() => {
    if (!restored) return;
    const query = new URLSearchParams(window.location.search);
    for (const k of ["queue", "severity", "category", "town", "terrain", "panel", "focus", "group"]) query.delete(k);
    new URLSearchParams(filterText).forEach((v, k) => query.set(k, v));
    if (selectedId?.startsWith("case:")) query.set("focus", selectedId.slice(5));
    window.history.replaceState(null, "", consoleHref(id) + "?" + query);
  }, [filterText, restored, id, selectedId]);

  function clearSelection() {
    if (queueRef.current) queueRef.current.scrollTop = 0;
    setSelectedId(null);
    setGroup([]);
    setLimit(200);
  }
  function chooseQueue(next: QueueTab) {
    clearSelection();
    setQueue(next);
  }
  function chooseCard(next: QueueTab, level: Severity | "" = "") {
    chooseQueue(next);
    setTown("");
    setCategory("");
    setSeverity(level);
  }

  const load = useCallback(async () => {
    try {
      const [p, o, m] = await Promise.all([api.getPlatform(id), api.consoleOverview(id), api.consoleMap(id)]);
      setPlatform(p);
      setOverview(o);
      setMap((prev) => keepIfSame(prev, m));
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    }
  }, [id]);
  const loadCases = useCallback(() => {
    if (!restored) return;
    const seq = ++requestSeq.current;
    const fetchQueue = async () => {
      const items: CaseItem[] = [];
      let count = 0;
      do {
        const page = await api.consoleCases(id, {
          ...queueFilter(queue), sort: queue === "done" ? "updated_desc" : "severity_desc",
          category: category || undefined, town: town || undefined, severity: severity || undefined,
          limit: Math.min(500, limit - items.length), offset: items.length,
        });
        if (seq !== requestSeq.current) return;
        items.push(...page.items);
        count = page.total;
        if (!page.items.length) break;
      } while (items.length < Math.min(count, limit));
      setLoadedQueue(queueKey);
      setFailedQueue("");
      setCases(items);
      setTotal(count);
    };
    fetchQueue().catch(() => {
      if (seq === requestSeq.current) setFailedQueue(queueKey);
    });
  }, [id, queue, category, town, severity, restored, limit, queueKey]);
  const loadSide = useCallback(() => {
    api.consoleClusters(id, { status: "open" }).then((r) => setClusters(r.items)).catch(() => undefined);
    const seq = ++reportsSeq.current;
    api
      .consoleReports(id, { limit: reportLimit })
      .then((r) => {
        if (seq !== reportsSeq.current) return; // a newer (wider) request is on its way
        setReports(r.items);
        setReportsLimit(reportLimit);
      })
      .catch(() => undefined);
    api.consoleReports(id, { unlocated: true, limit: REPORTS_MAX }).then((r) => setUnlocated(r.items)).catch(() => undefined);
    api.consoleLayerStatuses(id).then((r) => setStatuses(r.items)).catch(() => undefined);
    api.lineStatus(id).then(setLine).catch(() => undefined);
  }, [id, reportLimit]);

  useEffect(() => {
    load();
    loadSide();
    const a = window.setInterval(() => {
      if (!document.hidden) load();
    }, 20000);
    const b = window.setInterval(() => {
      if (!document.hidden) loadSide();
    }, 40000);
    return () => {
      window.clearInterval(a);
      window.clearInterval(b);
    };
  }, [load, loadSide]);
  useEffect(() => {
    loadCases();
    const t = window.setInterval(() => {
      if (!document.hidden) loadCases();
    }, 20000);
    return () => window.clearInterval(t);
  }, [loadCases]);

  useEffect(() => {
    if (tab !== "feed") return;
    api.audit(id, 120).then((r) => setAudit(r.items)).catch(() => undefined);
  }, [tab, id]);

  const layerKey = (platform?.layers ?? []).join(",");
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const layers = useMemo(() => platform?.layers ?? [], [layerKey]);
  const { visible, toggle, setVisible } = useVisibleLayers(layers, "console", id);
  const fetcher = useCallback((layer: string) => api.consoleLayer(id, layer), [id]);
  const official = useOfficialLayers(layers, visible, fetcher);
  const features = useMemo(() => map?.features ?? [], [map]);
  const counts = useMemo(() => countsByLayer(features), [features]);
  const showOnMap = (c: CaseItem) => {
    if (!group.includes("case:" + c.id)) setGroup([]);
    setSelectedId("case:" + c.id);
    setVisible((v) => ({ ...v, incident_cases: true, [CATEGORY_LAYER[c.category] || "other"]: true }));
  };
  const onGroup = useCallback((rows: MapFeature[]) => {
    setLayerPanel(false);
    setGroup(rows.map((f) => f.id));
    setSelectedId(rows[0].id);
  }, []);
  const onSelect = useCallback((f: MapFeature | GeoFeature | null) => {
    const caseId = f?.properties.case_id;
    const pin = caseId && features.find((v) => v.id === "case:" + caseId);
    if (pin) { onGroup([pin]); return; }
    setGroup([]);
    setSelectedId(f?.id ?? null);
    if (f?.properties.layer === "report_clusters") {
      setTab("clusters");
      requestAnimationFrame(() => document.getElementById(f.id)?.scrollIntoView({ block: "center" }));
    }
  }, [features, onGroup]);
  // possible duplicates are listed next to each other wherever they can still be merged
  const grouped = queue === "pending" || queue === "open";
  const caseGroups = useMemo(() => (grouped ? groupNearbyCases(cases) : cases.map((c) => [c])), [grouped, cases]);
  const groupRows = group.map((key) => features.find((f) => f.id === key)).filter((v): v is MapFeature => !!v);
  const hasGroup = groupRows.length > 0;
  useEffect(() => {
    // Wait for React to mount the results before moving focus from the map.
    if (!hasGroup || window.innerWidth >= 1280) return;
    const region = document.getElementById("selected-cases");
    region?.focus({ preventScroll: true });
    region?.scrollIntoView({ block: "center" });
  }, [group, hasGroup]);
  useEffect(() => {
    if (!selectedId || !queueRef.current) return;
    const row = document.getElementById("row-" + selectedId);
    if (row) queueRef.current.scrollTop = row.offsetTop - queueRef.current.clientHeight / 3;
  }, [selectedId, cases]);

  async function promote(clusterId: string) {
    setBusy(clusterId);
    try {
      await api.promoteCluster(id, clusterId);
      await Promise.all([load(), loadSide()]);
      setQueue("pending");
      loadCases();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  const policy = platform?.configuration?.cluster_policy;
  const [policyDraft, setPolicyDraft] = useState<{ required_unique_reporters: number; radius_meters: number; time_window_minutes: number } | null>(null);
  useEffect(() => {
    if (policy && !policyDraft) setPolicyDraft({ required_unique_reporters: policy.required_unique_reporters, radius_meters: policy.radius_meters, time_window_minutes: policy.time_window_minutes });
  }, [policy, policyDraft]);

  async function savePolicy() {
    if (!policyDraft) return;
    setBusy("policy");
    try {
      await api.updatePlatform(id, { cluster_policy: policyDraft });
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  const center: [number, number] = platform?.configuration?.map?.center ?? [platform?.center_lat ?? 23.91, platform?.center_lon ?? 120.69];
  const pendingBySev = Object.fromEntries((overview?.pending_by_severity || []).map((s) => [s.key, s.count]));
  const totalsBySeverity = Object.fromEntries((overview?.by_severity || []).map((s) => [s.key, s.count]));

  return (
    <ConsoleShell wide crumbs={[{ href: "/console", label: "災害平台" }, { label: platform?.name || "…" }]}>
      {error ? (
        <div className="mb-3">
          <ErrorBox message={error} onRetry={load} />
        </div>
      ) : null}
      <div className="mb-4 flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-[28px] font-bold text-[var(--ink)]">{platform?.name || <Skeleton className="inline-block h-7 w-64" />}</h1>
          {platform ? (
            <div className="mt-0.5 text-[15px] text-[var(--muted)]">
              {platform.county} {platform.towns.join("、")} · {platform.configuration?.hazard_labels?.join("、")} · {platform.status === "published" ? "已發布" : "未發布"}
              {overview ? ` · 更新 ${fmtTime(overview.generated_at)}` : ""}
            </div>
          ) : null}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {platform ? (
            <>
              <a href={portalHref(platform.slug)} target="_blank" rel="noreferrer" className="af-btn af-btn-secondary">
                民眾通報網站 ↗
              </a>
              <a href={portalHref(platform.slug, "wall")} target="_blank" rel="noreferrer" className="af-btn af-btn-secondary" title="全螢幕戰情牆（自動輪播）">
                戰情牆 ↗
              </a>
              <button
                type="button"
                className="af-btn af-btn-secondary"
                title="縣府網站嵌入用的地圖語法"
                onClick={() => {
                  const code = `<iframe src="${platform.embed_url}" width="100%" height="560" style="border:0" loading="lazy" title="災情地圖"></iframe>`;
                  navigator.clipboard?.writeText(code);
                  window.alert(`已複製嵌入語法：\n\n${code}`);
                }}
              >
                複製嵌入地圖語法
              </button>
            </>
          ) : null}
          {platform && demoMode && can("manage_platforms") ? (
            <button
              type="button"
              className="af-btn af-btn-ghost"
              disabled={busy === "demo"}
              title="把南投豪雨示範情境帶入這個平台（標示為示範）"
              onClick={async () => {
                const has = (overview?.cases_total ?? 0) > 0;
                if (has && !window.confirm("此平台已有案件。要清除現有通報與案件，重新帶入示範資料嗎？")) return;
                setBusy("demo");
                try {
                  await api.seedPlatformDemo(id, has);
                  await load();
                  loadCases();
                  loadSide();
                } catch (e) {
                  setError((e as Error).message);
                } finally {
                  setBusy(null);
                }
              }}
            >
              {busy === "demo" ? "帶入中…" : (overview?.cases_total ?? 0) > 0 ? "重新帶入示範資料" : "帶入示範資料"}
            </button>
          ) : null}
        </div>
      </div>

      {can("manage_line") && line && (
        <div className="mb-4"><LineStatusBanner status={line} onOpen={() => openTab("line")} /></div>
      )}

      {/* severity tiers first: what matters most is what is most severe */}
      <div className="af-kpi-row mb-3 grid grid-cols-3 gap-2 md:gap-3 xl:grid-cols-6">
        {overview ? (
          <>
            {SEVERITY_ORDER.map((s) => (
              <SeverityCard key={s} severity={s} count={totalsBySeverity[s] || 0} pending={pendingBySev[s] || 0} active={severity === s} onClick={() => chooseCard("all", s)} />
            ))}
            <button type="button" onClick={() => chooseCard("pending")} className="af-kpi text-left" style={{ borderColor: overview.cases_pending ? "var(--st-pending)" : undefined }}>
              <div className="text-[16px] font-semibold text-[var(--st-pending)]">待審核</div>
              <div className="mt-1 text-[34px] font-bold leading-none tabular-nums text-[var(--ink)]">{overview.cases_pending}</div>
              <div className="mt-1 text-[14px] text-[var(--muted)]">{overview.median_review_minutes != null ? `審核中位 ${fmtDuration(overview.median_review_minutes)}` : "需決定處理方式"}</div>
            </button>
            <button type="button" onClick={() => chooseCard("submitted")} className="af-kpi text-left" style={{ borderColor: overview.cases_community_submitted ? "var(--st-community)" : undefined }}>
              <div className="text-[16px] font-semibold text-[var(--st-community)]"><span className="sm:hidden">待確認</span><span className="hidden sm:inline">待確認完成</span></div>
              <div className="mt-1 text-[34px] font-bold leading-none tabular-nums text-[var(--ink)]">{overview.cases_community_submitted}</div>
              <div className="mt-1 text-[14px] text-[var(--muted)]">民眾已上傳處理照片</div>
            </button>
          </>
        ) : (
          [0, 1, 2, 3, 4, 5].map((i) => <Skeleton key={i} className="h-[112px]" />)
        )}
      </div>

      <div className="grid gap-4 xl:grid-cols-12">
        {/* queue */}
        <aside className="af-panel flex min-w-0 flex-col xl:order-2 xl:col-span-5">
          <div className="border-b p-3" style={{ borderColor: "var(--line)" }}>
            <div className="grid grid-cols-2 items-center gap-1.5 sm:flex sm:flex-wrap">
              {QUEUE_TABS.map((t) => (
                <button key={t.key} type="button" onClick={() => chooseQueue(t.key)} aria-pressed={queue === t.key} className={`inline-flex min-h-11 items-center justify-between gap-1 rounded-md px-2 py-2 text-[16px] max-[350px]:px-1 max-[350px]:text-[15px] first:max-sm:col-span-2 font-medium transition ${queue === t.key ? "bg-[var(--brand)] text-white" : "bg-[var(--surface-3)] text-[var(--ink-2)] hover:text-[var(--ink)]"}`}>
                  {t.label}
                  {visibleCounts && <span className={`rounded-full px-1.5 text-[13px] ${queue === t.key ? "bg-white/20" : "bg-white text-[var(--muted)]"}`}>{visibleCounts[t.key]}</span>}
                </button>
              ))}
            </div>
            <div className="mt-2 grid grid-cols-2 gap-1.5 sm:grid-cols-3">
              <select className="af-input min-h-11 min-w-0 !px-2 !py-1.5 !text-[16px] last:max-sm:col-span-2" value={severity} aria-label="嚴重度" onChange={(e) => { clearSelection(); setSeverity(e.target.value as Severity | ""); }}>
                <option value="">所有嚴重度</option>
                {SEVERITY_ORDER.map((s) => (
                  <option key={s} value={s}>
                    嚴重度 {SEVERITY_LABEL[s]}
                  </option>
                ))}
              </select>
              <select className="af-input min-h-11 min-w-0 !px-2 !py-1.5 !text-[16px] last:max-sm:col-span-2" value={town} aria-label="鄉鎮" onChange={(e) => { clearSelection(); setTown(e.target.value); }}>
                <option value="">所有鄉鎮</option>
                {(platform?.towns || []).map((t) => (
                  <option key={t} value={t}>
                    {t}
                  </option>
                ))}
              </select>
              <select className="af-input min-h-11 min-w-0 !px-2 !py-1.5 !text-[16px] last:max-sm:col-span-2" value={category} aria-label="災情類別" onChange={(e) => { clearSelection(); setCategory(e.target.value); }}>
                <option value="">所有類別</option>
                {((platform?.scenario?.report_categories as { key: string; label: string }[]) || []).map((c) => (
                  <option key={c.key} value={c.key}>
                    {c.label}
                  </option>
                ))}
              </select>
            </div>
            {hasFilters && (
              <div className="mt-2 flex items-center justify-between gap-2">
                <span role="status" className="text-[15px] font-semibold">{!changingQueue && (severity
                  ? `嚴重度${SEVERITY_LABEL[severity]}・${QUEUE_TABS.find(t => t.key === queue)?.label} ${total} 件`
                  : `篩選結果 ${total} 件`)}</span>
                <button type="button" className="af-btn af-btn-secondary min-h-11" onClick={() => chooseCard(queue)}>清除篩選</button>
              </div>
            )}
            {queue === "pending" ? <div className="mt-2 text-[14px] text-[var(--muted)]">依嚴重程度排序，500 公尺、24 小時內的相似災情排在一起。審核後才會進入案件佇列。</div> : null}
            {queue === "open" ? <div className="mt-2 text-[14px] text-[var(--muted)]">所有尚未結案的案件（待審核、EMIC 處理中、民眾協助），依嚴重程度排序，500 公尺、24 小時內的相似災情排在一起。</div> : null}
          </div>
          {groupRows.length > 0 && (
            <section id="selected-cases" tabIndex={-1} className="border-b border-[var(--line)] bg-[var(--surface-2)] p-3" aria-label="地圖選取案件">
              <div className="mb-2 flex items-center justify-between gap-2">
                <strong>地圖選取 · {groupRows.length} 件</strong>
                <button type="button" className="af-btn af-btn-secondary" onClick={clearSelection}>清除選取</button>
              </div>
              <div className="max-h-60 space-y-1.5 overflow-y-auto">
                {groupRows.map((f) => (
                  <div key={f.id} className="flex items-center gap-2">
                    <button type="button" aria-pressed={selectedId === f.id} onClick={() => {
                      setSelectedId(f.id);
                      if (window.innerWidth < 1280) {
                        setLayerPanel(false);
                        mapRef.current?.scrollIntoView({ block: "center" });
                      }
                    }}
                      className="min-w-0 flex-1 rounded-md border border-[var(--line)] p-2 text-left aria-pressed:border-[var(--focus)] aria-pressed:bg-[var(--surface-3)]">
                      <span className="flex flex-wrap items-center justify-between gap-x-1">
                        <strong>{f.properties.town}{f.properties.category_label}</strong>
                        <span className="text-sm">{f.properties.status_label}</span>
                      </span>
                      <span className="block text-sm tabular-nums text-[var(--muted)]">{f.properties.case_number} · {fmtTime(f.properties.created_at)}</span>
                    </button>
                    <Link href={caseHref(f.properties.case_id)} className="af-btn af-btn-secondary min-h-11" aria-label={`查看 ${f.properties.case_number} 詳情`}>詳情</Link>
                  </div>
                ))}
              </div>
            </section>
          )}
          <ul ref={queueRef} className="relative max-h-[640px] flex-1 divide-y overflow-y-auto xl:max-h-[calc(100vh-360px)]" style={{ borderColor: "var(--line)" }}>
            {failedQueue === queueKey ? (
              <li role="alert" className="p-4">
                未能載入案件。<button type="button" className="af-btn af-btn-secondary min-h-11" onClick={() => { setFailedQueue(""); loadCases(); }}>重新載入</button>
              </li>
            ) : changingQueue ? (
              <li role="status" className="p-4">正在載入案件…</li>
            ) : cases.length === 0 ? (
              <li className="p-6 text-center text-[16px] text-[var(--muted)]">{queue === "pending" ? "目前沒有待審核的災情。" : "沒有符合條件的案件。"}</li>
            ) : (
              caseGroups.flatMap((rows) => rows.map((c, i) => (
                <li key={c.id} id={"row-case:" + c.id} className={`af-row-hover relative ${i ? "ml-5" : ""} cursor-pointer py-3 pl-5 pr-3 ${selectedId === `case:${c.id}` ? "bg-[var(--surface-2)]" : ""}`} onClick={() => showOnMap(c)}>
                  <span className="absolute inset-y-0 left-0 w-1.5" style={{ background: SEVERITY_HEX[c.severity] }} />
                  {rows.length > 1 && i === 0 && (
                    <div className="mb-1.5 text-[15px] font-semibold text-[var(--ink)]">相近災情 {rows.length} 件，可能是同一事件，請開啟待審核案件比對併案</div>
                  )}
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2 text-[13px] text-[var(--muted)]">
                        <span className="font-mono">{c.case_number}</span>
                        <SeverityTag severity={c.severity} />
                      </div>
                      <Link href={caseHref(c.id)} className="mt-0.5 flex items-center gap-2 text-[17px] font-semibold text-[var(--ink)] hover:underline" onClick={(e) => e.stopPropagation()}>
                        <CategoryBadge category={c.category} size={28} />
                        <span className="truncate">{c.title}</span>
                      </Link>
                      <div className="mt-0.5 text-[14px] text-[var(--muted)]">
                        {c.town} · {c.unique_reporter_count} 人回報 · {fmtAgo(c.created_at)}
                        {c.emic_status ? ` · EMIC：${c.emic_status}` : ""}
                      </div>
                    </div>
                    <div className="flex flex-none flex-col items-end gap-1.5">
                      <StatusPill status={c.status} phase={c.phase} console />
                      <button type="button" className="af-btn af-btn-secondary min-h-11"
                        aria-label={"在地圖定位 " + c.case_number} onClick={(e) => {
                          e.stopPropagation();
                          showOnMap(c);
                          if (window.innerWidth < 1280) {
                            setLayerPanel(false);
                            mapRef.current?.scrollIntoView({ block: "center" });
                          }
                        }}>
                        地圖定位
                      </button>
                      <Link href={caseHref(c.id)} className={`af-btn min-h-11 w-full ${c.status === "pending_review" || c.status === "community_submitted" ? "af-btn-primary" : "af-btn-secondary"}`} onClick={(e) => e.stopPropagation()}>
                        {actionLabel(c)}
                      </Link>
                    </div>
                  </div>
                </li>
              )))
            )}
          </ul>
          {!changingQueue && failedQueue !== queueKey && total > cases.length && <button type="button" className="af-btn af-btn-secondary m-3" onClick={() => setLimit((n) => n + 200)}>載入更多（{cases.length} / {total}）</button>}
        </aside>

        {/* map */}
        <section ref={mapRef} data-map-container className="af-panel relative min-w-0 overflow-hidden xl:order-1 xl:col-span-7">
          <div className="h-[560px] xl:h-[calc(100vh-240px)] xl:min-h-[620px]">
            {platform ? (
              <TerrainMap center={center} zoom={platform.configuration?.map?.zoom ?? 11} features={features} officialLayers={official} visible={visible} enabledLayers={layers} selectedId={selectedId} onSelect={onSelect} onGroup={onGroup} threeD={threeD} fitToData fitPadding={{ top: 140, bottom: 60, left: layerPanel ? 300 : 96, right: 96 }}
                fitPaddingNarrow={{ top: 167, bottom: 48, left: 56, right: 56 }} />
            ) : (
              <Skeleton className="h-full w-full" />
            )}
          </div>
          <div className="absolute left-2 top-2 z-[5] w-[240px] max-w-[calc(100%-1rem)]">
            <button type="button" data-map-overlay onClick={() => setLayerPanel((v) => !v)} aria-expanded={layerPanel} className="af-btn af-btn-secondary mb-1 shadow-md">
              {layerPanel ? "收合地圖篩選 ▲" : "地圖篩選與圖例 ▼"}
            </button>
            <div className={`af-panel max-h-[480px] overflow-y-auto p-3 shadow-md ${layerPanel ? "" : "hidden"}`}>
              <div className="mb-2 flex items-center gap-1.5">
                <button type="button" className={`af-hud-chip ${threeD ? "af-hud-chip-on" : ""}`} onClick={() => setThreeD((v) => !v)}>
                  {threeD ? "3D 地形" : "2D"}
                </button>
              </div>
              <div className="mb-2 border-b pb-2" style={{ borderColor: "var(--line)" }}>
                <div className="af-eyebrow mb-1">天氣</div>
                <div className="flex flex-wrap items-center gap-1">
                  {WEATHER_LAYERS.filter((k) => layers.includes(k)).map((k) => {
                    const meta = LAYERS[k];
                    const data = official[k];
                    const st = statuses.find((x) => x.layer === k);
                    const on = visible[k] === true;
                    const disabled = st?.status === "disabled";
                    return (
                      <button key={k} type="button" disabled={disabled} onClick={() => toggle(k)} aria-pressed={on} className={`af-hud-chip ${on ? "af-hud-chip-on" : ""}`} title={disabled ? st?.detail || "尚未設定資料來源" : meta?.label}>
                        <span className="inline-block h-2 w-2 rounded-sm" style={{ background: disabled ? "var(--line-2)" : meta?.hex }} />
                        {meta?.label}
                        {on && !data ? <span className="af-spinner !h-2.5 !w-2.5" /> : null}
                        {disabled ? <span className="opacity-60">·未設定</span> : null}
                      </button>
                    );
                  })}
                </div>
              </div>
              <LayerPanel enabledLayers={layers} visible={visible} onToggle={toggle} counts={counts} officialLayers={official} statuses={statuses} compact />
            </div>
          </div>
        </section>
      </div>

      {locating && (
        <LocateDialog platformId={id} report={locating} center={center} zoom={platform?.configuration?.map?.zoom ?? 11}
          onClose={() => setLocating(null)}
          onDone={(message) => { setLocating(null); setLocateNote(message); load(); loadSide(); loadCases(); }} />
      )}
      {/* lower section */}
      <div ref={tabsRef} className="mt-4 grid gap-4 xl:grid-cols-12">
        <section className="af-panel min-w-0 xl:col-span-8">
          <div className="flex flex-wrap items-center gap-1 border-b px-2 py-2" style={{ borderColor: "var(--line)" }}>
            {(
              [
                ["clusters", `未成案通報 (${clusters.length + unlocated.length})`],
                ["reports", "最新通報"],
                ["line", "LINE 通知"],
                ["policy", "成案規則"],
                ["layers", "圖層狀態"],
                ["intel", "官方情資"],
                ["feed", "事件紀錄"],
              ] as const
            ).map(([k, label]) => (
              <button key={k} type="button" onClick={() => setTab(k)} aria-pressed={tab === k} className={`min-h-11 rounded px-3 py-2 text-[15px] ${tab === k ? "bg-[var(--surface-3)] font-semibold text-[var(--ink)]" : "text-[var(--muted)] hover:text-[var(--ink)]"}`}>
                {label}
              </button>
            ))}
          </div>
          <div className="max-h-[560px] overflow-auto">
            {tab === "clusters" && locateNote ? <div role="status" className="border-b px-4 py-2.5 text-[16px] font-semibold text-[var(--ink)]" style={{ borderColor: "var(--line)" }}>{locateNote}</div> : null}
            {tab === "clusters" ? (
              clusters.length === 0 && unlocated.length === 0 ? (
                <div className="p-5 text-[15px] text-[var(--muted)]">目前沒有尚未成案的通報。</div>
              ) : (
                <div className="overflow-x-auto">
                <div className="border-b px-4 py-2.5 text-[14px] text-[var(--muted)]" style={{ borderColor: "var(--line)" }}>
                  同一地點有 {policy?.required_unique_reporters ?? 2} 位以上民眾回報才會自動成案並進入「待審核」；還沒達到門檻的地點列在這裡，承辦可按「人工成案」。
                </div>
                {unlocated.length ? (
                  <div className="border-b border-l-4 border-b-[var(--line)] border-l-[#f79009] bg-[var(--surface-2)] px-4 py-3">
                    <div className="text-[15px] font-semibold text-[var(--ink)]">沒有定位的通報（{unlocated.length}）</div>
                    <div className="text-[14px] text-[var(--ink-2)]">民眾送出時沒有提供位置，系統無法自動歸到地點。請依民眾填的地點、描述或聯絡方式確認後，按「補上位置」。</div>
                    <ul className="mt-2 space-y-1.5">
                      {unlocated.map((r) => (
                        <li key={r.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[15px]">
                          <span className="font-mono text-[13px] text-[var(--muted)]">{fmtTime(r.created_at)}</span>
                          <span className="font-medium text-[var(--ink)]">{CATEGORY_LABEL[r.category] || r.category}</span>
                          <span className="max-w-md text-[var(--ink-2)]">{[r.address && `地點：${r.address}`, r.description].filter(Boolean).join("　") || "（沒有填地點和描述）"}</span>
                          {can("review_cases") && <button type="button" className="af-btn af-btn-primary min-h-11" onClick={() => { setLocateNote(""); setLocating(r); }}>補上位置</button>}
                          <button type="button" className="af-btn af-btn-secondary min-h-11" onClick={() => { setFocusReport(r.id); setFocusFromLine(false); setTab("reports"); }}>
                            查看這筆 →
                          </button>
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}
                {clusters.length ? (
                <table className="af-table af-table-stack min-w-[640px]">
                  <thead>
                    <tr>
                      <th>災情</th>
                      <th>鄉鎮</th>
                      <th>回報者／筆數</th>
                      <th>嚴重度</th>
                      <th>最近回報</th>
                      <th className="text-right">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {clusters.map((c) => (
                      <tr key={c.cluster_id} id={"cluster:" + c.cluster_id} className={`af-row-hover cursor-pointer ${selectedId === `cluster:${c.cluster_id}` ? "bg-[var(--surface-2)]" : ""}`} onClick={() => setSelectedId(`cluster:${c.cluster_id}`)}>
                        <td className="font-medium">{c.category_label || CATEGORY_LABEL[c.category]}</td>
                        <td>{c.town || "—"}</td>
                        <td className="tabular-nums">
                          {c.unique_reporter_count} 人 / {c.report_count} 筆
                        </td>
                        <td>
                          <SeverityTag severity={c.severity} withLabel={false} />
                        </td>
                        <td className="text-[var(--muted)]">{fmtAgo(c.last_reported_at)}</td>
                        <td className="text-right">
                          {can("review_cases") ? (
                            <button type="button" className="af-btn af-btn-secondary" disabled={busy === c.cluster_id} onClick={(e) => { e.stopPropagation(); promote(c.cluster_id); }} title="未達多人回報門檻，但判斷可信：直接送入審核">
                              人工成案
                            </button>
                          ) : null}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                ) : null}
                </div>
              )
            ) : null}
            {tab === "reports" ? (
              <div className="overflow-x-auto">
              {focusMissing ? (
                <div className="border-b px-4 py-2.5 text-[15px] text-[#93370d]" style={{ borderColor: "var(--line)", background: "#fffaeb" }}>
                  找不到{focusFromLine ? " LINE 通知" : "您要查看"}的那筆通報：它不在最新 {REPORTS_MAX} 筆之內，或不屬於這個平台。
                </div>
              ) : null}
              <table className="af-table af-table-stack min-w-[720px]">
                <thead>
                  <tr>
                    <th>時間</th>
                    <th>災情</th>
                    <th>地點</th>
                    <th>回報者</th>
                    <th>分級</th>
                    <th>狀態</th>
                  </tr>
                </thead>
                <tbody>
                  {reports.map((r) => (
                    <tr key={r.id} id={`report-${r.id}`} className="af-row-hover" style={r.id === focusReport ? { background: "var(--surface-3)", boxShadow: "inset 4px 0 0 #f79009" } : undefined}>
                      <td className="whitespace-nowrap font-mono text-[13px] text-[var(--muted)]">
                        {r.id === focusReport ? <div className="mb-0.5 font-sans text-[13px] font-bold text-[var(--ink)]">{focusFromLine ? "LINE 通知的這筆" : "您要查看的這筆"}</div> : null}
                        {fmtTime(r.created_at)}</td>
                      <td>
                        <div className="font-medium">{CATEGORY_LABEL[r.category] || r.category}</div>
                        <div className="max-w-xs truncate text-[14px] text-[var(--muted)]">{r.description}</div>
                      </td>
                      <td className="text-[15px]">
                        {r.town}
                        <div className="text-[13px] text-[var(--muted)]">{r.address}</div>
                      </td>
                      <td className="text-[15px]">
                        {ROLE_LABEL[r.reporter_role] || r.reporter_role}
                        <div className="text-[13px] text-[var(--muted)]">
                          {r.pii_hidden ? "已留聯絡資料（開啟案件查看）" : r.has_identity ? "已留識別" : "匿名"}
                          {r.notify_opt_in ? " · 訂閱進度" : ""}
                        </div>
                      </td>
                      <td>
                        <SeverityTag severity={r.triage_severity} withLabel={false} />
                      </td>
                      <td className="text-[15px]">
                        {r.case_id ? (
                          <Link href={caseHref(r.case_id)} className="text-[var(--focus)] hover:underline">
                            已成案
                          </Link>
                        ) : r.status === "rejected" ? (
                          "已排除"
                        ) : r.cluster_id ? (
                          "未達門檻"
                        ) : (
                          "無座標"
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              </div>
            ) : null}
            {tab === "line" ? (
              <div className="p-4">
                <LinePanel platformId={id} canManage={can("manage_line")} onChange={setLine} />
              </div>
            ) : null}
            {tab === "layers" ? (
              <div className="overflow-x-auto">
              <table className="af-table af-table-stack min-w-[560px]">
                <thead>
                  <tr>
                    <th>圖層</th>
                    <th>類型</th>
                    <th>來源</th>
                    <th>狀態</th>
                  </tr>
                </thead>
                <tbody>
                  {statuses.map((s) => (
                    <tr key={s.layer}>
                      <td className="font-medium">{s.name}</td>
                      <td>{s.kind === "official" ? "官方資料" : "平台資料"}</td>
                      <td className="font-mono text-[13px] text-[var(--muted)]">{s.source || "—"}</td>
                      <td>
                        <span className="inline-flex items-center gap-1.5">
                          <span className="h-2 w-2 rounded-full" style={{ background: s.status === "ok" || s.status === "ready" ? "var(--st-done)" : s.status === "unavailable" ? "var(--sev-high)" : "var(--st-pending)" }} />
                          {s.status === "ok" ? "正常" : s.status === "ready" ? "可介接" : s.status === "unavailable" ? "上游無法取得" : "未設定金鑰"}
                        </span>
                        {s.detail ? <div className="text-[13px] text-[var(--muted)]">{s.detail}</div> : null}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              </div>
            ) : null}
            {tab === "policy" && policyDraft ? (
              <div className="p-5">
                <div className="grid max-w-2xl grid-cols-1 gap-3 sm:grid-cols-3">
                  {(
                    [
                      ["required_unique_reporters", "不同回報者門檻（人）"],
                      ["radius_meters", "同地點半徑（公尺）"],
                      ["time_window_minutes", "時間窗（分鐘）"],
                    ] as const
                  ).map(([k, label]) => (
                    <label key={k}>
                      <span className="af-label">{label}</span>
                      <input type="number" className="af-input mt-1" value={policyDraft[k]} disabled={!can("manage_platforms")} onChange={(e) => setPolicyDraft({ ...policyDraft, [k]: Number(e.target.value) })} />
                    </label>
                  ))}
                </div>
                <div className="mt-3 flex flex-wrap items-center gap-3">
                  {can("manage_platforms") ? (
                    <button type="button" className="af-btn af-btn-primary" disabled={busy === "policy"} onClick={savePolicy}>
                      儲存規則
                    </button>
                  ) : (
                    <span className="text-[14px] text-[var(--muted)]">成案規則由系統管理者或業務主管設定。</span>
                  )}
                  <span className="text-[14px] text-[var(--muted)]">同一地點達門檻會自動成案並進入待審核；同一人重複送出只計一次。變更只影響之後的通報。</span>
                </div>
              </div>
            ) : null}
            {tab === "intel" ? <IntelPanel platformId={id} enabledLayers={layers} cases={cases} selectedCase={cases.find((c) => `case:${c.id}` === selectedId) || null} active={tab === "intel"} /> : null}
            {tab === "feed" ? (
              audit.length === 0 ? (
                <div className="p-5 text-[15px] text-[var(--muted)]">尚無事件。</div>
              ) : (
                <ul className="divide-y text-[15px]" style={{ borderColor: "var(--line)" }}>
                  {audit.map((e) => (
                    <li key={e.id} className="flex gap-3 px-3 py-2">
                      <span className="w-28 flex-none font-mono text-[13px] text-[var(--muted)]">{fmtTime(e.created_at)}</span>
                      <span className="w-48 flex-none font-mono text-[13px] text-[var(--ink-2)]">{e.event_type}</span>
                      <span className="truncate text-[var(--muted)]">
                        {e.payload.case_number ? `${e.payload.case_number} ` : ""}
                        {e.payload.to_status ? `→ ${e.payload.to_status} ` : ""}
                        {e.payload.actor_name ? `(${e.payload.actor_name})` : ""}
                      </span>
                    </li>
                  ))}
                </ul>
              )
            ) : null}
          </div>
        </section>

        <section className="af-panel min-w-0 p-4 xl:col-span-4">
          <div className="mb-2 flex items-center justify-between">
            <h2 className="af-h2">即時動態</h2>
            <span className="inline-flex items-center gap-1.5 text-[13px] text-[var(--muted)]">
              <span className="af-live-dot" /> 每 8 秒更新
            </span>
          </div>
          <EventFeed platformId={id} className="mb-4 max-h-[320px] overflow-y-auto pr-1" />
          <h2 className="af-h2 mb-2">趨勢與分布</h2>
          {overview ? (
            <>
              <TrendChart trend={overview.trend} height={120} />
              <div className="mt-3 grid grid-cols-2 gap-3">
                <div>
                  <div className="af-eyebrow mb-1">依鄉鎮</div>
                  <BreakdownBars items={overview.by_town} max={5} />
                </div>
                <div>
                  <div className="af-eyebrow mb-1">回報者身分</div>
                  <BreakdownBars items={overview.by_reporter_role} max={5} />
                </div>
              </div>
              <div className="mt-3 text-[14px] text-[var(--muted)]">
                結案中位時間 {fmtDuration(overview.median_close_minutes)} · 近 1 小時 {overview.reports_last_hour} 筆通報 · 訂閱進度 {overview.reports_subscribed} 人 · 已排除 {overview.reports_rejected}
              </div>
            </>
          ) : (
            <Skeleton className="h-40" />
          )}
        </section>
      </div>
      {!platform && !error ? <EmptyState title="載入中…" /> : null}
    </ConsoleShell>
  );
}
