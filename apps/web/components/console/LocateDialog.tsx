"use client";

// Fill in where a report without a position happened. The officer reads what
// the citizen wrote (or calls them), points at the map and, when the report is
// credible, sends it straight to review.

import dynamic from "next/dynamic";
import { useEffect, useRef, useState } from "react";
import PhotoStrip from "@/components/PhotoStrip";
import { ErrorBox, Skeleton } from "@/components/ui";
import { api } from "@/lib/api";
import { fmtTime } from "@/lib/format";
import { CATEGORY_LABEL, categoryHex } from "@/lib/labels";
import type { PhotoItem, ReportInternal } from "@/lib/types";

const PickerMap = dynamic(() => import("@/components/PickerMap"), { ssr: false, loading: () => <Skeleton className="h-full w-full" /> });

export default function LocateDialog({ platformId, report, center, zoom, onClose, onDone }: {
  platformId: string; report: ReportInternal; center: [number, number]; zoom: number;
  onClose: () => void; onDone: (message: string) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [detail, setDetail] = useState<{ report: ReportInternal; photos: PhotoItem[] } | null>(null);
  const [point, setPoint] = useState<[number, number] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  useEffect(() => {
    let alive = true;
    // contact details come only from this endpoint, which records who looked
    api.getReport(report.id).then((d) => { if (alive) setDetail(d); }).catch((e) => { if (alive) setError((e as Error).message); });
    return () => { alive = false; };
  }, [report.id]);

  async function save(review: boolean) {
    if (!point || busy) return;
    setBusy(true);
    setError(null);
    let located: ReportInternal;
    try {
      located = await api.locateReport(report.id, point[0], point[1]);
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
      return;
    }
    // the position is stored from here on: a failure below must not suggest otherwise
    let message = located.case_id ? "已補上位置，這筆通報已歸入案件。" : "已補上位置。這個地點還沒達到成案人數，可在下方按「人工成案」。";
    if (review && !located.case_id && located.cluster_id) {
      try {
        const c = await api.promoteCluster(platformId, located.cluster_id);
        message = `已補上位置並成案（${c.case_number}），請到「待審核」處理。`;
      } catch (e) {
        message = `已補上位置，但沒有成案：${(e as Error).message}。請在下方按「人工成案」再試一次。`;
      }
    }
    onDone(message);
  }

  const r = detail?.report ?? report;
  const contact = [r.reporter_name, r.reporter_contact, r.reporter_email].filter(Boolean).join("　");
  return (
    <dialog ref={dialog} aria-labelledby="locate-title" onClose={onClose} onCancel={(e) => { if (busy) e.preventDefault(); }}
      className="af-panel m-auto max-h-[94dvh] w-[min(94vw,760px)] overflow-y-auto p-4 text-[var(--ink)] backdrop:bg-black/60">
      <h2 id="locate-title" className="text-[21px] font-bold">補上通報位置</h2>
      <dl className="mt-2 space-y-1 text-[16px]">
        <div><dt className="inline font-semibold">災情　</dt><dd className="inline">{CATEGORY_LABEL[r.category] || r.category} · {fmtTime(r.created_at)}</dd></div>
        <div><dt className="inline font-semibold">民眾填的地點　</dt><dd className="inline">{r.address || "沒有填寫"}</dd></div>
        <div><dt className="inline font-semibold">說明　</dt><dd className="inline">{r.description || "沒有描述"}</dd></div>
        <div><dt className="inline font-semibold">聯絡方式　</dt><dd className="inline">{contact || (r.pii_hidden ? "有留資料，您的角色不可檢視" : detail ? "沒有留下" : "載入中…")}</dd></div>
      </dl>
      {detail && detail.photos.length > 0 && <div className="mt-2"><PhotoStrip photos={detail.photos} /></div>}
      <p className="mt-3 text-[16px] text-[var(--ink-2)]">在地圖上點一下災害發生處，點錯可以再點或拖動圖釘。位置存檔後不能在這裡修改。</p>
      <div className="mt-2 h-[42dvh] min-h-[240px] overflow-hidden rounded-md border border-[var(--line)]">
        <PickerMap center={center} zoom={zoom} point={point} color={categoryHex(r.category)} onPick={(lat, lon) => setPoint([lat, lon])} />
      </div>
      {error && <div className="mt-3" role="alert"><ErrorBox message={error} /></div>}
      <div className="mt-3 flex flex-wrap justify-end gap-2">
        <button type="button" className="af-btn af-btn-ghost min-h-11" disabled={busy} onClick={() => dialog.current?.close()}>取消</button>
        <button type="button" className="af-btn af-btn-secondary min-h-11" disabled={!point || busy} onClick={() => save(false)}>只存位置</button>
        <button type="button" className="af-btn af-btn-primary min-h-11" disabled={!point || busy} onClick={() => save(true)}>{busy ? "儲存中…" : point ? "存位置並成案" : "請先在地圖上點位置"}</button>
      </div>
    </dialog>
  );
}
