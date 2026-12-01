"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { fmtTime } from "@/lib/format";
import type { PhotoItem } from "@/lib/types";

const KIND_LABEL: Record<PhotoItem["kind"], string> = { before: "處理前", scene: "現場", after: "處理後" };
const SOURCE_LABEL: Record<PhotoItem["source"], string> = { citizen: "民眾提供", agency: "處理單位提供" };

/** Where to load a photo from. Normally the public address. In the console, a
 * photo whose report was rejected, whose case was dismissed or whose platform
 * is not published is no longer served publicly (`public: false`); it is then
 * fetched with the staff token and shown from memory. */
function usePhotoAddress(p: PhotoItem): { src: string; failed: boolean } {
  const viaStaff = p.public === false && Boolean(p.staff_url);
  const [loaded, setLoaded] = useState("");
  const [failed, setFailed] = useState(false);
  const staffUrl = viaStaff ? p.staff_url || "" : "";
  useEffect(() => {
    if (!staffUrl) return;
    let alive = true;
    let objectUrl = "";
    setFailed(false);
    api
      .staffPhoto(staffUrl)
      .then((blob) => {
        if (!alive) return;
        objectUrl = URL.createObjectURL(blob);
        setLoaded(objectUrl);
      })
      .catch(() => alive && setFailed(true));
    return () => {
      alive = false;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [staffUrl]);
  return viaStaff ? { src: loaded, failed } : { src: api.mediaUrl(p.url), failed: false };
}

function Photo({ p, onRemove }: { p: PhotoItem; onRemove?: (p: PhotoItem) => void }) {
  const { src, failed } = usePhotoAddress(p);
  const hidden = p.public === false;
  const frame = "block overflow-hidden rounded border";
  const image = src ? (
    // eslint-disable-next-line @next/next/no-img-element
    <img src={src} alt={p.caption || KIND_LABEL[p.kind]} className="h-28 w-full object-cover" loading="lazy" />
  ) : (
    <div className="grid h-28 place-items-center text-[13px] text-[var(--muted)]">{failed ? "照片無法載入" : "載入中…"}</div>
  );
  return (
    <figure className="w-40 flex-none">
      {src ? (
        <a href={src} target="_blank" rel="noopener noreferrer" className={frame} style={{ borderColor: "var(--line)" }}>
          {image}
        </a>
      ) : (
        <div className={frame} style={{ borderColor: "var(--line)" }}>
          {image}
        </div>
      )}
      <figcaption className="mt-1 text-[12.5px] leading-snug text-[var(--muted)]">
        <span className="font-medium text-[var(--ink-2)]">{KIND_LABEL[p.kind]}</span> · {SOURCE_LABEL[p.source]}
        {hidden ? <span className="ml-1 rounded bg-[var(--surface-2)] px-1 text-[12px] text-[var(--ink-2)]">未公開</span> : null}
        <br />
        {fmtTime(p.created_at)}
        {p.caption ? <span className="block truncate">{p.caption}</span> : null}
        {onRemove ? (
          <button type="button" className="block py-1 text-[var(--sev-high)] hover:underline" onClick={() => onRemove(p)}>
            移除照片
          </button>
        ) : null}
      </figcaption>
    </figure>
  );
}

/** onRemove: console only, for roles that may take a photo down for good. */
export default function PhotoStrip({ photos, emptyText = "尚無現場照片", onRemove }: { photos: PhotoItem[]; emptyText?: string; onRemove?: (p: PhotoItem) => void }) {
  if (!photos.length) {
    return (
      <div className="af-subtle flex h-24 items-center justify-center text-xs text-[var(--muted)]">{emptyText}</div>
    );
  }
  const order: PhotoItem["kind"][] = ["before", "scene", "after"];
  const sorted = [...photos].sort((a, b) => order.indexOf(a.kind) - order.indexOf(b.kind) || a.created_at.localeCompare(b.created_at));
  return (
    <div className="flex gap-2 overflow-x-auto pb-1">
      {sorted.map((p) => (
        <Photo key={p.id} p={p} onRemove={onRemove} />
      ))}
    </div>
  );
}
