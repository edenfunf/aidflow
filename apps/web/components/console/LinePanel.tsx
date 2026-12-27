"use client";

// LINE 群組通知: status for everyone, the step-by-step binding guide and
// controls for the system administrator.

import { useCallback, useEffect, useState } from "react";
import { safeImageUrl } from "@/lib/safeUrl";
import { ErrorBox } from "@/components/ui";
import { API_BASE, api } from "@/lib/api";
import { fmtTime } from "@/lib/format";
import { NOTIFY_KIND_LABEL, NOTIFY_STATUS_LABEL } from "@/lib/labels";
import type { LineStatus, NotificationLogItem } from "@/lib/types";

export function LineStatusBanner({ status, onOpen }: { status: LineStatus | null; onOpen: () => void }) {
  if (!status) return null;
  if (!status.token_configured || (!status.bound && !status.webhook_enabled)) {
    return (
      <button type="button" className="af-btn af-btn-secondary min-h-11 w-full flex-wrap justify-between !whitespace-normal text-left" onClick={onOpen}>
        <span>LINE 通知尚未完成系統設定</span><span className="text-[var(--focus)]">查看設定說明 →</span>
      </button>
    );
  }
  if (status.bound) {
    return (
      <button type="button" onClick={onOpen} className="flex w-full items-center justify-between gap-3 rounded-md border px-4 py-2.5 text-left" style={{ borderColor: "#abefc6", background: "#ecfdf3" }}>
        <span className="flex items-center gap-2.5 text-[16px] font-medium text-[#067647]">
          <LineGlyph />
          LINE 通知已啟用：新通報會即時推播給{[status.group_bound !== false && status.group_id_masked ? "縣府群組" : null, status.users?.length ? `${status.users.length} 位個人` : null].filter(Boolean).join("與") || "承辦人員"}
        </span>
        <span className="text-[14px] text-[#067647]">設定 →</span>
      </button>
    );
  }
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 rounded-md border-2 px-4 py-3" style={{ borderColor: "#fedf89", background: "#fffaeb" }}>
      <div className="flex items-center gap-3">
        <LineGlyph size={34} />
        <div>
          <div className="text-[17px] font-semibold text-[#93370d]">尚未綁定 LINE 通知</div>
          <div className="hidden text-[15px] text-[#b54708] sm:block">有民眾通報時，系統無法即時通知承辦人員。完成綁定只要 3 步驟。</div>
        </div>
      </div>
      <button type="button" onClick={onOpen} className="af-btn af-btn-lg font-bold text-white" style={{ background: "#087844" }}>
        設定 LINE 通知
      </button>
    </div>
  );
}

function LineGlyph({ size = 26 }: { size?: number }) {
  return (
    <span className="grid flex-none place-items-center rounded-lg text-white" style={{ width: size, height: size, background: "#087844" }} aria-hidden="true">
      <svg width={size * 0.62} height={size * 0.62} viewBox="0 0 24 24" fill="currentColor">
        <path d="M12 3C6.5 3 2 6.6 2 11c0 3.9 3.5 7.2 8.3 7.9.3.1.8.2.9.5.1.3.1.7 0 1l-.1.9c0 .3-.2 1 .9.5s5.9-3.5 8-6C21.4 14.3 22 12.7 22 11c0-4.4-4.5-8-10-8z" />
      </svg>
    </span>
  );
}

export default function LinePanel({ platformId, canManage, onChange }: { platformId: string; canManage: boolean; onChange?: (s: LineStatus) => void }) {
  const [status, setStatus] = useState<LineStatus | null>(null);
  const [logs, setLogs] = useState<NotificationLogItem[]>([]);
  const [groupId, setGroupId] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);

  const load = useCallback(() => {
    api
      .lineStatus(platformId)
      .then((s) => {
        setStatus(s);
        onChange?.(s);
      })
      .catch((e) => setError((e as Error).message));
    api.notifications(platformId, 30).then((r) => setLogs(r.items)).catch(() => undefined);
  }, [platformId, onChange]);
  useEffect(() => {
    load();
  }, [load]);
  // the binding happens in LINE, not here: watch for it instead of asking for a reload
  const waiting = canManage && status !== null;
  useEffect(() => {
    if (!waiting) return;
    const id = window.setInterval(() => {
      if (!document.hidden) load();
    }, 5000);
    return () => window.clearInterval(id);
  }, [waiting, load]);

  const sendTest = async () => {
    setBusy("test");
    setError(null);
    setNote(null);
    try {
      const r = await api.lineTest(platformId);
      if (r.result === "sent") setNote(`測試訊息已送達 LINE（${r.total ?? 1} 個對象），請到 LINE 確認。`);
      else if (r.result === "simulated") setNote("尚未設定 LINE 金鑰：這次只留下紀錄，沒有實際送出。");
      else setError(`測試訊息沒有送出：${r.detail || "原因不明"}`);
      load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };
  const botLabel = status?.bot_name ? `「${status.bot_name}」${status.bot_basic_id ? `（${status.bot_basic_id}）` : ""}` : null;
  const botPicture = safeImageUrl(status?.bot_picture_url);
  const addUrl = status?.bot_basic_id ? `https://line.me/R/ti/p/${encodeURIComponent(status.bot_basic_id)}` : null;
  const groupBound = status ? (status.group_bound ?? status.bound) : false;
  const people = status?.users ?? [];
  const quotaLeft = status?.quota_limit != null && status?.quota_used != null ? status.quota_limit - status.quota_used : null;

  const run = async (key: string, fn: () => Promise<unknown>, done?: string) => {
    setBusy(key);
    setError(null);
    setNote(null);
    try {
      await fn();
      if (done) setNote(done);
      load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-5">
      {error ? <ErrorBox message={error} /> : null}
      {note ? <div className="rounded-md bg-[var(--surface-2)] px-4 py-3 text-[18px] font-medium text-[var(--ink)]">{note}</div> : null}
      {status ? (
        <div className="grid gap-5 lg:grid-cols-2">
          <div className="min-w-0 rounded-lg border bg-[var(--surface)] p-5 sm:p-6" style={{ borderColor: "var(--line)" }}>
            <div className="text-[22px] font-bold text-[var(--ink)]">目前狀態</div>
            <dl className="mt-4 grid grid-cols-[7rem_1fr] items-baseline gap-y-3.5 text-[18px] [overflow-wrap:anywhere] sm:grid-cols-[8.5rem_1fr]">
              <dt className="text-[var(--muted)]">群組綁定</dt>
              <dd className={groupBound ? "font-semibold text-[var(--st-done)]" : "font-semibold text-[#b54708]"}>{groupBound ? `已綁定（${status.group_id_masked}）` : "尚未綁定"}</dd>
              <dt className="text-[var(--muted)]">個人通知</dt>
              <dd>
                {people.length === 0 ? (
                  <span className="text-[var(--muted)]">尚無</span>
                ) : (
                  <ul className="space-y-1">
                    {people.map((u) => (
                      <li key={u.key} className="flex flex-wrap items-center gap-x-2">
                        <span className="font-semibold text-[var(--st-done)]">{u.name || "（未取得名稱）"}</span>
                        {u.bound_at ? <span className="text-[15px] text-[var(--muted)]">{fmtTime(u.bound_at)}</span> : null}
                        {canManage ? (
                          <button type="button" className="text-[16px] text-[var(--sev-high)] hover:underline" disabled={busy === u.key} onClick={() => window.confirm(`停止通知 ${u.name || "這位使用者"}？`) && run(u.key, () => api.lineUnbindUser(platformId, u.key), "已移除。")}>
                            移除
                          </button>
                        ) : null}
                      </li>
                    ))}
                  </ul>
                )}
              </dd>
              {status.bound_at ? (
                <>
                  <dt className="text-[var(--muted)]">綁定時間</dt>
                  <dd>{fmtTime(status.bound_at)}</dd>
                </>
              ) : null}
              <dt className="text-[var(--muted)]">LINE 金鑰</dt>
              <dd className={status.token_configured && status.token_valid === false ? "font-semibold text-[var(--sev-high)]" : undefined}>
                {!status.token_configured
                  ? "未設定（通知僅記錄為模擬）"
                  : status.token_valid === false
                    ? `無效：${status.token_error || "LINE 拒絕此金鑰"}`
                    : "已設定（實際推播）"}
              </dd>
              {botLabel ? (
                <>
                  <dt className="text-[var(--muted)]">通報機器人</dt>
                  <dd className="flex items-center gap-2">
                    {botPicture ? <img src={botPicture} alt="" className="h-9 w-9 rounded-full" /> : null}
                    {botLabel}
                  </dd>
                </>
              ) : null}
              {status.quota_limit != null ? (
                <>
                  <dt className="text-[var(--muted)]">本月推播額度</dt>
                  <dd className={quotaLeft != null && quotaLeft <= 0 ? "font-semibold text-[var(--sev-high)]" : undefined}>
                    已用 {status.quota_used ?? "—"} / {status.quota_limit} 則
                    {quotaLeft != null && quotaLeft <= 0 ? "（已用完，本月無法再推播）" : ""}
                  </dd>
                </>
              ) : null}
              <dt className="text-[var(--muted)]">Webhook</dt>
              <dd>{status.webhook_enabled ? "已啟用" : "未設定 LINE_CHANNEL_SECRET"}</dd>
            </dl>
            {canManage ? (
              <div className="mt-6 flex flex-wrap gap-3">
                <button type="button" className="af-btn af-btn-primary af-btn-lg" disabled={!status.bound || busy === "test"} onClick={sendTest}>
                  {busy === "test" ? "發送中…" : "發送測試訊息"}
                </button>
                {groupBound ? (
                  <button type="button" className="af-btn af-btn-danger af-btn-lg" disabled={busy === "unbind"} onClick={() => window.confirm("解除 LINE 群組綁定？之後新通報將不會推播到群組。") && run("unbind", () => api.lineUnbind(platformId), "已解除綁定。")}>
                    解除群組綁定
                  </button>
                ) : null}
              </div>
            ) : (
              <p className="mt-5 text-[16px] text-[var(--muted)]">LINE 通知的綁定與變更由系統管理者或業務主管設定。</p>
            )}
          </div>

          {canManage ? (
            <div className="min-w-0 rounded-lg border bg-[var(--surface)] p-5 sm:p-6" style={{ borderColor: "var(--line)" }}>
              {!status.token_configured || !status.webhook_enabled ? (
                <div className="mb-4 rounded-md border px-4 py-3 text-[16px] text-[#93370d]" style={{ borderColor: "#fedf89", background: "#fffaeb" }}>
                  <b>系統尚未接上 LINE 官方帳號。</b>請維運人員在伺服器設定 LINE Messaging API 的 Channel access token 與 Channel secret，並把下方 Webhook 網址填入 LINE Developers 後台；完成前無法綁定，通知也不會實際送出。
                </div>
              ) : null}
              <div className="text-[22px] font-bold text-[var(--ink)]">綁定步驟</div>
              <ol className="mt-4 space-y-6 text-[18px] leading-relaxed text-[var(--ink-2)]">
                <li className="flex gap-4">
                  <span className="grid h-10 w-10 flex-none place-items-center rounded-full text-[19px] font-bold text-white" style={{ background: "#087844" }}>1</span>
                  <span>
                    把通報機器人{botLabel || "（縣府的 LINE 官方帳號）"}
                    <b>邀請進承辦人員的 LINE 群組</b>。
                    {addUrl ? (
                      <>
                        {" "}
                        <a href={addUrl} target="_blank" rel="noopener noreferrer" className="text-[var(--focus)] hover:underline">
                          先加機器人為好友 →
                        </a>
                      </>
                    ) : null}
                  </span>
                </li>
                <li className="flex gap-4">
                  <span className="grid h-10 w-10 flex-none place-items-center rounded-full text-[19px] font-bold text-white" style={{ background: "#087844" }}>2</span>
                  <span>
                    在群組中輸入（<b>只發給個人</b>：加機器人好友後，在與機器人的一對一聊天輸入同一行）：
                    <span className="mt-3 flex flex-wrap items-center gap-3">
                      <code className="rounded-lg border-2 bg-white px-3 py-3 font-mono text-[26px] font-bold leading-none tracking-[0.1em] text-[#101828] sm:px-6 sm:py-4 sm:text-[40px] sm:tracking-[0.18em]" style={{ borderColor: "var(--line-2)" }}>
                        綁定 {status.bind_code}
                      </code>
                      <button type="button" className="af-btn af-btn-secondary af-btn-lg" onClick={() => navigator.clipboard?.writeText(`綁定 ${status.bind_code}`)}>
                        複製
                      </button>
                    </span>
                    {status.bind_code_expires_at ? (
                      <span className="mt-2 block text-[16px] text-[var(--muted)]">
                        有效至 {new Date(status.bind_code_expires_at).toLocaleTimeString("zh-TW", { hour: "2-digit", minute: "2-digit", hour12: false })}
                        {status.bind_code_minutes ? `（每組代碼 ${status.bind_code_minutes} 分鐘內有效）` : ""}
                        ，逾時或群組綁定成功後，本頁會自動換成新代碼。
                      </span>
                    ) : null}
                  </span>
                </li>
                <li className="flex gap-4">
                  <span className="grid h-10 w-10 flex-none place-items-center rounded-full text-[19px] font-bold text-white" style={{ background: "#087844" }}>3</span>
                  <span>機器人回覆「已綁定」即完成，本頁會自動更新；再按「發送測試訊息」確認收得到。群組只能綁一個（要換群組請先按「解除群組綁定」），個人可以多位同時接收；個人輸入「取消綁定」即停止。</span>
                </li>
              </ol>
              <div className="mt-6 flex flex-wrap items-center gap-x-3 gap-y-2 text-[16px]">
                <button type="button" className="text-[var(--focus)] hover:underline" disabled={busy === "code"} onClick={() => run("code", () => api.lineRegenerateCode(platformId), "已產生新的綁定代碼。")}>
                  重新產生代碼
                </button>
                <span className="text-[var(--faint)]">·</span>
                <span className="text-[var(--muted)]">
                  Webhook 網址：<code className="break-all text-[15px]">{API_BASE}{status.webhook_path}</code>
                </span>
              </div>
              <details className="mt-4">
                <summary className="cursor-pointer text-[16px] text-[var(--muted)]">已知群組 ID？手動綁定</summary>
                <div className="mt-2 flex gap-2">
                  <input className="af-input font-mono" placeholder="C 開頭的 33 碼群組 ID" value={groupId} onChange={(e) => setGroupId(e.target.value)} />
                  <button type="button" className="af-btn af-btn-primary" disabled={!groupId.trim() || busy === "bind"} onClick={() => run("bind", () => api.lineBind(platformId, groupId.trim()), "已綁定群組。")}>
                    綁定
                  </button>
                </div>
              </details>
            </div>
          ) : null}
        </div>
      ) : null}

      <div>
        <div className="text-[22px] font-bold text-[var(--ink)]">最近通知紀錄</div>
        {logs.length === 0 ? (
          <div className="mt-3 text-[18px] text-[var(--muted)]">尚無通知紀錄。</div>
        ) : (
          <div className="mt-3 overflow-x-auto">
            <table className="af-table af-table-stack text-[16px]">
              <thead>
                <tr>
                  <th>時間</th>
                  <th>管道</th>
                  <th>類型</th>
                  <th>對象</th>
                  <th>結果</th>
                </tr>
              </thead>
              <tbody>
                {logs.map((n) => (
                  <tr key={n.id}>
                    <td className="whitespace-nowrap font-mono text-[15px] text-[var(--muted)]">{fmtTime(n.created_at)}</td>
                    <td>{n.channel === "line" ? "LINE" : "Email"}</td>
                    <td>{NOTIFY_KIND_LABEL[n.kind] || n.kind}</td>
                    <td className="text-[16px] text-[var(--ink-2)]">{n.recipient || "—"}</td>
                    <td>
                      <span className={n.status === "sent" ? "text-[var(--st-done)]" : n.status === "failed" ? "text-[var(--sev-high)]" : "text-[var(--muted)]"}>{NOTIFY_STATUS_LABEL[n.status] || n.status}</span>
                      {n.detail ? <div className="text-[14px] text-[var(--faint)]">{n.detail}</div> : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
