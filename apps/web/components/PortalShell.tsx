"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { api, getToken } from "@/lib/api";
import { usePathname } from "next/navigation";
import type { PublicPlatform } from "@/lib/types";
import { portalHref, telHref } from "@/lib/safeUrl";
import { Emergency, Icon, Seal } from "@/components/portal/Civic";

export default function PortalShell({ platform, slug, children, fullBleed = false, onExit }: {
  platform: PublicPlatform | null; slug: string; children: React.ReactNode; fullBleed?: boolean;
  onExit?: () => void;
}) {
  const pathname = usePathname();
  const base = portalHref(slug);
  const report = pathname === base + "/report";
  const cases = pathname.startsWith(base + "/cases");
  const title = platform?.name || "災情通報服務";
  const badge = title.match(/（(?:示範|演練)）$/)?.[0];

  const menu = useRef<HTMLDetailsElement>(null);
  const [signedIn, setSignedIn] = useState(false);
  const [multipleEvents, setMultipleEvents] = useState(false);
  useEffect(() => {
    if (!fullBleed) return;
    setSignedIn(Boolean(getToken()));
    function close(event: Event) {
      if (menu.current && !menu.current.contains(event.target as Node)) menu.current.open = false;
    }
    document.addEventListener("pointerdown", close);
    return () => document.removeEventListener("pointerdown", close);
  }, [fullBleed]);

  if (fullBleed) return <div className="citizen c-map">
    <header className="atlas-header">
      <Seal/>
      <h1>{badge ? <>{title.slice(0, -badge.length)} <span className="c-mode">{badge.slice(1, -1)}</span></> : title}</h1>
      <details ref={menu} onToggle={event => {
        if (event.currentTarget.open) {
          api.publicPlatforms().then(result => setMultipleEvents(result.total > 1)).catch(() => {});
        }
      }} onKeyDown={event => {
        if (event.key === "Escape") event.currentTarget.open = false;
      }}>
        <summary aria-label="更多服務"><Icon name="list" size={22}/><span>更多</span></summary>
        <nav aria-label="其他服務">
          <Link href={portalHref(slug, "cases")}>災情總覽與進度</Link>
          {multipleEvents && <Link href="/">切換災害事件</Link>}
          <Link href={signedIn ? "/console" : "/login"}>{signedIn ? "政府管理後台" : "政府人員登入"}</Link>
        </nav>
      </details>
    </header>
    <main className="c-canvas">{children}</main>
    <footer className="atlas-actions">
      <Emergency/>
      <Link href={portalHref(slug, "report")} className="c-action c-primary"><Icon name="report" size={25}/>我要通報</Link>
    </footer>
  </div>;

  return <div className={`citizen ${report ? "c-report" : "c-follow"}`}>
    <header className="c-header">
      <div className="c-wrap">
        {report ? <>
          {onExit ? <button type="button" className="c-exit" onClick={onExit}><Icon name="back" size={21}/>回地圖</button>
            : <Link href={base} className="c-exit"><Icon name="back" size={21}/>回地圖</Link>}
          <Emergency/>
        </> : <>
          <Link href="/" className="c-name" aria-label={title + "，回首頁"}><Seal/><span>{badge ? <>{title.slice(0, -badge.length)}<span className="c-mode">{badge.slice(1, -1)}</span></> : title}</span></Link>
          <Link href={portalHref(slug,"report")} className="c-action c-primary"><Icon name="report" size={22}/>我要通報</Link>
          <nav aria-label="災情服務">
            <Link href={portalHref(slug,"cases")} aria-current={cases ? "page" : undefined}><Icon name="list" size={20}/>災情總覽</Link>
            <Link href={base} aria-current={!cases ? "page" : undefined}><Icon name="map" size={20}/>看災情地圖</Link>
          </nav>
        </>}
      </div>
    </header>
    <main className={report ? "c-report-main" : "c-wrap c-list-main"}>{children}</main>
    {!report && <footer className="c-wrap c-bottom">
      {platform?.contacts.map((c) => <a key={c.name} href={telHref(c.phone)}>{c.name} {c.phone}</a>)}
      <span>地圖顯示大致位置，請以主管機關公告為準。</span>
    </footer>}
  </div>;
}
