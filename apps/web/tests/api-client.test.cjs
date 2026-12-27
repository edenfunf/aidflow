"use strict";

// Regression tests for the API client (lib/api.ts): what it puts into request
// paths, where the unsubscribe token travels, which origin it talks to.
// Run with: npm test   (node --test, no dependencies)

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { beforeEach, test } = require("node:test");
const { ROOT, lib } = require("./ts-loader.cjs");

// a browser-like environment: the page is https://aidflow.tw, no fixed API origin
delete process.env.NEXT_PUBLIC_API_BASE_URL;
const store = new Map();
globalThis.window = {
  location: { protocol: "https:", hostname: "aidflow.tw", pathname: "/console", search: "", origin: "https://aidflow.tw", assign: () => undefined },
  sessionStorage: { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)), removeItem: (k) => store.delete(k) },
};

let calls = [];
let respond = () => ({ status: 200, body: {} });
globalThis.fetch = async (url, init = {}) => {
  calls.push({ url: String(url), method: init.method || "GET", body: init.body, headers: init.headers || {} });
  const { status, body, raw } = respond(String(url), init);
  if (raw) return raw;
  return new Response(status === 204 ? null : JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
};

const { api, API_BASE, ApiError, isSafeApiPath, setToken } = lib("api.ts");

beforeEach(() => {
  calls = [];
  respond = () => ({ status: 200, body: {} });
  setToken("");
});

const ID = "3f2b6c1e-0d6f-4c56-9c7b-0d1a6f1f2a10";
const HOSTILE = ["../../health?x=", "..", ".", "a/b", "a\\b", "a?b=1", "a#b", "%2e%2e%2fadmin", "..%2F..%2Fv1%2Fusers", "a b", "", "x/../../../v1/admin/audit"];

/** Every client call that takes an id / slug / key, with the number of path segments it must produce. */
const WITH_PATH_VALUES = [
  ["publicPlatform", (v) => api.publicPlatform(v), "/v1/public/platforms/*"],
  ["situation", (v) => api.situation(v), "/v1/public/platforms/*/situation"],
  ["publicMap", (v) => api.publicMap(v, { since_hours: 24 }), "/v1/public/platforms/*/map"],
  ["publicCases", (v) => api.publicCases(v, { limit: 5 }), "/v1/public/platforms/*/cases"],
  ["publicCase slug", (v) => api.publicCase(v, ID), "/v1/public/platforms/*/cases/*"],
  ["publicCase id", (v) => api.publicCase("demo", v), "/v1/public/platforms/*/cases/*"],
  ["submitReport", (v) => api.submitReport(v, {}), "/v1/public/platforms/*/reports"],
  ["uploadReportPhoto", (v) => api.uploadReportPhoto(v, new Blob(["x"])), "/v1/public/reports/*/photos"],
  ["submitCommunityReport", (v) => api.submitCommunityReport("demo", v, { files: [] }), "/v1/public/platforms/*/cases/*/community-report"],
  ["publicLayerStatuses", (v) => api.publicLayerStatuses(v), "/v1/public/platforms/*/layers"],
  ["publicLayer", (v) => api.publicLayer("demo", v), "/v1/public/platforms/*/layers/*"],
  ["removePhoto", (v) => api.removePhoto(v), "/v1/photos/*"],
  ["updateUser", (v) => api.updateUser(v, { active: true }), "/v1/users/*"],
  ["getPlatform", (v) => api.getPlatform(v), "/v1/platforms/*"],
  ["setPlatformStatus", (v) => api.setPlatformStatus(v, "published"), "/v1/platforms/*/status"],
  ["deletePlatform", (v) => api.deletePlatform(v), "/v1/platforms/*"],
  ["updatePlatform", (v) => api.updatePlatform(v, {}), "/v1/platforms/*"],
  ["consoleOverview", (v) => api.consoleOverview(v), "/v1/platforms/*/overview"],
  ["consoleMap", (v) => api.consoleMap(v), "/v1/platforms/*/map"],
  ["consoleCases", (v) => api.consoleCases(v), "/v1/platforms/*/cases"],
  ["consoleReports", (v) => api.consoleReports(v), "/v1/platforms/*/reports"],
  ["consoleClusters", (v) => api.consoleClusters(v), "/v1/platforms/*/clusters"],
  ["promoteCluster", (v) => api.promoteCluster(ID, v), "/v1/platforms/*/clusters/*/promote"],
  ["consoleLayerStatuses", (v) => api.consoleLayerStatuses(v), "/v1/platforms/*/layers"],
  ["consoleLayer", (v) => api.consoleLayer(ID, v), "/v1/platforms/*/layers/*"],
  ["audit", (v) => api.audit(v), "/v1/platforms/*/audit"],
  ["lineStatus", (v) => api.lineStatus(v), "/v1/platforms/*/line"],
  ["lineRegenerateCode", (v) => api.lineRegenerateCode(v), "/v1/platforms/*/line/code"],
  ["lineBind", (v) => api.lineBind(v, "C1"), "/v1/platforms/*/line"],
  ["lineUnbind", (v) => api.lineUnbind(v), "/v1/platforms/*/line"],
  ["lineUnbindUser", (v) => api.lineUnbindUser(ID, v), "/v1/platforms/*/line/users/*"],
  ["lineTest", (v) => api.lineTest(v), "/v1/platforms/*/line/test"],
  ["notifications", (v) => api.notifications(v), "/v1/platforms/*/notifications"],
  ["getCase", (v) => api.getCase(v), "/v1/cases/*"],
  ["reviewCase", (v) => api.reviewCase(v, { decision: "dismiss" }), "/v1/cases/*/review"],
  ["reopenCase", (v) => api.reopenCase(v, "x"), "/v1/cases/*/reopen"],
  ["updateEmic", (v) => api.updateEmic(v, {}), "/v1/cases/*/emic"],
  ["confirmCommunity", (v) => api.confirmCommunity(v, { approve: true }), "/v1/cases/*/community/confirm"],
  ["transitionCase", (v) => api.transitionCase(v, { status: "closed" }), "/v1/cases/*/transition"],
  ["addCaseUpdate", (v) => api.addCaseUpdate(v, { note: "x", public: false }), "/v1/cases/*/updates"],
  ["uploadCasePhoto", (v) => api.uploadCasePhoto(v, new Blob(["x"]), "after"), "/v1/cases/*/photos"],
  ["rejectReport", (v) => api.rejectReport(v, "x"), "/v1/reports/*/reject"],
  ["seedPlatformDemo", (v) => api.seedPlatformDemo(v), "/v1/platforms/*/demo"],
];

function shapeMatches(pathname, shape) {
  const got = pathname.split("/");
  const want = shape.split("/");
  return got.length === want.length && want.every((part, i) => (part === "*" ? got[i].length > 0 && got[i] !== "." && got[i] !== ".." : part === got[i]));
}

test("the API origin follows the page: https://api.<host>, with no fixed http address in the source", () => {
  assert.equal(API_BASE, "https://api.aidflow.tw");
  // the only "http://" allowed in the app's source is the SVG namespace identifier (not an address that is ever fetched)
  const offenders = [];
  const walk = (dir) => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) walk(full);
      else if (/\.(ts|tsx|js|jsx|css)$/.test(entry.name)) {
        fs.readFileSync(full, "utf8").split("\n").forEach((line, i) => {
          if (line.replace(/http:\/\/www\.w3\.org\/2000\/svg/g, "").includes("http://")) offenders.push(`${path.relative(ROOT, full)}:${i + 1}`);
        });
      }
    }
  };
  for (const dir of ["app", "components", "lib"]) walk(path.join(ROOT, dir));
  assert.deepEqual(offenders, []);
});

test("a hostile id, slug or key can never change the path that is requested", async () => {
  for (const [name, call, shape] of WITH_PATH_VALUES) {
    for (const value of HOSTILE) {
      calls = [];
      await call(value).catch(() => undefined);
      // either nothing was sent, or exactly the intended endpoint was addressed
      for (const sent of calls) {
        const url = new URL(sent.url);
        assert.equal(url.origin, "https://api.aidflow.tw", `${name} ${JSON.stringify(value)}`);
        assert.ok(shapeMatches(url.pathname, shape), `${name} ${JSON.stringify(value)} -> ${url.pathname} (expected ${shape})`);
        assert.ok(!/%2e%2e|%2f|%5c/i.test(url.pathname), `${name} ${JSON.stringify(value)} -> ${url.pathname}`);
      }
    }
  }
});

test("a well-formed id is sent unchanged and every listed call reaches the network", async () => {
  for (const [name, call, shape] of WITH_PATH_VALUES) {
    calls = [];
    await call(ID);
    assert.equal(calls.length, 1, name);
    const url = new URL(calls[0].url);
    assert.ok(shapeMatches(url.pathname, shape), `${name}: ${url.pathname}`);
    assert.ok(url.pathname.includes(ID), `${name}: ${url.pathname}`);
  }
});

test("a Chinese platform slug is percent-encoded exactly once", async () => {
  await api.publicPlatform("南投-x");
  await api.publicCase("南投-x", ID);
  await api.publicLayer("南投-x", "rainfall");
  assert.equal(calls[0].url, "https://api.aidflow.tw/v1/public/platforms/%E5%8D%97%E6%8A%95-x");
  assert.equal(calls[1].url, `https://api.aidflow.tw/v1/public/platforms/%E5%8D%97%E6%8A%95-x/cases/${ID}`);
  assert.equal(calls[2].url, "https://api.aidflow.tw/v1/public/platforms/%E5%8D%97%E6%8A%95-x/layers/rainfall");
  for (const c of calls) assert.ok(!c.url.includes("%25"), c.url);
});

test("isSafeApiPath() is the gate in front of fetch", () => {
  for (const ok of ["/v1/health", "/v1/platforms/abc/cases?limit=5&status=a%2Fb", "/v1/public/platforms/%E5%8D%97%E6%8A%95-x", "/v1/platforms/_/line/users/U0123"]) assert.equal(isSafeApiPath(ok), true, ok);
  for (const bad of ["/v1/cases/../users", "/v1/cases/./x", "/v1/cases/..", "/v1/cases/%2e%2e/users", "/v1/cases/a%2Fb", "/v1/cases/a%5Cb", "/v1/cases/a\\b", "/v1/cases/a b", "/v1/cases/a\tb", "/v1//cases", "/v2/cases", "v1/cases", "//evil.example/v1/x", "https://evil.example/v1/x", "/v1/cases/x#y", "/v1/cases/%00", ""]) {
    assert.equal(isSafeApiPath(bad), false, bad);
  }
});

test("the staff token is sent to console endpoints only", async () => {
  setToken("tok-123");
  await api.getCase(ID);
  await api.publicPlatform("demo");
  assert.equal(calls[0].headers.Authorization, "Bearer tok-123");
  assert.equal(calls[1].headers.Authorization, undefined);
});

test("unsubscribe: the token travels in the request body, not in the address", async () => {
  respond = () => ({ status: 200, body: { ok: true, message: "已取消" } });
  const r = await api.unsubscribe("tok_ABCDEFGHIJKLMNOP");
  assert.equal(r.ok, true);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "https://api.aidflow.tw/v1/public/unsubscribe");
  assert.equal(calls[0].method, "POST");
  assert.deepEqual(JSON.parse(calls[0].body), { token: "tok_ABCDEFGHIJKLMNOP" });
  assert.equal(calls[0].headers["Content-Type"], "application/json");
});

test("unsubscribe: only an API without the body form gets the old query form, once", async () => {
  respond = (url) => (url.includes("?") ? { status: 200, body: { ok: true, message: "已取消" } } : { status: 422, body: { detail: [{ type: "missing", loc: ["query", "token"], msg: "Field required" }] } });
  const r = await api.unsubscribe("tok_ABCDEFGHIJKLMNOP");
  assert.equal(r.ok, true);
  assert.deepEqual(calls.map((c) => c.url), ["https://api.aidflow.tw/v1/public/unsubscribe", "https://api.aidflow.tw/v1/public/unsubscribe?token=tok_ABCDEFGHIJKLMNOP"]);

  // any other failure is final: no second request that would put the token into a URL
  for (const failure of [{ status: 404, body: { detail: "連結無效或已取消" } }, { status: 429, body: { detail: "請稍後再試" } }, { status: 422, body: { detail: [{ type: "string_too_short", loc: ["body", "token"] }] } }, { status: 500, body: { detail: "boom" } }]) {
    calls = [];
    respond = () => failure;
    await assert.rejects(api.unsubscribe("tok_ABCDEFGHIJKLMNOP"), (err) => err instanceof ApiError && err.status === failure.status);
    assert.equal(calls.length, 1, JSON.stringify(failure));
    assert.ok(!calls[0].url.includes("tok_"), calls[0].url);
  }
});

test("mediaUrl() only ever appends an API path to the API origin", () => {
  assert.equal(api.mediaUrl(`/v1/public/media/${ID}`), `https://api.aidflow.tw/v1/public/media/${ID}`);
  for (const bad of ["@evil.example/x.jpg", "//evil.example/x.jpg", ".evil.example/x.jpg", "https://evil.example/x.jpg", "/\\evil.example", "/v1/../../x", "", undefined, null]) {
    assert.equal(api.mediaUrl(bad), "", `value ${JSON.stringify(bad)}`);
  }
});

test("a report photo is uploaded with the token of the report it belongs to", async () => {
  await api.uploadReportPhoto(ID, new Blob(["x"]), "upl_0123456789abcdefghijklmnopqrstuvwxyzABCDEF");
  assert.equal(calls[0].url, `https://api.aidflow.tw/v1/public/reports/${ID}/photos`);
  assert.equal(calls[0].headers["X-Upload-Token"], "upl_0123456789abcdefghijklmnopqrstuvwxyzABCDEF");
  // multipart: the browser sets the content type (with its boundary) itself
  assert.equal(calls[0].headers["Content-Type"], undefined);
  assert.equal(calls[0].headers.Authorization, undefined);
});

test("staffPhoto() fetches a console photo with the staff token and accepts image data only", async () => {
  setToken("tok-123");
  respond = () => ({ raw: new Response(new Blob(["png-bytes"], { type: "image/png" }), { status: 200 }) });
  const blob = await api.staffPhoto(`/v1/photos/${ID}/file`);
  assert.equal(blob.type, "image/png");
  assert.equal(calls[0].url, `https://api.aidflow.tw/v1/photos/${ID}/file`);
  assert.equal(calls[0].headers.Authorization, "Bearer tok-123");

  // anything that is not an image is not handed on
  respond = () => ({ raw: new Response(new Blob(["<script>alert(1)</script>"], { type: "text/html" }), { status: 200 }) });
  await assert.rejects(api.staffPhoto(`/v1/photos/${ID}/file`), (err) => err instanceof ApiError && err.status === 415);
  respond = () => ({ raw: new Response(new Blob(["<svg onload=alert(1)>"], { type: "image/svg+xml" }), { status: 200 }) });
  await assert.rejects(api.staffPhoto(`/v1/photos/${ID}/file`), (err) => err instanceof ApiError && err.status === 415);

  // the token never goes to another host or to a path that is not a console path of the API
  for (const bad of ["https://evil.example/x.png", "//evil.example/x.png", "@evil.example/x.png", "/\\evil.example", "/v1/../x", "/v1/public/media/x", "/other/x", ""]) {
    calls = [];
    await assert.rejects(api.staffPhoto(bad), (err) => err instanceof ApiError && err.status === 400, bad);
    assert.equal(calls.length, 0, bad);
  }
});

test("rejectReport: the reason travels in the request body, not in the address", async () => {
  await api.rejectReport(ID, "承辦判定不可信");
  assert.equal(calls[0].url, `https://api.aidflow.tw/v1/reports/${ID}/reject`);
  assert.deepEqual(JSON.parse(calls[0].body), { note: "承辦判定不可信" });
});

/** Runs `fn` with the browser at `pathname` and returns the addresses it was sent to. */
async function visits(pathname, fn) {
  const loc = globalThis.window.location;
  const seen = [];
  const before = { pathname: loc.pathname, assign: loc.assign };
  Object.assign(loc, { pathname, assign: (u) => seen.push(u) });
  try {
    await fn();
  } finally {
    Object.assign(loc, before);
  }
  return seen;
}

const FORCED = { status: 403, body: { detail: { message: "請先變更密碼後再繼續使用", code: "password_change_required" } } };

test("403 password_change_required leads to the account page, once and only from the console", async () => {
  setToken("tok-123");
  respond = () => FORCED;
  const call = () => assert.rejects(api.getPlatform(ID), (err) => err instanceof ApiError && err.status === 403 && err.message === "請先變更密碼後再繼續使用");
  assert.deepEqual(await visits("/console/users", call), ["/console/account?force=1&next=%2Fconsole%2Fusers"]);
  // already there, or a public page: no redirect
  assert.deepEqual(await visits("/console/account", call), []);
  assert.deepEqual(await visits("/p/demo", call), []);
  // an ordinary 403 is shown where it happened
  respond = () => ({ status: 403, body: { detail: "您的角色沒有此操作的權限" } });
  assert.deepEqual(await visits("/console/users", () => assert.rejects(api.getPlatform(ID), /沒有此操作的權限/)), []);
});

test("a session the server ended says so on the login page; a first visit does not", async () => {
  respond = () => ({ status: 401, body: { detail: "登入已失效，請重新登入" } });
  setToken("tok-123");
  assert.deepEqual(await visits("/console/users", () => assert.rejects(api.getPlatform(ID))), ["/login?next=%2Fconsole%2Fusers&reason=expired"]);
  assert.deepEqual(await visits("/console/users", () => assert.rejects(api.getPlatform(ID))), ["/login?next=%2Fconsole%2Fusers"]);
});

test("every error shown to a user is Chinese, whatever the API answers", async () => {
  const cases = [
    [{ status: 413, body: { detail: "Request body too large." } }, /內容過大/],
    [{ status: 413, body: { detail: "照片需小於 8 MB" } }, /^照片需小於 8 MB$/],
    [{ status: 404, body: { detail: "Report not found" } }, /^找不到/],
    [{ status: 400, body: { detail: "Invalid parameter" } }, /格式不正確/],
    [{ status: 403, body: { detail: "DEMO_MODE is off" } }, /未開放/],
    [{ status: 429, body: {} }, /太頻繁/],
    [{ status: 422, body: { detail: { message: "This category is not enabled on this platform.", allowed: [] } } }, /格式不正確/],
    [{ status: 422, body: { detail: [{ type: "value_error", loc: ["body"], msg: "Value error, 輸入內容包含無法處理的字元" }] } }, /^輸入內容包含無法處理的字元。$/],
    [{ status: 422, body: { detail: [{ type: "value_error", loc: ["body", "lat"], msg: "Value error, boom" }] } }, /^緯度格式不正確。$/],
    [{ status: 422, body: { detail: [{ type: "extra_forbidden", loc: ["body", "configuration", "line_group_id"], msg: "Extra inputs are not permitted" }] } }, /系統不接受的欄位/],
    [{ status: 422, body: { detail: [{ type: "string_too_long", loc: ["body", "caption"], msg: "x", ctx: { max_length: 200 } }] } }, /^照片說明最多 200 個字元。$/],
    [{ status: 500, body: { detail: "Internal server error." } }, /^系統暫時無法處理/],
  ];
  for (const [answer, expected] of cases) {
    respond = () => answer;
    await assert.rejects(api.publicPlatform("demo"), (err) => err instanceof ApiError && err.status === answer.status && expected.test(err.message), JSON.stringify(answer));
  }
  // an HTML error page from the hosting edge
  respond = () => ({ raw: new Response("<html>Request Entity Too Large</html>", { status: 413, headers: { "content-type": "text/html" } }) });
  await assert.rejects(api.publicPlatform("demo"), /內容過大/);
  // an upload refused because the server is busy says what to do
  respond = () => ({ status: 503, body: { detail: "目前上傳的照片較多，請稍候再試一次" } });
  await assert.rejects(api.uploadCasePhoto(ID, new Blob(["x"]), "after"), /目前上傳的照片較多/);
});

test("only staff calls carry the session and no request follows redirects or sends cookies", async () => {
  setToken("staff-session");
  respond = (url, init) => {
    assert.equal(init.credentials, "omit");
    assert.equal(init.redirect, "error");
    return { status: 200, body: {} };
  };
  await api.login("officer", "test");
  await api.publicPlatform("demo");
  await api.consoleOverview(ID);
  assert.deepEqual(calls.map((c) => c.headers.Authorization), [undefined, undefined, "Bearer staff-session"]);
});

test("a dropped response body can retry a read but never a report", async () => {
  respond = () => ({ raw: { status: 200, ok: true, json: async () => { throw new TypeError("body interrupted"); } } });
  await assert.rejects(api.publicPlatform("demo"), ApiError);
  assert.equal(calls.length, 2);
  await assert.rejects(api.submitReport("demo", {}), ApiError);
  assert.equal(calls.length, 3);
});
