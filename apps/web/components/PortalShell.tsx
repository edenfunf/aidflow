"use client";

import Link from "next/link";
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

  return <div className={`citizen ${report ? "c-report" : fullBleed ? "c-map" : "c-follow"}`}>
    <header className="c-header">
      <div className="c-wrap">
        {report ? <>
          {onExit ? <button type="button" className="c-exit" onClick={onExit}><Icon name="home" size={21}/>回首頁</button>
            : <Link href="/" className="c-exit"><Icon name="home" size={21}/>回首頁</Link>}
          <Emergency/>
        </> : <>
          <Link href="/" className="c-name" aria-label={title + "，回首頁"}><Seal/><span>{badge ? <>{title.slice(0, -badge.length)}<span className="c-mode">{badge.slice(1, -1)}</span></> : title}</span></Link>
          <Link href={portalHref(slug,"report")} className="c-action c-primary"><Icon name="report" size={22}/>我要通報</Link>
          <nav aria-label="災情服務">
            <Link href="/"><Icon name="home" size={20}/>回首頁</Link>
            <Link href={portalHref(slug,"cases")} aria-current={cases ? "page" : undefined}><Icon name="list" size={20}/>災情總覽</Link>
            <Link href={base} aria-current={!cases ? "page" : undefined}><Icon name="map" size={20}/>看災情地圖</Link>
          </nav>
        </>}
      </div>
    </header>
    <main className={fullBleed ? "c-canvas" : report ? "c-report-main" : "c-wrap c-list-main"}>{children}</main>
    {!fullBleed && !report && <footer className="c-wrap c-bottom">
      {platform?.contacts.map((c) => <a key={c.name} href={telHref(c.phone)}>{c.name} {c.phone}</a>)}
      <span>地圖顯示大致位置，請以主管機關公告為準。</span>
    </footer>}
  </div>;
}
