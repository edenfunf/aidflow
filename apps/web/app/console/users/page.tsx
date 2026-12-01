"use client";

// 帳號管理 (系統管理者／業務主管): create staff accounts, assign roles, deactivate,
// reset passwords. Every change is written to the audit log by the API.

import Link from "next/link";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import ConsoleShell from "@/components/ConsoleShell";
import { EmptyState, ErrorBox, Skeleton } from "@/components/ui";
import { api } from "@/lib/api";
import { useMe } from "@/lib/auth";
import { fmtTime } from "@/lib/format";
import { STAFF_ROLE_LABEL } from "@/lib/labels";
import type { Role, UserItem } from "@/lib/types";

const ROLE_HELP: Record<Role, string> = {
  officer: "審核分流、上報 EMIC、案件處理紀錄、民間處理確認；可檢視通報者聯絡資料",
  supervisor: "最高權限：審核案件、帳號與角色、災害平台、LINE 設定、稽核紀錄，並可檢視通報者聯絡資料",
  admin: "帳號與角色、災害平台建立、圖層與 LINE 設定；不可檢視通報者個資",
};

/** The rule the API enforces, checked while typing instead of after a failed submit. */
function passwordProblem(pw: string): string | null {
  if (!pw) return null;
  if (pw.length < 10) return `密碼至少需 10 個字元（目前 ${pw.length} 個）`;
  const classes = [/[a-z]/, /[A-Z]/, /[0-9]/, /[^A-Za-z0-9]/].filter((r) => r.test(pw)).length;
  return classes < 2 ? "密碼需包含英文大小寫、數字或符號中至少兩種" : null;
}

/** 重設密碼: the new temporary password is typed into masked fields, twice, so
 * nobody in the operations room can read it off the screen and a typing
 * mistake does not lock the colleague out. */
function ResetPasswordDialog({ user, busy, onCancel, onSubmit }: { user: UserItem; busy: boolean; onCancel: () => void; onSubmit: (password: string) => void }) {
  const [pw, setPw] = useState("");
  const [again, setAgain] = useState("");
  const [show, setShow] = useState(false);
  const titleId = useId();
  const firstRef = useRef<HTMLInputElement | null>(null);
  const problem = passwordProblem(pw);
  const mismatch = again.length > 0 && pw !== again;
  const ready = Boolean(pw) && !problem && pw === again;

  useEffect(() => {
    firstRef.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onCancel();
    };
    window.addEventListener("keydown", onKey);
    // the page behind the dialog must not scroll under a phone's keyboard
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      window.removeEventListener("keydown", onKey);
      document.body.style.overflow = previous;
    };
  }, [onCancel]);

  // rendered on <body>, above the sticky console header
  return createPortal(
    <div className="fixed inset-0 z-50 flex items-end justify-center bg-black/45 sm:items-center sm:p-4" onMouseDown={(e) => e.target === e.currentTarget && !busy && onCancel()}>
      <form
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className="max-h-[92dvh] w-full overflow-y-auto rounded-t-xl bg-[var(--surface)] p-5 shadow-xl sm:max-w-md sm:rounded-xl sm:p-6"
        onSubmit={(e) => {
          e.preventDefault();
          if (ready && !busy) onSubmit(pw);
        }}
      >
        <h2 id={titleId} className="text-[19px] font-semibold text-[var(--ink)]">
          重設密碼
        </h2>
        <p className="mt-1 text-[15px] text-[var(--ink-2)]">
          為 <b>{user.display_name}</b>（<span className="font-mono">{user.username}</span>）設定新的臨時密碼。重設後這個帳號現有的登入會全部失效，帳號鎖定也會解除。
        </p>
        <label className="mt-4 block">
          <span className="af-label">新的臨時密碼（至少 10 字元，含兩種字元類型）</span>
          <input ref={firstRef} className="af-input mt-1" type={show ? "text" : "password"} value={pw} onChange={(e) => setPw(e.target.value)} autoComplete="new-password" autoCapitalize="none" autoCorrect="off" spellCheck={false} maxLength={128} aria-invalid={Boolean(problem)} required />
          {problem ? <span className="mt-1 block text-[14px] text-[var(--sev-high)]">{problem}</span> : null}
        </label>
        <label className="mt-3 block">
          <span className="af-label">再輸入一次</span>
          <input className="af-input mt-1" type={show ? "text" : "password"} value={again} onChange={(e) => setAgain(e.target.value)} autoComplete="new-password" autoCapitalize="none" autoCorrect="off" spellCheck={false} maxLength={128} aria-invalid={mismatch} required />
          {mismatch ? <span className="mt-1 block text-[14px] text-[var(--sev-high)]">兩次輸入的密碼不一致</span> : null}
        </label>
        <label className="mt-3 flex cursor-pointer items-center gap-2 py-1 text-[15px] text-[var(--ink-2)]">
          <input type="checkbox" className="h-4 w-4" checked={show} onChange={(e) => setShow(e.target.checked)} />
          顯示密碼（請先確認旁人看不到螢幕）
        </label>
        <div className="mt-5 grid gap-2 sm:flex sm:justify-end">
          <button type="button" className="af-btn af-btn-secondary af-btn-lg sm:order-1" disabled={busy} onClick={onCancel}>
            取消
          </button>
          <button type="submit" className="af-btn af-btn-primary af-btn-lg sm:order-2" disabled={!ready || busy}>
            {busy ? "重設中…" : "確認重設密碼"}
          </button>
        </div>
      </form>
    </div>,
    document.body
  );
}

export default function UsersPage() {
  const { me, can } = useMe();
  const [users, setUsers] = useState<UserItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [form, setForm] = useState<{ username: string; display_name: string; role: Role; password: string }>({ username: "", display_name: "", role: "officer", password: "" });
  const [resetFor, setResetFor] = useState<UserItem | null>(null);
  const closeReset = useCallback(() => setResetFor(null), []);

  const load = useCallback(() => {
    api.listUsers().then(setUsers).catch((e) => setError((e as Error).message));
  }, []);
  useEffect(() => {
    if (can("manage_users")) load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [me]);

  const run = async <T,>(key: string, fn: () => Promise<T>, done: string | ((result: T) => string)) => {
    setBusy(key);
    setError(null);
    setNotice(null);
    try {
      const result = await fn();
      setNotice(typeof done === "function" ? done(result) : done);
      load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  if (me && !can("manage_users")) {
    return (
      <ConsoleShell title="帳號管理">
        <EmptyState title="只有系統管理者與業務主管可以管理帳號" />
      </ConsoleShell>
    );
  }

  // same rules the API enforces, shown while typing instead of after a failed submit
  const uname = form.username.trim();
  const usernameHint = !uname
    ? null
    : uname.length < 3
      ? "帳號至少需 3 個字元"
      : !/^[A-Za-z0-9._-]+$/.test(uname)
        ? "帳號只能使用英文字母、數字與 . _ -"
        : null;
  const pw = form.password;
  const passwordHint = passwordProblem(pw);

  return (
    <ConsoleShell title="帳號管理" crumbs={[{ href: "/console", label: "政府管理後台" }, { label: "帳號管理" }]}>
      {error ? (
        <div className="mb-3">
          <ErrorBox message={error} />
        </div>
      ) : null}
      {notice ? <div className="mb-3 rounded-md bg-[var(--surface-2)] px-4 py-2.5 text-[16px] text-[var(--ink-2)]">{notice}</div> : null}
      <div className="grid gap-4 xl:grid-cols-12">
        <section className="af-panel min-w-0 p-5 xl:col-span-4">
          <h2 className="text-[19px] font-semibold text-[var(--ink)]">新增帳號</h2>
          <div className="mt-3 space-y-3">
            <label className="block">
              <span className="af-label">帳號（英數字）</span>
              <input className="af-input mt-1 font-mono" value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} maxLength={64} autoComplete="off" aria-invalid={Boolean(usernameHint)} />
              {usernameHint ? <span className="mt-1 block text-[14px] text-[var(--sev-high)]">{usernameHint}</span> : <span className="mt-1 block text-[13px] text-[var(--muted)]">3–64 個字元，例：renai01</span>}
            </label>
            <label className="block">
              <span className="af-label">顯示名稱（例：仁愛鄉公所 王承辦）</span>
              <input className="af-input mt-1" value={form.display_name} onChange={(e) => setForm({ ...form, display_name: e.target.value })} maxLength={60} />
            </label>
            <div>
              <span className="af-label">角色</span>
              <div className="mt-1 space-y-1.5">
                {(Object.keys(ROLE_HELP) as Role[]).map((r) => (
                  <label key={r} className={`flex cursor-pointer items-start gap-2.5 rounded-md border p-2.5 ${form.role === r ? "border-[var(--brand)] bg-[var(--surface-2)]" : "border-[var(--line)]"}`}>
                    <input type="radio" className="mt-1 h-4 w-4" checked={form.role === r} onChange={() => setForm({ ...form, role: r })} />
                    <span>
                      <span className="block text-[16px] font-semibold text-[var(--ink)]">{STAFF_ROLE_LABEL[r]}</span>
                      <span className="block text-[13px] text-[var(--muted)]">{ROLE_HELP[r]}</span>
                    </span>
                  </label>
                ))}
              </div>
            </div>
            <label className="block">
              <span className="af-label">初始密碼（至少 10 字元，含兩種字元類型）</span>
              <input className="af-input mt-1" type="password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} autoComplete="new-password" aria-invalid={Boolean(passwordHint)} />
              {passwordHint ? (
                <span className="mt-1 block text-[14px] text-[var(--sev-high)]">{passwordHint}</span>
              ) : (
                <span className="mt-1 block text-[13px] text-[var(--muted)]">這是暫時的密碼，請使用者第一次登入後就改成自己的密碼；系統設定為強制變更時，登入後會先要求變更。</span>
              )}
            </label>
            <button
              type="button"
              className="af-btn af-btn-primary af-btn-lg w-full"
              disabled={!uname || !form.display_name.trim() || !pw || Boolean(usernameHint) || Boolean(passwordHint) || busy === "create"}
              onClick={() =>
                run(
                  "create",
                  async () => {
                    const created = await api.createUser({ ...form, username: form.username.trim(), display_name: form.display_name.trim() });
                    setForm({ username: "", display_name: "", role: "officer", password: "" });
                    return created;
                  },
                  // the server says whether this account really has to change its password first
                  (created) => (created.must_change_password ? "已建立帳號，使用者第一次登入時須先變更密碼。請以安全方式告知初始密碼。" : "已建立帳號。請以安全方式告知使用者初始密碼，並請對方登入後自行變更。")
                )
              }
            >
              建立帳號
            </button>
          </div>
        </section>

        <section className="af-panel min-w-0 overflow-x-auto xl:col-span-8">
          {users === null ? (
            <Skeleton className="m-4 h-40" />
          ) : (
            <table className="af-table af-table-stack min-w-[760px]">
              <thead>
                <tr>
                  <th>帳號</th>
                  <th>角色</th>
                  <th>狀態</th>
                  <th>最後登入</th>
                  <th className="text-right">操作</th>
                </tr>
              </thead>
              <tbody>
                {users.map((u) => {
                  const self = me?.id === u.id;
                  return (
                    <tr key={u.id} className={u.active ? "" : "opacity-60"}>
                      <td>
                        <div className="text-[16px] font-semibold text-[var(--ink)]">
                          {u.display_name}
                          {self ? <span className="ml-1.5 text-[13px] font-normal text-[var(--muted)]">（您）</span> : null}
                        </div>
                        <div className="font-mono text-[13px] text-[var(--muted)]">{u.username}</div>
                      </td>
                      <td>
                        <select className="af-input !w-auto !py-1.5" value={u.role} disabled={self || Boolean(busy)} onChange={(e) => run(`role-${u.id}`, () => api.updateUser(u.id, { role: e.target.value as Role }), `已變更 ${u.display_name} 的角色。`)}>
                          {(Object.keys(STAFF_ROLE_LABEL) as Role[]).map((r) => (
                            <option key={r} value={r}>
                              {STAFF_ROLE_LABEL[r]}
                            </option>
                          ))}
                        </select>
                      </td>
                      <td className="text-[15px]">
                        {u.active ? <span className="text-[var(--st-done)]">啟用</span> : <span className="text-[var(--muted)]">停用</span>}
                        {u.locked ? <div className="text-[13px] text-[var(--sev-high)]">暫時鎖定中</div> : null}
                        {u.must_change_password ? <div className="text-[13px] text-[var(--st-pending)]">待變更密碼</div> : null}
                      </td>
                      <td className="text-[14px] text-[var(--muted)]"><span className="md:hidden">最後登入 </span>{u.last_login_at ? fmtTime(u.last_login_at) : "尚未登入"}</td>
                      <td className="text-right">
                        <div className="flex justify-end gap-1.5">
                          {/* one's own password is changed with the current one, on the account page */}
                          {self ? (
                            <Link href="/console/account" className="af-btn af-btn-secondary">
                              變更密碼
                            </Link>
                          ) : (
                            <button type="button" className="af-btn af-btn-secondary" disabled={Boolean(busy)} onClick={() => setResetFor(u)}>
                              重設密碼
                            </button>
                          )}
                          {!self ? (
                            <button type="button" className={`af-btn ${u.active ? "af-btn-danger" : "af-btn-secondary"}`} disabled={Boolean(busy)} onClick={() => (u.active ? window.confirm(`停用 ${u.display_name}？該帳號將立即登出。`) : true) && run(`act-${u.id}`, () => api.updateUser(u.id, { active: !u.active }), u.active ? "已停用帳號。" : "已啟用帳號。")}>
                              {u.active ? "停用" : "啟用"}
                            </button>
                          ) : null}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </section>
      </div>
      {resetFor ? (
        <ResetPasswordDialog
          user={resetFor}
          busy={busy === `pw-${resetFor.id}`}
          onCancel={closeReset}
          onSubmit={(password) =>
            run(
              `pw-${resetFor.id}`,
              async () => {
                const updated = await api.updateUser(resetFor.id, { password });
                setResetFor(null);
                return updated;
              },
              (updated) => (updated.must_change_password ? "已重設密碼，使用者下次登入時須先變更密碼；鎖定已解除。" : "已重設密碼，鎖定已解除。請以安全方式告知使用者新密碼，並請對方登入後自行變更。")
            )
          }
        />
      ) : null}
    </ConsoleShell>
  );
}
