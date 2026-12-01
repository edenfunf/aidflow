"use client";

// One road-CCTV tile (still image + caption, linking to the live stream).
// The addresses come from third-party open data (TDX), so they are only used
// after the shared checks in lib/safeUrl: https for the image, http(s) for
// the link. Anything else shows "無靜態影像" and no link.

import { safeHttpUrl, safeImageUrl } from "@/lib/safeUrl";

export default function CamTile({ imageUrl, streamUrl, name, caption, compact = false, refreshEveryMinute = false }: { imageUrl?: unknown; streamUrl?: unknown; name?: string; caption: React.ReactNode; compact?: boolean; refreshEveryMinute?: boolean }) {
  const image = safeImageUrl(imageUrl);
  const link = safeHttpUrl(streamUrl) || image;
  // the still changes about once a minute: a changing query value gets past the browser cache
  const src = image && refreshEveryMinute ? `${image}${image.includes("?") ? "&" : "?"}t=${Math.floor(Date.now() / 60000)}` : image;
  const body = (
    <>
      {src ? (
        // eslint-disable-next-line @next/next/no-img-element
        <img src={src} alt={name || ""} className={`${compact ? "h-20" : "h-28"} w-full object-cover`} loading="lazy" />
      ) : (
        <div className={`grid place-items-center text-[var(--muted)] ${compact ? "h-20 text-[12px]" : "h-28 text-[13px]"}`}>無靜態影像</div>
      )}
      <div className={`truncate text-[var(--ink-2)] ${compact ? "px-1 py-0.5 text-[12px]" : "px-1.5 py-1 text-[13px]"}`}>{caption}</div>
    </>
  );
  const frame = "block overflow-hidden rounded border";
  return link ? (
    <a href={link} target="_blank" rel="noopener noreferrer" className={frame} style={{ borderColor: "var(--line)" }}>
      {body}
    </a>
  ) : (
    <div className={frame} style={{ borderColor: "var(--line)" }}>
      {body}
    </div>
  );
}
