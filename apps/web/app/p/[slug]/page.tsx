"use client";

// Map-first public portal: the situation map *is* the page; everything else
// is a thin overlay. The one action that always stays in reach is 「我要通報」.

import dynamic from "next/dynamic";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import PortalShell from "@/components/PortalShell";
import { CasePanel, LayerChips, StatusStrip } from "@/components/portal/Hud";
import { CategoryBadge } from "@/lib/categoryIcons";
import { ErrorBox, Skeleton, StatusPill } from "@/components/ui";
import { api } from "@/lib/api";
import type { GeoFeature, MapFeature, Phase, PublicCase, PublicCaseDetail } from "@/lib/types";
import { portalFilters } from "@/lib/portalFilters";
import { countsByLayer, usePublicPlatform } from "@/lib/usePortal";
import { Icon } from "@/components/portal/Civic";
import { routeId, routeSlug } from "@/lib/safeUrl";

const TerrainMap = dynamic(() => import("@/components/TerrainMap"), { ssr: false, loading: () => <Skeleton className="h-full w-full !rounded-none" /> });

export default function PortalHome() {
  const slug = routeSlug(useParams<{ slug: string }>().slug);
  const { platform, situation, map, statuses, error, reload, layers, visible, toggle, official } = usePublicPlatform(slug);
  const [cases, setCases] = useState<PublicCase[]>([]);
  const [phase, setPhase] = useState<Phase | "all">("all");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [group, setGroup] = useState<string[]>([]);
  const [detail, setDetail] = useState<PublicCaseDetail | null>(null);
  const [threeD, setThreeD] = useState(false);
  const [panelOpen, setPanelOpen] = useState(false);
  const [tool, setTool] = useState<"legend" | "layers" | null>(null);
  function openTool(next: typeof tool) {
    setTool(next);
    if (next) setPanelOpen(false);
  }

  const casesSeq = useRef(0);
  const loadCases = useCallback(() => {
    const seq = ++casesSeq.current;
    api
      .publicCases(slug, { phase: phase === "all" ? "open" : phase, sort: "updated_desc", limit: 60 })
      .then((r) => { if (seq === casesSeq.current) setCases(r.items); })
      .catch(() => undefined);
  }, [slug, phase]);
  useEffect(() => {
    loadCases();
    const id = window.setInterval(() => {
      if (!document.hidden) loadCases();
    }, 30000);
    return () => window.clearInterval(id);
  }, [loadCases]);

  useEffect(() => {
    if (!selectedId?.startsWith("case:")) {
      setDetail(null);
      return;
    }
    let live = true;
    setDetail(null);
    api.publicCase(slug, selectedId.slice(5)).then((r) => { if (live) setDetail(r); }).catch(() => undefined);
    return () => { live = false; };
  }, [selectedId, slug, map]);

  const returnCase = routeId(useSearchParams().get("case"));
  const restoredCase = useRef("");
  const [hidden, setHidden] = useState<string[]>([]);
  const { categories, features, included } = useMemo(
    () => portalFilters(map?.features ?? [], phase, visible, hidden),
    [map, phase, visible, hidden]
  );
  // Only restore an open case that is visible on this public map.
  useEffect(() => {
    if (!returnCase) { restoredCase.current = ""; return; }
    if (!map || restoredCase.current === returnCase) return;
    restoredCase.current = returnCase;
    if (included.has(returnCase)) {
      setSelectedId("case:" + returnCase);
      setPanelOpen(true);
    }
  }, [map, included, returnCase]);
  const shownCases = map ? cases.filter((c) => included.has(c.id)) : cases;
  const toggleCategory = (key: string) => {
    setHidden((v) => v.includes(key) ? v.filter((k) => k !== key) : [...v, key]);
  };
  useEffect(() => {
    if (map && selectedId?.startsWith("case:") && !included.has(selectedId.slice(5))) setSelectedId(null);
  }, [map, included, selectedId]);
  const layerCounts = useMemo(() => countsByLayer(features), [features]);
  const groupRows = useMemo(() => {
    const ids = new Set(group);
    return features.filter((f) => ids.has(f.id));
  }, [group, features]);
  const onGroup = useCallback((rows: MapFeature[]) => {
    setSelectedId(rows.length === 1 ? rows[0].id : null);
    setGroup(rows.length > 1 ? rows.map((row) => row.id) : []);
    setTool(null);
    setPanelOpen(true);
  }, []);
  const onSelect = useCallback((f: MapFeature | GeoFeature | null) => {
    const id = f && "geometry" in f ? (f as MapFeature).id : null;
    setGroup([]);
    setSelectedId(id);
    if (id) { setTool(null); setPanelOpen(true); }
  }, []);

  if (error && !platform) {
    return (
      <PortalShell platform={null} slug={slug}>
        <div className="mx-auto max-w-lg py-10">
          <ErrorBox message={/^找不到/.test(error) ? "找不到這個災情平台：網址可能已變更或平台已下架。" : error} onRetry={reload} />
          <div className="mt-3 text-center">
            <Link href="/" className="af-btn af-btn-primary">
              查看目前開放中的平台
            </Link>
          </div>
        </div>
      </PortalShell>
    );
  }
  const panel = !selectedId && groupRows.length > 1 ? (
    <section className="af-hud h-full overflow-y-auto p-3" aria-label="地圖選取案件">
      <div className="mb-2 flex items-center justify-between">
        <strong>此處有 {groupRows.length} 件災情</strong>
        <button type="button" className="af-hud-chip" onClick={() => setGroup([])}><Icon name="back" size={20}/>回到清單</button>
      </div>
      {groupRows.map((row) => (
        <button key={row.id} type="button" onClick={() => setSelectedId(row.id)}
          className="c-group-case">
          <span className="c-case-title"><CategoryBadge category={row.properties.category} size={34}/>{row.properties.category_label}<StatusPill status={row.properties.status} phase={row.properties.phase}/></span>
          <span>{row.properties.location_label || row.properties.town}</span>
          <span className="c-group-number">{row.properties.case_number}<Icon name="next" size={22}/></span>
        </button>
      ))}
    </section>
  ) : (
    <CasePanel slug={slug} cases={shownCases} phase={phase} onPhase={setPhase} selectedId={selectedId} onSelect={setSelectedId} detail={detail} onClose={() => setSelectedId(null)} />
  );
  const center = platform?.map.center ?? [23.91, 120.69];

  return (
    <PortalShell platform={platform} slug={slug} fullBleed>
      <div className="relative h-full w-full overflow-hidden bg-[#e9edf1]">
        {platform ? (
          <TerrainMap publicOverview center={center} zoom={platform.map.zoom} features={features} officialLayers={official} visible={visible} enabledLayers={layers} selectedId={selectedId} onSelect={onSelect} onGroup={onGroup} threeD={threeD} fitToData
            fitPadding={{ top: 204, bottom: 72, left: 92, right: 490 }}
            fitPaddingNarrow={{ top: 175, bottom: 88, left: 84, right: 84 }} />
        ) : (
          <Skeleton className="h-full w-full !rounded-none" />
        )}

        <div className="pointer-events-none absolute left-3 right-3 top-3 z-10 flex flex-col gap-2 has-[[data-layer-panel]]:z-[15] lg:right-[392px] [@media(max-height:480px)]:has-[[data-layer-panel]]:z-30">
          <div className="pointer-events-auto">
            <StatusStrip situation={situation} county={platform?.county ?? null} />
          </div>
          <div className="max-w-full">
            <LayerChips categories={categories} hidden={hidden} onCategory={toggleCategory} enabledLayers={layers} visible={visible} onToggle={toggle} statuses={statuses} official={official} threeD={threeD} onToggle3D={() => setThreeD((v) => !v)} tool={tool} onTool={openTool} counts={layerCounts} />
          </div>
        </div>

        {/* right: case panel (desktop) */}
        <div className="absolute bottom-3 right-3 top-3 z-10 hidden w-[372px] lg:block">
          {panel}
        </div>

        {/* mobile: bottom sheet */}
        <div className={`absolute inset-x-0 bottom-0 z-20 transition-[height] lg:hidden ${panelOpen ? "h-[75%]" : "h-16"}`}>
          <button type="button" className="af-hud c-map-list flex h-16 w-full items-center justify-between rounded-b-none px-4 text-[16px] font-medium" onClick={() => { setTool(null); setPanelOpen((v) => !v); }} aria-expanded={panelOpen}>
            <span><Icon name="list" size={22}/>災情清單 · {shownCases.length} 件</span>
            <span>{panelOpen ? "收起清單" : "打開清單"}<Icon name="down" size={20}/></span>
          </button>
          {panelOpen ? (
            <div className="h-[calc(100%-4rem)]">
              {panel}
            </div>
          ) : null}
        </div>
      </div>
    </PortalShell>
  );
}
