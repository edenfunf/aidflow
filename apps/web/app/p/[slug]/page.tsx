"use client";

import dynamic from "next/dynamic";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import PortalShell from "@/components/PortalShell";
import { LayerChips, PORTAL_PHASES, SelectedCase, SheetHeader } from "@/components/portal/Hud";
import { Icon } from "@/components/portal/Civic";
import { CategoryBadge } from "@/lib/categoryIcons";
import { ErrorBox, Skeleton } from "@/components/ui";
import { api } from "@/lib/api";
import { fmtTime } from "@/lib/format";
import { PHASE_LABEL, SEVERITY_LABEL } from "@/lib/labels";
import type { MapFeature, Phase, PublicCaseDetail, Severity } from "@/lib/types";
import { incidentList, mapViews, portalFilters, townName, type MapView } from "@/lib/portalFilters";
import { countsByLayer, usePublicPlatform } from "@/lib/usePortal";
import { portalHref, routeId, routeSlug } from "@/lib/safeUrl";

const TerrainMap = dynamic(() => import("@/components/TerrainMap"), {
  ssr: false, loading: () => <Skeleton className="h-full w-full !rounded-none" />,
});

export default function PortalHome() {
  const slug = routeSlug(useParams<{ slug: string }>().slug);
  const { platform, map, statuses, error, reload, layers, visible, toggle, official } = usePublicPlatform(slug, 30000, true);
  const [view, setView] = useState<MapView>("incident_cases");
  const [phase, setPhase] = useState<Phase | "all">("all");
  const [hidden, setHidden] = useState<string[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [listCategory, setListCategory] = useState("");
  const [group, setGroup] = useState<string[]>([]);
  const [detail, setDetail] = useState<PublicCaseDetail | null>(null);
  const [detailError, setDetailError] = useState(false);
  const [threeD, setThreeD] = useState(false);
  const [panelOpen, setPanelOpen] = useState(false);
  const [sheetSize, setSheetSize] = useState<"normal" | "expanded" | "collapsed">("normal");
  const expandedSheet = sheetSize === "expanded";
  const collapsed = sheetSize === "collapsed";
  const listRef = useRef<HTMLUListElement | null>(null);
  const selectedRow = useRef<HTMLButtonElement | null>(null);
  const [tool, setTool] = useState<"legend" | "layers" | null>(null);
  const returnCase = routeId(useSearchParams().get("case"));
  const restoredCase = useRef("");

  const isCases = view === "incident_cases";
  const { unit, label } = mapViews[view];
  const base = useMemo(() => map?.features ?? [], [map]);
  const casesById = useMemo(() => new Map(base.filter(f => f.properties.layer === "incident_cases")
    .map(f => [f.properties.case_id, f.properties])), [base]);
  const filtered = useMemo(() => portalFilters(base, phase, visible, hidden), [base, phase, visible, hidden]);
  const counts = useMemo(() => countsByLayer(base), [base]);
  const rows = useMemo(() => isCases
    ? filtered.features.filter(f => f.properties.layer === view)
    : base.filter(f => f.properties.layer === view && !hidden.includes(f.properties.category)),
    [base, filtered.features, hidden, isCases, view]);
  const groupRows = useMemo(() => {
    const ids = new Set(group);
    return rows.filter(row => ids.has(row.id));
  }, [group, rows]);
  const focused = groupRows.length > 0;
  const features = focused ? groupRows : rows;
  const town = focused && features.every(row => townName(row) === townName(features[0])) ? townName(features[0]) : "";
  const oneLocation = focused && features.every(row => row.geometry.coordinates.join() === features[0].geometry.coordinates.join());
  const { listed, options, active } = useMemo(() => incidentList(features, focused ? listCategory : ""), [features, focused, listCategory]);
  const selected = features.find(f => f.id === selectedId);
  const categories = useMemo(() => {
    if (view === "incident_cases") return filtered.categories;
    const totals: Record<string, number> = {};
    for (const { properties: p } of map?.features ?? []) {
      if (p.layer === view) totals[p.category] = (totals[p.category] ?? 0) + 1;
    }
    return totals;
  }, [map, view, filtered.categories]);

  function clearSelection() {
    setSheetSize("normal");
    setGroup([]);
    setListCategory("");
    setSelectedId(null);
  }
  function overview(next: MapView) {
    setView(next);
    setTool(null);
    setPanelOpen(false);
    setPhase("all");
    setHidden([]);
    clearSelection();
  }
  function choose(row: MapFeature) {
    // A list is also a way to reach an exact location within a county cluster.
    if (!oneLocation) {
      const here = features.filter(f => f.geometry.coordinates.join() === row.geometry.coordinates.join());
      if (here.length > 1) {
        setGroup(here.map(f => f.id));
        setListCategory("");
      }
    }
    setSheetSize("normal");
    setSelectedId(row.id);
    setPanelOpen(true);
    setTool(null);
  }
  const onGroup = useCallback((members: MapFeature[]) => {
    if (members.length > 1) listRef.current?.scrollTo({ top: 0 });
    setSheetSize("normal");
    setListCategory("");
    setSelectedId(members.length === 1 ? members[0].id : null);
    if (members.length > 1) setGroup(members.map(row => row.id));
    setTool(null);
    setPanelOpen(true);
  }, []);

  useEffect(() => {
    if (!returnCase) { restoredCase.current = ""; return; }
    if (!map || restoredCase.current === returnCase) return;
    restoredCase.current = returnCase;
    const row = map.features.find(f => f.id === "case:" + returnCase);
    if (row) {
      overview("incident_cases");
      choose(row);
    }
  }, [map, returnCase]);

  useEffect(() => {
    setDetail(null);
    setDetailError(false);
    if (!selectedId?.startsWith("case:")) return;
    let live = true;
    api.publicCase(slug, selectedId.slice(5)).then(r => {
      if (live) setDetail(r);
    }).catch(() => { if (live) setDetailError(true); });
    return () => { live = false; };
  }, [selectedId, slug, map]);

  useEffect(() => {
    if (selectedId && !selected) setSelectedId(null);
  }, [selectedId, selected]);

  useEffect(() => {
    if (selectedId && panelOpen && !isCases) selectedRow.current?.scrollIntoView({ block: "nearest" });
  }, [selectedId, panelOpen, isCases]);

  if (error && !platform) return (
    <PortalShell platform={null} slug={slug}>
      <div className="mx-auto max-w-lg py-10">
        <ErrorBox message={error} onRetry={reload} />
        <Link href="/" className="c-action mt-3">查看開放中的事件</Link>
      </div>
    </PortalShell>
  );

  const groupLabel = isCases ? "件災情" : view === "report_clusters" ? "筆待確認" : "筆通報";
  const activeFilter = phase !== "all" || hidden.length > 0;
  const tabs: MapView[] = ["incident_cases", "report_clusters"];
  const urgentPending = base.some(f => f.properties.layer === "report_clusters" && f.properties.severity === "critical");
  const summary = selected
    ? (selected.properties.town || "") + selected.properties.category_label
    : (town || label + "清單") + " · " + features.length + unit;
  function dismissPanel() {
    setPanelOpen(false);
    clearSelection();
    setTool(null);
  }

  return <PortalShell platform={platform} slug={slug} fullBleed>
    <div className="citizen-atlas" data-map-container>
      <div className="atlas-toolbar">
        {focused || view === "citizen_reports" ? <>
          <button type="button" className="atlas-back" onClick={() => focused ? clearSelection() : overview("incident_cases")}>
            <Icon name="back" size={21}/>{focused ? "看全部" : "回案件"}
          </button>
          <strong className="atlas-title">{focused ? town || "附近災情" : label + " · " + features.length + unit}</strong>
        </> : <div className="atlas-tabs" role="group" aria-label="災情資料">
          {tabs.map(key => <button type="button" key={key} aria-pressed={view === key} onClick={() => overview(key)}>
            {key === "report_clusters" && urgentPending && <span className="urgent-dot" aria-label="含極高風險">!</span>}
            {mapViews[key].label} <b>{map ? (key === view ? rows.length : counts[key] ?? 0) : "…"}</b>{mapViews[key].unit}
          </button>)}
        </div>}
        <div className="atlas-tools">
          {panelOpen && focused && !collapsed && !selected && <button type="button" className="atlas-size" aria-pressed={expandedSheet}
            aria-label={expandedSheet ? "縮小清單" : "展開清單"} onClick={() => setSheetSize(expandedSheet ? "normal" : "expanded")}>
            <Icon name="down" size={20}/>{expandedSheet ? "縮小" : "展開"}
          </button>}
          <button type="button" className="atlas-list-toggle" aria-expanded={panelOpen}
            onClick={() => { setTool(null); setSheetSize("normal"); setPanelOpen(!panelOpen); }}>
            <Icon name={panelOpen ? "close" : "list"} size={21}/>{panelOpen ? "收起" : "清單"}
          </button>
          <LayerChips categories={categories} hidden={hidden}
          onCategory={key => { clearSelection(); setHidden(prev => prev.includes(key) ? prev.filter(k => k !== key) : [...prev, key]); }}
          enabledLayers={layers} visible={visible} onToggle={toggle} statuses={statuses} official={official}
          threeD={threeD} onToggle3D={() => { setThreeD(!threeD); setTool(null); }}
          tool={tool} onTool={setTool} counts={counts} onReports={() => overview("citizen_reports")} />
        </div>
      </div>
      {activeFilter && <button type="button" className="atlas-reset" onClick={() => { setPhase("all"); setHidden([]); clearSelection(); }}>
        已篩選 · 顯示全部 <Icon name="close" size={18}/>
      </button>}
      {error && <button className="atlas-reset" onClick={reload}>資料更新失敗，按此重試</button>}
      <div className="atlas-stage">
        <div className="atlas-map">
          {platform ? <TerrainMap publicOverview center={platform.map.center} zoom={platform.map.zoom}
            features={features} officialLayers={official} visible={visible} enabledLayers={layers}
            selectedId={selectedId} onGroup={onGroup} threeD={threeD}
            fitToData fitKey={JSON.stringify([view, group, hidden, phase])}
            onSelect={item => {
              setTool(null);
              if (!item) { setSelectedId(null); return; }
              const row = features.find(f => f.id === item.id);
              if (row) choose(row);
            }} /> : <Skeleton className="h-full w-full" />}
          {map && !features.length && <div role="status" className="atlas-empty">目前沒有符合條件的{label}</div>}
        </div>
        {panelOpen && <aside className="atlas-panel" data-expanded={expandedSheet} data-collapsed={collapsed}
          aria-label={selected && isCases ? "災情資訊" : "災情清單"}>
          <SheetHeader summary={summary} collapsed={collapsed}
            onCollapse={value => setSheetSize(value ? "collapsed" : "normal")}
            onBack={selected && isCases ? () => setSelectedId(null) : undefined}
            onDismiss={dismissPanel} />
          {selected && isCases ? detail && "case:" + detail.case.id === selectedId ?
            <SelectedCase key={selectedId} slug={slug} c={detail.case} detail={detail} onClose={() => setSelectedId(null)}
              onCollapse={() => setSheetSize("collapsed")} />
            : <div className="p-4" role="status">{detailError ? "目前無法載入案件。" : "正在載入案件…"}
              <button type="button" className="c-action" onClick={() => setSelectedId(null)}>回到清單</button>
            </div>
          : <>
            {focused ? <div className="atlas-group-heading">
              <h2><Icon name="pin" size={20}/>{oneLocation ? "同一位置" : "附近"} · {features.length} {groupLabel}</h2>
              {options.length > 0 && <select aria-label="依災情類別篩選清單" value={active} onChange={event => {
                setSelectedId(null);
                setListCategory(event.target.value);
              }}>
                <option value="">全部類別</option>
                {options.map(([key, item]) => <option key={key} value={key}>{item.label}（{item.count}）</option>)}
              </select>}
            </div>
              : isCases && <div className="atlas-phases">{PORTAL_PHASES.map(key =>
                <button type="button" key={key} aria-pressed={phase === key} onClick={() => { setPhase(key); clearSelection(); }}>
                  {key === "all" ? "全部" : key === "active" ? "處理中" : PHASE_LABEL[key]}
                </button>)}</div>}
            <ul ref={listRef} key={group.join() + active} className="atlas-rows">
              {listed.map((f, index) => {
                const p = f.properties;
                const linked = casesById.get(p.case_id);
                const expanded = !isCases && selectedId === f.id;
                const status = linked?.status_label || (p.status === "promoted" ? "已成案" : "待確認");
                const risk = SEVERITY_LABEL[p.severity as Severity];
                const reported = p.last_reported_at || p.created_at;
                return <li key={f.id}>
                  <button type="button" ref={selectedId === f.id ? selectedRow : null} aria-pressed={selectedId === f.id}
                    aria-expanded={isCases ? undefined : expanded} onClick={() => expanded ? setSelectedId(null) : choose(f)}>
                    <CategoryBadge category={p.category} size={34}/>
                    <span>
                      {oneLocation && <span className="atlas-sequence" aria-label={`第 ${index + 1} 筆`}>{String(index + 1).padStart(2, "0")}</span>}
                      <strong>{!town && townName(f) + " · "}{p.category_label}</strong>
                      <small className="row-meta">
                        <b>{status}</b>
                        {risk && <span className={p.severity === "critical" ? "atlas-critical" : ""}>{risk}風險</span>}
                      </small>
                      <small className="row-place">
                        {p.location_label && <span>{p.location_label.replace(/^南投縣/, "")}</span>}
                        <time dateTime={reported}>{fmtTime(reported)}</time>
                        {view === "report_clusters" && p.report_count > 0 && " · " + p.report_count + " 筆通報"}
                      </small>
                      {expanded && <small className="row-detail">
                        {p.description || (p.first_reported_at ? "首次通報 " + fmtTime(p.first_reported_at) : "未提供補充說明")}
                        {linked && <span className="block">案件編號 {linked.case_number}</span>}
                      </small>}
                    </span>
                    <Icon name={isCases ? "next" : expanded ? "check" : "down"} size={20}/>
                  </button>
                </li>;
              })}
              {!listed.length && <li className="p-4">目前沒有符合條件的災情。</li>}
            </ul>
            {!focused && <Link className="atlas-all" href={portalHref(slug, "cases")}>看全部災情與進度 <Icon name="right" size={20}/></Link>}
          </>}
        </aside>}
      </div>
    </div>
  </PortalShell>;
}
