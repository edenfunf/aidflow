// API client. Base URL from NEXT_PUBLIC_API_BASE_URL, falling back to
// api.<same-domain> on deployed hosts and port 8000 of the same machine in
// development. Console calls carry the staff login token (sessionStorage); a
// 401 on a console call clears it and sends the operator to /login.
//
// Every slug or id that becomes part of a path goes through seg()
// (percent-encoding; "." / ".." / "" can never be a segment), and request()
// refuses a path that is not a plain /v1/… path before anything is sent.

import type {
  AuditEvent,
  CaseActionResponse,
  CaseDetail,
  CaseItem,
  CaseStatus,
  ClusterRow,
  CommunitySubmitResponse,
  ConnectorStatusItem,
  ConsoleOverview,
  DomainItem,
  GlobalOverview,
  HealthResponse,
  LayerResponse,
  LayerStatusItem,
  LineStatus,
  LoginResponse,
  MapFeatureCollection,
  Me,
  ModuleSpecItem,
  NearbyReport,
  NotificationLogItem,
  PhotoItem,
  PlatformDetail,
  PlatformDraft,
  PlatformItem,
  PlatformOptions,
  PlatformPreview,
  PublicCase,
  PublicCaseDetail,
  PublicPlatform,
  ReportInternal,
  ReviewDecision,
  Role,
  Situation,
  SubmitReportPayload,
  SubmitReportResponse,
  UserItem,
} from "./types";
import { safeApiPath, seg } from "./safeUrl";

import { apiOrigin } from "./apiOrigin.cjs";

function resolveApiBase(): string {
  const configured = apiOrigin(process.env.NEXT_PUBLIC_API_BASE_URL);
  if (configured) return configured;
  // while the server prerenders the page shell nothing is fetched
  if (typeof window === "undefined") return "";
  // the API is reached with the scheme the page itself was loaded with
  // (https in production; plain http only on a developer's own machine)
  const { protocol, hostname } = window.location;
  // (one name for both spellings: the Content-Security-Policy lists localhost:8000)
  if (hostname === "localhost" || hostname === "127.0.0.1") return `${protocol}//localhost:8000`;
  return `${protocol}//api.${hostname.replace(/^www\./, "")}`;
}

export const API_BASE = resolveApiBase().replace(/\/$/, "");

// ── session token ──────────────────────────────────────────────────────
// sessionStorage: a closed browser tab ends the session on a shared EOC PC
const TOKEN_STORAGE = "aidflow.session";

export function getToken(): string {
  if (typeof window === "undefined") return "";
  try {
    return window.sessionStorage.getItem(TOKEN_STORAGE) || "";
  } catch {
    return "";
  }
}

export function setToken(value: string): void {
  try {
    if (value) window.sessionStorage.setItem(TOKEN_STORAGE, value);
    else window.sessionStorage.removeItem(TOKEN_STORAGE);
  } catch {
    /* storage unavailable */
  }
}

export class ApiError extends Error {
  status: number;
  detail: unknown;
  constructor(status: number, message: string, detail?: unknown) {
    super(message);
    this.status = status;
    this.detail = detail;
  }
}

function isPublicPath(path: string): boolean {
  return path.startsWith("/v1/public") || path === "/v1/auth/login";
}

// hadToken: a session was open and the server no longer accepts it (expired,
// idle too long, revoked) — the login page then says so
function redirectToLogin(hadToken: boolean): void {
  if (typeof window === "undefined") return;
  const here = window.location.pathname + window.location.search;
  if (window.location.pathname.startsWith("/login")) return;
  window.location.assign(`/login?next=${encodeURIComponent(here)}${hadToken ? "&reason=expired" : ""}`);
}

// An account whose password was set by someone else gets 403 with this code on
// every endpoint but its own profile, the password change and sign-out.
const PASSWORD_CHANGE_REQUIRED = "password_change_required";

function mustChangePassword(status: number, detail: unknown): boolean {
  return status === 403 && typeof detail === "object" && detail !== null && (detail as { code?: unknown }).code === PASSWORD_CHANGE_REQUIRED;
}

function redirectToPasswordChange(): void {
  if (typeof window === "undefined") return;
  const here = window.location.pathname;
  if (!here.startsWith("/console") || here.startsWith("/console/account")) return;
  window.location.assign(`/console/account?force=1&next=${encodeURIComponent(here + window.location.search)}`);
}

// What the API answers to a caller in its own words is Chinese; the few short
// English ones (unknown id, request too large, a parameter no page sends …)
// are for programs, so the screens show these sentences instead.
const STATUS_MESSAGE: Record<number, string> = {
  400: "送出的資料格式不正確，請檢查後再試。",
  401: "登入已失效，請重新登入。",
  403: "您的角色沒有這個操作的權限，或此功能目前未開放。",
  404: "找不到這筆資料，可能已被移除或網址不正確。",
  405: "系統不支援這個操作。",
  413: "送出的內容過大，請減少內容或縮小檔案後再試。",
  422: "送出的資料格式不正確，請檢查後再試。",
  429: "操作太頻繁，請稍候一分鐘再試。",
};

function readable(status: number, text: string): string {
  return /[\u4e00-\u9fff]/.test(text) ? text : STATUS_MESSAGE[status] || "系統無法處理這個操作，請稍後再試。";
}

// FastAPI 422 bodies are a list of pydantic errors; turn them into one
// readable Chinese sentence instead of showing raw JSON.
const FIELD_LABEL: Record<string, string> = {
  username: "帳號",
  display_name: "顯示名稱",
  password: "密碼",
  new_password: "新密碼",
  current_password: "目前密碼",
  role: "角色",
  name: "名稱",
  description: "說明",
  email: "Email",
  phone: "電話",
  lat: "緯度",
  lon: "經度",
  status: "狀態",
  note: "備註",
  reason: "退回原因",
  category: "災情類別",
  caption: "照片說明",
  helper_name: "稱呼",
  address: "地址",
  reporter_name: "稱呼",
  reporter_contact: "電話",
  reporter_email: "Email",
  hazards: "災害類型",
  custom_hazards: "自訂災害類型",
  towns: "鄉鎮市區",
  emic_case_no: "EMIC 案號",
  emic_status: "EMIC 處理狀態",
  assigned_unit: "處理單位",
  group_id: "LINE 群組 ID",
};

type ValidationItem = { type?: string; loc?: (string | number)[]; msg?: string; ctx?: Record<string, unknown> };

function describeValidation(items: ValidationItem[]): string {
  const parts = items.slice(0, 3).map((e) => {
    const key = [...(e.loc || [])].reverse().find((x) => typeof x === "string" && x !== "body") as string | undefined;
    const field = (key && FIELD_LABEL[key]) || "欄位";
    const ctx = e.ctx || {};
    switch (e.type) {
      case "missing":
        return `${field}為必填`;
      case "string_too_short":
        return `${field}至少需 ${ctx.min_length} 個字元`;
      case "string_too_long":
        return `${field}最多 ${ctx.max_length} 個字元`;
      case "too_short":
        return `${field}至少需 ${ctx.min_length} 項`;
      case "too_long":
        return `${field}最多 ${ctx.max_length} 項`;
      case "greater_than_equal":
        return `${field}不可小於 ${ctx.ge}`;
      case "less_than_equal":
        return `${field}不可大於 ${ctx.le}`;
      case "string_pattern_mismatch":
        return `${field}格式不正確`;
      case "uuid_parsing":
      case "int_parsing":
      case "float_parsing":
      case "bool_parsing":
        return `${field}格式不正確`;
      case "enum":
      case "literal_error":
        return `${field}的選項不正確`;
      case "extra_forbidden":
        return "送出的內容含有系統不接受的欄位";
      case "value_error": {
        // a rule written by this system: its own sentence, without pydantic's prefix
        const own = String(e.msg || "").replace(/^Value error,\s*/, "");
        return /[\u4e00-\u9fff]/.test(own) ? own.replace(/[。；]+$/, "") : `${field}格式不正確`;
      }
      default:
        return `${field}格式不正確`;
    }
  });
  return `${parts.join("；")}。`;
}

/** The only shape a request path may have: /v1/… built from literal text and
 * seg()-encoded values. No dot segments, no backslash or whitespace, and no
 * encoded dot, slash or backslash that a proxy might decode into one. */
export function isSafeApiPath(path: string): boolean {
  const bare = path.split("?")[0];
  if (!bare.startsWith("/v1/") || bare.includes("//")) return false;
  if (/[\\\s\u0000-\u001f\u007f#]/.test(path)) return false;
  if (/(^|\/)\.{1,2}(\/|$)/.test(bare)) return false;
  return !/%(?:2e|2f|5c|00)/i.test(bare);
}

async function request<T>(path: string, init?: RequestInit & { rawBody?: boolean }): Promise<T> {
  if (!isSafeApiPath(path)) throw new ApiError(400, "網址格式不正確，請回上一頁再試一次。");
  const headers: Record<string, string> = { ...((init?.headers as Record<string, string>) || {}) };
  if (init?.body && !init.rawBody && !headers["Content-Type"]) headers["Content-Type"] = "application/json";
  const token = getToken();
  if (token && !isPublicPath(path)) headers.Authorization = `Bearer ${token}`;

  // a request that never answers must not hold the page (and a browser connection) forever;
  // uploads get longer because a phone photo on a slow link really takes that long
  const timeoutMs = init?.rawBody ? 120_000 : 20_000;
  const attempt = async () => {
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), timeoutMs);
    const cancel = () => ctl.abort();
    const parent = init?.signal;
    if (parent?.aborted) cancel();
    parent?.addEventListener("abort", cancel, { once: true });
    try {
      const res = await fetch(`${API_BASE}${path}`, {
        ...init, headers, cache: "no-store", signal: ctl.signal, credentials: "omit", redirect: "error",
      });
      // Keep the timeout running until the response body has arrived.
      const body = res.status === 204 ? undefined : await res.json().catch((error) => {
        if (res.ok || ctl.signal.aborted) throw error;
        return undefined;
      });
      return { res, body };
    } finally {
      clearTimeout(timer);
      parent?.removeEventListener("abort", cancel);
    }
  };
  let result: Awaited<ReturnType<typeof attempt>>;
  try {
    try {
      result = await attempt();
    } catch (first) {
      // reads are safe to repeat once (a restart or a dropped connection); writes are not
      if (init?.signal?.aborted || (init?.method || "GET").toUpperCase() !== "GET") throw first;
      result = await attempt();
    }
  } catch (err) {
    const timedOut = (err as Error)?.name === "AbortError";
    throw new ApiError(0, timedOut ? "伺服器回應逾時，請稍後再試一次。" : `無法連線到 API（${API_BASE}），請確認後端是否啟動。`, err);
  }
  const { res, body } = result;
  if (!res.ok) {
    let detail: unknown = `${res.status} ${res.statusText}`;
    let message = String(detail);
    if (body !== undefined) {
      detail = body?.detail ?? body;
      message =
        typeof body?.detail === "string"
          ? readable(res.status, body.detail)
          : Array.isArray(body?.detail)
            ? describeValidation(body.detail)
            : readable(res.status, String(body?.detail?.message || ""));
    } else {
      /* non-JSON error */
      message = readable(res.status, "");
    }
    if (res.status === 401 && !isPublicPath(path)) {
      setToken("");
      redirectToLogin(Boolean(token));
    }
    if (mustChangePassword(res.status, detail)) redirectToPasswordChange();
    // 4xx carries our own wording and tells the user what to do; a 5xx body can
    // carry internals, so the screens only ever show a generic sentence.
    if (res.status >= 500) {
      // the one 5xx a user can act on: many photos are being processed right now
      if (res.status === 503 && init?.rawBody) throw new ApiError(503, "目前上傳的照片較多，請稍候再試一次。", detail);
      throw new ApiError(res.status, "系統暫時無法處理這個操作，請稍後再試；若持續發生請聯繫系統管理者。", detail);
    }
    throw new ApiError(res.status, message, detail);
  }
  return body as T;
}

async function requestImage(path: string): Promise<Blob> {
  const safe = safeApiPath(path);
  if (!safe || !isSafeApiPath(safe) || isPublicPath(safe)) throw new ApiError(400, "網址格式不正確，請回上一頁再試一次。");
  const token = getToken();
  let res: Response;
  try {
    res = await fetch(`${API_BASE}${safe}`, { headers: token ? { Authorization: `Bearer ${token}` } : {}, cache: "no-store", credentials: "omit", redirect: "error", signal: AbortSignal.timeout(20_000) });
  } catch (err) {
    throw new ApiError(0, "無法載入照片，請稍後再試一次。", err);
  }
  if (res.status === 401) {
    setToken("");
    redirectToLogin(Boolean(token));
  }
  if (!res.ok) throw new ApiError(res.status, "無法載入照片。");
  const blob = await res.blob();
  // only ever hand image data to an <img>
  if (!/^image\/(jpeg|png|webp|gif|heic|heif)$/i.test(blob.type)) throw new ApiError(415, "無法載入照片。");
  return blob;
}

function tokenMissingInQuery(detail: unknown): boolean {
  return Array.isArray(detail) && detail.some((d: ValidationItem) => d?.type === "missing" && d.loc?.[0] === "query" && d.loc?.[1] === "token");
}

function qs(params: Record<string, string | number | boolean | undefined | null>): string {
  const search = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== "") search.set(k, String(v));
  }
  const s = search.toString();
  return s ? `?${s}` : "";
}

type CaseQuery = {
  phase?: string;
  status?: string;
  track?: string;
  category?: string;
  town?: string;
  severity?: string;
  since_hours?: number;
  sort?: string;
  limit?: number;
  offset?: number;
};

export const api = {
  health: () => request<HealthResponse>("/v1/health"),
  overview: () => request<GlobalOverview>("/v1/overview"),

  // ── auth ──
  login: (username: string, password: string) =>
    request<LoginResponse>("/v1/auth/login", { method: "POST", body: JSON.stringify({ username, password }) }),
  me: () => request<Me>("/v1/auth/me"),
  logout: () => request<{ ok: boolean }>("/v1/auth/logout", { method: "POST" }),
  changePassword: (current_password: string, new_password: string) =>
    request<{ token: string; expires_at: string }>("/v1/auth/password", { method: "POST", body: JSON.stringify({ current_password, new_password }) }),
  listUsers: () => request<UserItem[]>("/v1/users"),
  createUser: (body: { username: string; display_name: string; role: Role; password: string }) =>
    request<UserItem>("/v1/users", { method: "POST", body: JSON.stringify(body) }),
  updateUser: (id: string, body: { display_name?: string; role?: Role; active?: boolean; password?: string }) =>
    request<UserItem>(`/v1/users/${seg(id)}`, { method: "PATCH", body: JSON.stringify(body) }),
  securityAudit: (params: { kind?: string; limit?: number } = {}) => request<{ items: AuditEvent[] }>(`/v1/admin/audit${qs(params)}`),

  // ── public portal ──
  publicPlatforms: () => request<{ items: PublicPlatform[]; total: number }>("/v1/public/platforms"),
  publicPlatform: (slug: string) => request<PublicPlatform>(`/v1/public/platforms/${seg(slug)}`),
  situation: (slug: string) => request<Situation>(`/v1/public/platforms/${seg(slug)}/situation`),
  publicMap: (slug: string, params: { since_hours?: number; include_reports?: boolean } = {}) =>
    request<MapFeatureCollection>(`/v1/public/platforms/${seg(slug)}/map${qs(params)}`),
  publicCases: (slug: string, params: CaseQuery = {}) =>
    request<{ items: PublicCase[]; total: number }>(`/v1/public/platforms/${seg(slug)}/cases${qs(params)}`),
  publicCase: (slug: string, caseId: string) =>
    request<PublicCaseDetail>(`/v1/public/platforms/${seg(slug)}/cases/${seg(caseId)}`),
  nearbyReports: (slug: string, body: { lat: number; lon: number; category: string }) =>
    request<{ items: NearbyReport[]; radius_m: number }>("/v1/public/platforms/" + seg(slug) + "/nearby", {
      method: "POST", body: JSON.stringify(body),
    }),
  submitReport: (slug: string, payload: SubmitReportPayload) =>
    request<SubmitReportResponse>(`/v1/public/platforms/${seg(slug)}/reports`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  // uploadToken: the upload_token returned when this report was filed; the API
  // only accepts photos for a report from the browser that submitted it
  uploadReportPhoto: (reportId: string, file: File, uploadToken?: string | null, caption?: string) => {
    const form = new FormData();
    form.append("file", file);
    if (caption) form.append("caption", caption);
    return request<PhotoItem>(`/v1/public/reports/${seg(reportId)}/photos`, {
      method: "POST",
      body: form,
      rawBody: true,
      headers: uploadToken ? { "X-Upload-Token": uploadToken } : undefined,
    });
  },
  submitCommunityReport: (slug: string, caseId: string, body: { before: File; files: File[]; note?: string; helper_name: string; helper_contact: string }) => {
    const form = new FormData();
    body.files.forEach((f) => form.append("files", f));
    if (body.note) form.append("note", body.note);
    form.append("before", body.before);
    form.append("helper_name", body.helper_name);
    form.append("helper_contact", body.helper_contact);
    return request<CommunitySubmitResponse>(`/v1/public/platforms/${seg(slug)}/cases/${seg(caseId)}/community-report`, {
      method: "POST",
      body: form,
      rawBody: true,
    });
  },
  // The token travels in the request body, where proxies and access logs do
  // not record it. An API release from before the body form answers
  // 422 "token missing"; only then is the old query-string form used.
  unsubscribe: async (token: string) => {
    type R = { ok: boolean; message: string };
    try {
      return await request<R>("/v1/public/unsubscribe", { method: "POST", body: JSON.stringify({ token }) });
    } catch (err) {
      if (!(err instanceof ApiError) || err.status !== 422 || !tokenMissingInQuery(err.detail)) throw err;
      return request<R>(`/v1/public/unsubscribe${qs({ token })}`, { method: "POST" });
    }
  },
  publicLayerStatuses: (slug: string) =>
    request<{ items: LayerStatusItem[] }>(`/v1/public/platforms/${seg(slug)}/layers`),
  publicLayer: (slug: string, layer: string) =>
    request<LayerResponse>(`/v1/public/platforms/${seg(slug)}/layers/${seg(layer)}`),
  // only a path of the API itself is ever appended to the API origin
  mediaUrl: (path: string) => {
    const p = safeApiPath(path);
    return p ? `${API_BASE}${p}` : "";
  },
  // A photo the public address no longer serves (rejected report, dismissed
  // case, unpublished platform) is fetched with the staff token; an <img>
  // cannot send that header, so the caller shows the returned image data.
  staffPhoto: (path: string) => requestImage(path),

  // ── platforms ──
  listPlatforms: (params: { status?: string } = {}) =>
    request<{ items: PlatformItem[]; total: number }>(`/v1/platforms${qs(params)}`),
  getPlatform: (id: string) => request<PlatformDetail>(`/v1/platforms/${seg(id)}`),
  platformOptions: () => request<PlatformOptions>("/v1/platforms/options"),
  previewPlatform: (body: { name: string; hazards?: string[] | null; custom_hazards?: string[]; county?: string | null; towns?: string[] }) =>
    request<PlatformPreview>("/v1/platforms/preview", { method: "POST", body: JSON.stringify(body) }),
  createPlatform: (draft: PlatformDraft) => request<PlatformDetail>("/v1/platforms", { method: "POST", body: JSON.stringify(draft) }),
  setPlatformStatus: (id: string, status: string) =>
    request<PlatformDetail>(`/v1/platforms/${seg(id)}/status`, { method: "POST", body: JSON.stringify({ status }) }),
  deletePlatform: (id: string) => request<{ deleted: boolean; slug: string }>(`/v1/platforms/${seg(id)}`, { method: "DELETE" }),
  updatePlatform: (id: string, body: { name?: string; cluster_policy?: Record<string, number | boolean> }) =>
    request<PlatformDetail>(`/v1/platforms/${seg(id)}`, { method: "PATCH", body: JSON.stringify(body) }),
  consoleOverview: (id: string) => request<ConsoleOverview>(`/v1/platforms/${seg(id)}/overview`),
  consoleMap: (id: string, params: { since_hours?: number; include_reports?: boolean } = {}) =>
    request<MapFeatureCollection>(`/v1/platforms/${seg(id)}/map${qs(params)}`),
  consoleCases: (id: string, params: CaseQuery = {}) => request<{ items: CaseItem[]; total: number }>(`/v1/platforms/${seg(id)}/cases${qs(params)}`),
  consoleReports: (id: string, params: { category?: string; town?: string; status?: string; unlocated?: boolean; limit?: number } = {}) =>
    request<{ items: ReportInternal[]; total: number }>(`/v1/platforms/${seg(id)}/reports${qs(params)}`),
  consoleClusters: (id: string, params: { status?: string } = {}) =>
    request<{ items: ClusterRow[]; total: number }>(`/v1/platforms/${seg(id)}/clusters${qs(params)}`),
  promoteCluster: (id: string, clusterId: string) =>
    request<CaseItem>(`/v1/platforms/${seg(id)}/clusters/${seg(clusterId)}/promote`, { method: "POST" }),
  consoleLayerStatuses: (id: string) => request<{ items: LayerStatusItem[] }>(`/v1/platforms/${seg(id)}/layers`),
  consoleLayer: (id: string, layer: string) => request<LayerResponse>(`/v1/platforms/${seg(id)}/layers/${seg(layer)}`),
  audit: (id: string, limit = 200) => request<{ items: AuditEvent[] }>(`/v1/platforms/${seg(id)}/audit${qs({ limit })}`),
  lineStatus: (id: string) => request<LineStatus>(`/v1/platforms/${seg(id)}/line`),
  lineRegenerateCode: (id: string) => request<LineStatus>(`/v1/platforms/${seg(id)}/line/code`, { method: "POST" }),
  lineBind: (id: string, group_id: string) => request<LineStatus>(`/v1/platforms/${seg(id)}/line`, { method: "PUT", body: JSON.stringify({ group_id }) }),
  lineUnbind: (id: string) => request<LineStatus>(`/v1/platforms/${seg(id)}/line`, { method: "DELETE" }),
  lineUnbindUser: (id: string, key: string) => request<LineStatus>(`/v1/platforms/${seg(id)}/line/users/${seg(key)}`, { method: "DELETE" }),
  lineTest: (id: string) => request<{ result: string; detail?: string | null; sent?: number; total?: number }>(`/v1/platforms/${seg(id)}/line/test`, { method: "POST" }),
  notifications: (id: string, limit = 50) => request<{ items: NotificationLogItem[] }>(`/v1/platforms/${seg(id)}/notifications${qs({ limit })}`),

  // ── cases ──
  getCase: (caseId: string) => request<CaseDetail>(`/v1/cases/${seg(caseId)}`),
  mergeCase: (caseId: string, targetId: string) =>
    request<CaseActionResponse>("/v1/cases/" + seg(caseId) + "/merge", { method: "POST", body: JSON.stringify({ target_id: targetId }) }),
  reviewCase: (caseId: string, body: { decision: ReviewDecision; note?: string; emic_case_no?: string; emic_status?: string; assigned_unit?: string }) =>
    request<CaseActionResponse>(`/v1/cases/${seg(caseId)}/review`, { method: "POST", body: JSON.stringify(body) }),
  reopenCase: (caseId: string, reason: string) =>
    request<CaseActionResponse>(`/v1/cases/${seg(caseId)}/reopen`, { method: "POST", body: JSON.stringify({ reason }) }),
  updateEmic: (caseId: string, body: { emic_case_no?: string; emic_status?: string; assigned_unit?: string; note?: string; status?: "emic_processing" | "closed" }) =>
    request<CaseActionResponse>(`/v1/cases/${seg(caseId)}/emic`, { method: "POST", body: JSON.stringify(body) }),
  confirmCommunity: (caseId: string, body: { approve: boolean; note?: string }) =>
    request<CaseActionResponse>(`/v1/cases/${seg(caseId)}/community/confirm`, { method: "POST", body: JSON.stringify(body) }),
  transitionCase: (caseId: string, body: { status: CaseStatus; note?: string; public?: boolean }) =>
    request<CaseActionResponse>(`/v1/cases/${seg(caseId)}/transition`, { method: "POST", body: JSON.stringify(body) }),
  addCaseUpdate: (caseId: string, body: { note: string; public: boolean }) =>
    request<CaseActionResponse>(`/v1/cases/${seg(caseId)}/updates`, { method: "POST", body: JSON.stringify(body) }),
  uploadCasePhoto: (caseId: string, file: File, kind: "before" | "scene" | "after", caption?: string) => {
    const form = new FormData();
    form.append("file", file);
    form.append("kind", kind);
    if (caption) form.append("caption", caption);
    return request<PhotoItem>(`/v1/cases/${seg(caseId)}/photos`, { method: "POST", body: form, rawBody: true });
  },
  // permanent: the file and its record are deleted, the removal is audited
  removePhoto: (photoId: string) => request<void>(`/v1/photos/${seg(photoId)}`, { method: "DELETE" }),
  // the reason travels in the body, not in the address (access logs)
  getReport: (reportId: string) => request<{ report: ReportInternal; photos: PhotoItem[] }>(`/v1/reports/${seg(reportId)}`),
  locateReport: (reportId: string, lat: number, lon: number) =>
    request<ReportInternal>(`/v1/reports/${seg(reportId)}/locate`, { method: "POST", body: JSON.stringify({ lat, lon }) }),
  rejectReport: (reportId: string, note?: string) =>
    request<ReportInternal>(`/v1/reports/${seg(reportId)}/reject`, { method: "POST", body: JSON.stringify({ note: note || null }) }),

  // ── registry ──
  listModules: (params: { hazard?: string; domain?: string; module_type?: string } = {}) =>
    request<{ items: ModuleSpecItem[]; total: number }>(`/v1/modules${qs(params)}`),
  listDomains: () => request<{ items: DomainItem[] }>("/v1/modules/domains"),
  listConnectors: () => request<{ items: ConnectorStatusItem[] }>("/v1/connectors"),

  // ── demo ──
  prunePlatforms: (keep = 0) => request<{ removed: string[]; count: number }>(`/v1/platforms/prune${qs({ keep })}`, { method: "POST" }),
  seedPlatformDemo: (id: string, replace = false) => request<{ seeded: boolean; cases: number; reports: number; translated: boolean }>(`/v1/platforms/${seg(id)}/demo${qs({ replace })}`, { method: "POST" }),
  seedDemo: (force = false) => request<Record<string, any>>(`/v1/demo/nantou${qs({ force })}`, { method: "POST" }),
};
