"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Emergency, Icon, ServiceHeader } from "@/components/portal/Civic";
import Lakeside from "@/components/portal/Lakeside";
import { api, getToken } from "@/lib/api";
import { portalHref } from "@/lib/safeUrl";
import { StatusPill, Skeleton } from "@/components/ui";
import { CategoryBadge } from "@/lib/categoryIcons";
import { fmtAgo } from "@/lib/format";
import type { PublicCase, PublicPlatform, Situation } from "@/lib/types";

const actions = {
  report: { title: "我要通報災情", icon: "report" },
  cases: { title: "看全部災情", icon: "list" },
  map: { title: "看災情地圖", icon: "map" },
} as const;
type Action = keyof typeof actions;

function destination(p: PublicPlatform, action: Action) {
  return action === "map" ? portalHref(p.slug) : portalHref(p.slug, action);
}

/** What is happening now: the counts and the latest cases of the one open event. */
function CurrentCases({ platform }: { platform: PublicPlatform }) {
  const slug = platform.slug;
  const [data, setData] = useState<{ situation: Situation; cases: PublicCase[] } | null>(null);
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let live = true;
    setFailed(false);
    Promise.all([api.situation(slug), api.publicCases(slug, { phase: "open", sort: "updated_desc", limit: 6 })])
      .then(([situation, r]) => { if (live) setData({ situation, cases: r.items }); })
      .catch(() => { if (live) setFailed(true); });
    return () => { live = false; };
  }, [slug, retry]);
  if (failed) return <div role="alert" className="c-now-note">暫時無法載入目前災情。<button type="button" className="c-link" onClick={() => setRetry((n) => n + 1)}>再試一次</button></div>;
  if (!data) return <div role="status" aria-label="正在載入目前災情"><Skeleton className="h-64" /></div>;
  const s = data.situation;
  return <>
    <p className="c-now-counts"><span>未結案 <b>{s.cases_open}</b> 件</span><span>審核中 <b>{s.cases_pending}</b></span><span>處理中 <b>{s.cases_active}</b></span><span>民眾協助 <b>{s.cases_community}</b></span></p>
    {data.cases.length === 0 ? <p className="c-now-note">目前沒有未結案的災情。</p>
      : <ul className="c-now-list">{data.cases.map((c) => <li key={c.id}>
        <Link href={portalHref(slug, "cases", c.id)} className="c-now-case">
          <CategoryBadge category={c.category} size={42} />
          <span><strong>{c.title}</strong><small>{c.location_label || c.town}</small>
            <span className="c-now-meta"><StatusPill status={c.status} phase={c.phase} />{fmtAgo(c.updated_at)}更新</span></span>
        </Link>
      </li>)}</ul>}
  </>;
}

export default function HomePage() {
  const [items, setItems] = useState<PublicPlatform[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [reload, setReload] = useState(0);
  const [signedIn, setSignedIn] = useState(false);
  const [action, setAction] = useState<Action>("report");
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    let live = true;
    setSignedIn(Boolean(getToken()));
    api.publicPlatforms().then((r) => { if (live) setItems(r.items); })
      .catch(() => { if (live) setFailed(true); });
    return () => { live = false; };
  }, [reload]);

  const isExample = (p: PublicPlatform) => /示範|演練/.test(p.name) || p.slug.endsWith("-demo");
  const byRealFirst = items ? [...items].sort((a, b) => Number(isExample(a)) - Number(isExample(b))) : [];
  const county = items?.[0]?.county;
  const countyName = county && items?.every((p) => p.county === county) ? county : "";
  const single = items?.length === 1 ? items[0] : null;
  function entry(key: Action) {
    const a = actions[key];
    const primary = key === "report";
    const style = primary ? "c-action c-primary c-start" : "c-action";
    const label = <>
      <span className="c-start-icon"><Icon name={a.icon} size={primary ? 38 : 24} /></span>
      <strong>{a.title}</strong>
      {primary && <Icon name="right" size={34}/>}
    </>;
    return single ? <Link href={destination(single, key)} className={style}>{label}</Link>
      : <button type="button" className={style} aria-haspopup="dialog" onClick={() => {
          setAction(key);
          dialog.current?.showModal();
        }}>{label}</button>;
  }

  return <div className="citizen c-home">
    <ServiceHeader title={countyName + "災情通報服務"}><Emergency /></ServiceHeader>
    <main className="c-wrap">
      <section className="c-hero">
        <Lakeside />
        <div className="c-intro">
          <h1>發現災情了嗎？</h1>
          <p>不用登入，跟著畫面一步步通報。</p>
          {failed ? <div role="alert">暫時連不上通報服務。<button type="button" className="c-action" onClick={() => { setFailed(false); setReload((v) => v + 1); }}>再試一次</button></div>
            : !items ? <p role="status">正在查詢開放通報的事件…</p>
            : items.length === 0 ? <p role="status">目前沒有開放通報的事件。</p>
            : entry("report")}
          {single && <p className="c-event-name">{single.name}</p>}
        </div>
      </section>
      {!!items?.length && <section className="c-now" aria-labelledby="now-title">
        <div className="c-now-head">
          <h2 id="now-title">{single ? "目前災情" : "目前的災害事件"}</h2>
          <nav aria-label="查詢災情">{entry("cases")}{entry("map")}</nav>
        </div>
        {single ? <CurrentCases platform={single} />
          : <ul className="c-now-list">{byRealFirst.map((p) => <li key={p.id}>
            <Link href={destination(p, "cases")} className="c-now-case">
              <span>{isExample(p) && <small className="c-example">示範或演練用</small>}<strong>{p.name}</strong><small>{[p.county, p.hazard_labels.join("、")].filter(Boolean).join(" · ")}</small></span>
            </Link>
          </li>)}</ul>}
      </section>}
      <details className="c-guide">
        <summary><Icon name="help" />第一次使用，怎麼通報？<Icon name="down" /></summary>
        <ol>
          <li>按「我要通報災情」。如果有多個事件，先選符合的地區與事件。</li>
          <li>選發生的事，再填附近地標，或用手機定位。</li>
          <li>有照片可以加上，沒有就直接到下一步。</li>
          <li>看過內容後按「確認送出」。看到「通報已送出」就完成了。</li>
        </ol>
      </details>
    </main>
    <footer className="c-wrap c-bottom"><span>AidFlow 災情通報服務</span>
      <Link href={signedIn ? "/console" : "/login"}>{signedIn ? "進入政府管理後台" : "政府人員登入"}</Link>
    </footer>
    <dialog className="c-dialog" ref={dialog} aria-labelledby="pick-event">
      <h2 id="pick-event">{action === "report" ? "要通報哪個事件？" : "要查看哪個事件？"}</h2>
      <p>請選擇符合災情地點的事件。</p>
      <ul>{byRealFirst.map(p => <li key={p.id}>
        <Link href={destination(p, action)} className="c-event">
          <span>{isExample(p) && <small className="c-example">示範或演練用</small>}<strong>{p.name}</strong><small>{[p.county, p.towns.join("、")].filter(Boolean).join(" · ") || p.hazard_labels.join("、")}</small></span>
          <Icon name="next"/>
        </Link>
      </li>)}</ul>
      <button type="button" className="c-action c-wide" onClick={() => dialog.current?.close()}>取消</button>
    </dialog>
  </div>;
}
