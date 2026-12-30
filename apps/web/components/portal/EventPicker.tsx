"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { api, getToken } from "@/lib/api";
import { portalHref, routeSlug } from "@/lib/safeUrl";
import type { PublicPlatform } from "@/lib/types";
import { Emergency, Icon, ServiceHeader } from "./Civic";

function isExample(p: PublicPlatform) {
  return /示範|演練/.test(p.name) || p.slug.endsWith("-demo");
}

export default function EventPicker({ initial }: { initial?: PublicPlatform[] }) {
  const router = useRouter();
  const [items, setItems] = useState(initial);
  const [failed, setFailed] = useState(false);
  const [reload, setReload] = useState(0);
  const [signedIn, setSignedIn] = useState(false);

  useEffect(() => {
    setSignedIn(Boolean(getToken()));
    if (initial) return;
    let live = true;
    api.publicPlatforms().then(result => {
      if (!live) return;
      const slug = result.total === 1 && routeSlug(result.items[0]?.slug);
      if (slug) router.replace(portalHref(slug));
      else setItems(result.items);
    }).catch(() => { if (live) setFailed(true); });
    return () => { live = false; };
  }, [initial, reload, router]);

  return <div className="citizen c-home">
    <ServiceHeader title="災情通報服務"><Emergency /></ServiceHeader>
    <main className="c-wrap">
      {failed ? <div role="alert">暫時連不上通報服務。
        <button type="button" className="c-action" onClick={() => { setFailed(false); setReload(v => v + 1); }}>再試一次</button>
      </div> : !items ? <p role="status">正在開啟災情地圖…</p>
        : !items.length ? <p role="status">目前沒有開放通報的事件。</p>
        : <>
          <h1 className="mb-5 text-2xl">選擇災害事件</h1>
          <ul className="space-y-4">
            {[...items].sort((a,b) => Number(isExample(a)) - Number(isExample(b))).map(p =>
              <li key={p.id} className="c-event flex-wrap">
                <Link className="flex min-h-12 flex-1 items-center gap-2" href={portalHref(p.slug)}>
                  <Icon name="map" /><span>{p.name}<small>{p.county} · 查看災情地圖</small></span>
                </Link>
                <Link className="c-action c-primary" href={portalHref(p.slug,"report")}>我要通報</Link>
              </li>
            )}
          </ul>
        </>}
    </main>
    <footer className="c-wrap c-bottom">
      <Link href={signedIn ? "/console" : "/login"}>{signedIn ? "進入政府管理後台" : "政府人員登入"}</Link>
    </footer>
  </div>;
}
