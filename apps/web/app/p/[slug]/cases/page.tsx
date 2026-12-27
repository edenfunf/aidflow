"use client";

// Case list with the map beside it: the table is the index, the map is the
// context — selecting a row flies the map to that case.

import dynamic from "next/dynamic";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { useEffect, useMemo, useState } from "react";
import { Icon } from "@/components/portal/Civic";
import PortalShell from "@/components/PortalShell";
import { SeverityTag, Skeleton, StatusPill } from "@/components/ui";
import { api } from "@/lib/api";
import { CategoryBadge } from "@/lib/categoryIcons";
import { fmtAgo } from "@/lib/format";
import { CASE_TABS, caseFilters, caseStage, filterSuffix, stageCounts } from "@/lib/citizenCases";
import { SEVERITY_LABEL, SEVERITY_ORDER } from "@/lib/labels";
import type { MapFeature, PublicCase, PublicPlatform, Situation } from "@/lib/types";
import { portalHref, routeSlug } from "@/lib/safeUrl";

const TerrainMap = dynamic(() => import("@/components/TerrainMap"), { ssr: false, loading: () => <Skeleton className="h-full w-full" /> });

export default function PortalCasesPage() {
  const slug = routeSlug(useParams<{ slug: string }>().slug);
  const [platform, setPlatform] = useState<PublicPlatform | null>(null);
  const [items, setItems] = useState<PublicCase[] | null>(null);
  const [total, setTotal] = useState(0);
  const [situation, setSituation] = useState<Situation | null>(null);
  const params = useSearchParams();
  const filters = caseFilters(params, platform);
  const { phase, category, town, severity, sort } = filters;
  const suffix = filterSuffix(filters);
  const offset = Math.min(1000000, Math.max(0, Math.floor(Number(params.get("page")) || 0) * 30));
  const pageSuffix = (n: number) => n > 0 ? suffix + (suffix ? "&" : "?") + "page=" + n : suffix;
  const page = offset / 30;
  const backQuery = pageSuffix(page);
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  function changeFilter(key?: keyof typeof filters, value = "") {
    const next = new URLSearchParams(suffix);
    if (key) next.set(key, value);
    const query = key ? filterSuffix(caseFilters(next, platform)) : "";
    setSelectedId(null);
    window.history.replaceState(null, "", portalHref(slug, "cases") + query);
  }
  const [showMap, setShowMap] = useState(false);
  const [mapFeatures, setMapFeatures] = useState<MapFeature[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);

  useEffect(() => {
    api.publicPlatform(slug).then(setPlatform).catch(() => undefined);
    api.situation(slug).then(setSituation).catch(() => undefined);
    const wide = window.matchMedia("(min-width: 1280px)");
    const update = () => setShowMap(wide.matches);
    update();
    wide.addEventListener("change", update);
    return () => wide.removeEventListener("change", update);
  }, [slug]);
  useEffect(() => {
    if (!showMap) return;
    let active = true;
    api.publicMap(slug).then((m) => {
      if (active) setMapFeatures(m.features.filter((f) => f.properties.layer === "incident_cases"));
    }).catch(() => undefined);
    return () => { active = false; };
  }, [showMap, slug]);
  useEffect(() => {
    let ignore = false;
    setFailed(false);
    setItems(null);
    api
      .publicCases(slug, { ...caseStage(phase), category: category || undefined, town: town || undefined, severity: severity || undefined, sort, offset, limit: 30 })
      .then((r) => {
        if (ignore) return;
        setItems(r.items);
        setTotal(r.total);
      })
      .catch(() => { if (!ignore) setFailed(true); });
    return () => { ignore = true; };
  }, [slug, phase, category, town, severity, sort, offset, retry]);

  // only the listed cases appear on the side map
  const features = useMemo(() => {
    const ids = new Set((items || []).map((c) => c.id));
    return mapFeatures.filter((f) => ids.has(String(f.properties.case_id ?? f.properties.id)));
  }, [items, mapFeatures]);
  const mapVisible = useMemo(() => ({ incident_cases: true }), []);

  // the counts cover the whole event, so they are left out once the list is narrowed
  const counts = situation && !category && !town && !severity ? stageCounts(situation) : null;

  return (
    <PortalShell platform={platform} slug={slug}>
      <div className="c-list-title">
        <h1>災情總覽</h1>
        {(suffix || page > 0) && <button type="button" onClick={() => changeFilter()} className="c-link">清除篩選</button>}
      </div>
      <div className="c-stages" role="group" aria-label="依處理進度查看">
        {CASE_TABS.map(([value, label]) => (
          <button key={value} type="button" aria-pressed={phase === value} onClick={() => changeFilter("phase", value)}>
            {counts && <b>{counts[value]}</b>}<span>{label}</span>
          </button>
        ))}
      </div>
      <section className="c-filters" aria-label="篩選案件">
        <div className="c-two">
          <label>在哪裡？
            <select aria-label="鄉鎮" className="af-input" value={town} onChange={e => changeFilter("town", e.target.value)}>
              <option value="">所有鄉鎮</option>
              {platform?.towns.map(t => <option key={t}>{t}</option>)}
            </select>
          </label>
          <label>發生什麼事？
            <select aria-label="災情類別" className="af-input" value={category} onChange={e => changeFilter("category", e.target.value)}>
              <option value="">所有類別</option>
              {platform?.report_categories.map(c => <option key={c.key} value={c.key}>{c.label}</option>)}
            </select>
          </label>
        </div>
        <details open={Boolean(severity) || sort !== "updated_desc" || undefined} className="c-extra">
          <summary><span>按嚴重度篩選或改變排序</span><Icon name="down"/></summary>
        <div className="c-two mt-3"><label>嚴重度
        <select aria-label="嚴重度" className="af-input min-h-11 min-w-0 !py-2 text-[16px]" value={severity} onChange={(e) => changeFilter("severity", e.target.value)}>
          <option value="">所有嚴重度</option>
          {SEVERITY_ORDER.map((s) => (
            <option key={s} value={s}>
              {SEVERITY_LABEL[s]}
            </option>
          ))}
        </select>
        </label><label>排序方式
        <select aria-label="排序" className="af-input min-h-11 min-w-0 !py-2 text-[16px]" value={sort} onChange={(e) => changeFilter("sort", e.target.value)}>
          <option value="updated_desc">最近更新</option>
          <option value="created_desc">最新成案</option>
          <option value="severity_desc">嚴重度</option>
          <option value="reports_desc">回報人數</option>
        </select>
        </label></div>
        </details>
      </section>
      <p role="status" className="c-results">{items ? `共 ${total} 件${total > 30 ? "，第 " + (page+1) + " 頁" : ""}` : failed ? "" : "正在查詢…"}</p>
      <div className="grid gap-4 xl:grid-cols-12">
        <div className="min-w-0 xl:col-span-7">
          {failed ? (
            <div role="alert" className="c-sheet">
              暫時無法載入案件。<button type="button" className="c-action" onClick={() => setRetry((n) => n + 1)}>重新載入</button>
            </div>
          ) : items === null ? <Skeleton className="h-64"/> : items.length === 0 ? (
            <section className="c-sheet">
              <h2>{backQuery ? "找不到符合的案件" : "目前還沒有公開案件"}</h2>
              <p className="c-hint">剛送出的通報可能還沒成案，請稍後再看。</p>
              {backQuery && <button type="button" className="c-action mt-4" onClick={() => changeFilter()}>查看全部案件</button>}
            </section>
          ) : <ul className="c-stack !mt-0">
            {items.map(c => {
              const href = portalHref(slug, "cases", c.id) + backQuery;
              return <li key={c.id} id={"public-" + c.id} className="c-case" data-selected={selectedId === "case:" + c.id}>
                <Link href={href} className="c-case-open">
                  <span className="c-case-title"><CategoryBadge category={c.category} size={38} /><strong>{c.title}</strong></span>
                  <StatusPill status={c.status} phase={c.phase}/>
                  <span className="c-place">{c.location_label || c.town}</span>
                  <small>{c.case_number} · {fmtAgo(c.updated_at)}更新</small>
                  <span className="c-byline"><SeverityTag severity={c.severity}/><span>{c.unique_reporter_count} 人回報</span>
                    {c.track === "emic" && <span>{c.assigned_unit || "政府單位處理"}</span>}
                  </span>
                  <span className="c-case-go">查看進度 <Icon name="next" size={20}/></span>
                </Link>
                {(showMap || c.status === "community_open") && <div className="c-case-actions">
                  {showMap && <button type="button" className="c-link" aria-pressed={selectedId === "case:" + c.id} onClick={() => setSelectedId("case:" + c.id)}><Icon name="pin" size={22}/>在地圖上看</button>}
                  {c.status === "community_open" && <Link href={href + "#assist"} className="c-action">我來協助處理</Link>}
                </div>}
              </li>;
            })}
          </ul>}
          {items && <nav className="c-paging" aria-label="案件分頁">
            {page > 0 && <Link href={portalHref(slug, "cases") + pageSuffix(page-1)} className="c-action">上一頁</Link>}
            {offset + items.length < total && <Link href={portalHref(slug, "cases") + pageSuffix(page+1)} className="c-action">下一頁</Link>}
          </nav>}
        </div>
        {showMap && <aside className="xl:col-span-5">
          <div className="af-panel sticky top-4 overflow-hidden">
            <div className="h-[min(68vh,640px)] min-h-[420px]">
              {platform && <TerrainMap center={platform.map.center} zoom={platform.map.zoom} features={features} visible={mapVisible} enabledLayers={["incident_cases"]} selectedId={selectedId}
                onSelect={f => {
                  setSelectedId(f ? String(f.id) : null);
                  if (f?.properties.case_id) document.getElementById("public-" + f.properties.case_id)?.scrollIntoView({ block: "center" });
                }} threeD={false} fitToData />}
            </div>
            <p className="p-3">本頁案件的大致位置。點選圖釘可找到對應案件。</p>
          </div>
        </aside>}
      </div>
    </PortalShell>
  );
}
