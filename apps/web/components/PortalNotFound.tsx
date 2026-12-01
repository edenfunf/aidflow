"use client";

// 404 inside a platform (a case that does not exist or is no longer public):
// offers the way back to that platform's map and case list.

import Link from "next/link";
import { useParams } from "next/navigation";
import { portalHref, routeSlug } from "@/lib/safeUrl";

export default function PortalNotFound() {
  const slug = routeSlug(useParams<{ slug?: string }>()?.slug);
  return (
    <main className="mx-auto flex min-h-screen max-w-[620px] flex-col justify-center px-5 py-10">
      <p className="text-[15px] font-semibold tracking-[0.12em] text-[var(--muted)]">404</p>
      <h1 className="mt-2 text-[28px] font-bold text-[var(--ink)]">找不到這個案件</h1>
      <p className="mt-2 text-[17px] leading-relaxed text-[var(--ink-2)]">連結可能已經失效，或這筆通報經審核後未公開。您可以回到災情地圖查看目前公開的案件與處理進度。</p>
      <div className="mt-5 flex flex-wrap gap-2">
        {slug ? (
          <>
            <Link href={portalHref(slug)} className="af-btn af-btn-primary af-btn-lg">
              回災情地圖
            </Link>
            <Link href={portalHref(slug, "cases")} className="af-btn af-btn-secondary af-btn-lg">
              全部處理進度
            </Link>
          </>
        ) : null}
        <Link href="/" className={`af-btn af-btn-lg ${slug ? "af-btn-ghost" : "af-btn-primary"}`}>
          回首頁
        </Link>
      </div>
      <p className="mt-6 text-[15px] text-[var(--muted)]">
        災情危及生命請撥打 <a href="tel:119" className="-my-2.5 inline-block px-1 py-2.5 font-semibold underline">119</a>。
      </p>
    </main>
  );
}
