"use strict";

// Regression tests for lib/safeUrl.ts: the one place that checks values which
// end up in a link, an image address, an API path or an HTML string.
// Run with: npm test   (node --test, no dependencies)

const assert = require("node:assert/strict");
const { test } = require("node:test");
const { lib } = require("./ts-loader.cjs");

const { esc, pick, safeHttpUrl, safeImageUrl, safeApiPath, telHref, routeSlug, routeId, seg, portalHref, consoleHref } = lib("safeUrl.ts");

test("esc() neutralises every character that can leave a text or attribute context", () => {
  assert.equal(esc(`<img src=x onerror="a('b')">&\``), "&lt;img src=x onerror=&quot;a(&#39;b&#39;)&quot;&gt;&amp;&#96;");
  assert.equal(esc(null), "");
  assert.equal(esc(undefined), "");
  assert.equal(esc(0), "0");
  assert.equal(esc("仁愛鄉 1,234 人"), "仁愛鄉 1,234 人");
  // no character that could close an attribute written with either quote survives
  assert.doesNotMatch(esc(`' " < > \` &`), /['"<>`]|&(?!amp;|lt;|gt;|quot;|#39;|#96;)/);
});

test("pick() answers only for a table's own keys", () => {
  const table = { road_blocked: "道路中斷" };
  assert.equal(pick(table, "road_blocked"), "道路中斷");
  for (const key of ["constructor", "__proto__", "toString", "hasOwnProperty", "", null, undefined, 7, {}]) {
    assert.equal(pick(table, key), undefined, String(key));
  }
});

const BAD_URLS = [
  "javascript:alert(1)",
  "JAVASCRIPT:alert(1)",
  " javascript:alert(1)",
  "java\tscript:alert(1)",
  "data:text/html,<script>alert(1)</script>",
  "vbscript:x",
  "file:///etc/passwd",
  "blob:https://aidflow.tw/1",
  "ftp://example.gov.tw/x",
  "//evil.example/x",
  "/relative/path",
  "relative",
  "https://",
  "https:///x",
  "https:/evil.example",
  "https:evil.example",
  "https://user:pw@example.gov.tw/x",
  "https://user@example.gov.tw/x",
  "https://exa mple.gov.tw/x",
  "https://example.gov.tw/x y",
  "https://example.gov.tw/\"onmouseover=\"alert(1)",
  "https://example.gov.tw/'onmouseover='alert(1)",
  "https://example.gov.tw/<script>",
  "https://example.gov.tw\\@evil.example/",
  "https://example.gov.tw/x\ny",
  "https://example.gov.tw/x\ty",
  `https://example.gov.tw/${"a".repeat(3000)}`,
  "",
  null,
  undefined,
  42,
  {},
  ["https://example.gov.tw/"],
];

test("safeHttpUrl() keeps plain http(s) addresses and nothing else", () => {
  for (const bad of BAD_URLS) assert.equal(safeHttpUrl(bad), "", `value ${JSON.stringify(bad)}`);
  assert.equal(safeHttpUrl("https://cctv.thb.gov.tw/T14A-50K+800?a=1&b=2#x"), "https://cctv.thb.gov.tw/T14A-50K+800?a=1&b=2#x");
  assert.equal(safeHttpUrl("  https://tdx.transportdata.tw/  "), "https://tdx.transportdata.tw/");
  assert.equal(safeHttpUrl("HTTPS://Example.GOV.tw/Path"), "https://example.gov.tw/Path");
  assert.equal(safeHttpUrl("http://data.example.gov.tw:8080/stream"), "http://data.example.gov.tw:8080/stream");
});

test("safeImageUrl() additionally refuses plain http", () => {
  for (const bad of [...BAD_URLS, "http://cctv.thb.gov.tw/snapshot.jpg"]) assert.equal(safeImageUrl(bad), "", `value ${JSON.stringify(bad)}`);
  assert.equal(safeImageUrl("https://cctv.thb.gov.tw/snapshot.jpg?t=1"), "https://cctv.thb.gov.tw/snapshot.jpg?t=1");
  assert.equal(safeImageUrl("https://profile.line-scdn.net/0hAbC"), "https://profile.line-scdn.net/0hAbC");
});

test("safeApiPath() accepts a path of the API and refuses what would name another host or climb out", () => {
  for (const ok of ["/v1/public/media/3f2b6c1e-0d6f-4c56-9c7b-0d1a6f1f2a10", "/v1/public/radar/frame.png?t=202611302210"]) assert.equal(safeApiPath(ok), ok);
  for (const bad of ["@evil.example/x", "//evil.example/x", "/\\evil.example", "\\\\evil.example", ".evil.example", "https://evil.example/x", "v1/public/media/x", "/v1/../../admin", "/v1/./x", "/v1/public/media/..", "/v1/x y", "/v1/x\n", "/", "", null, undefined, 5]) {
    assert.equal(safeApiPath(bad), "", `value ${JSON.stringify(bad)}`);
  }
  // appended to the API origin, an accepted path can never change the host
  for (const ok of ["/v1/public/media/x", "/v1/public/radar/a.png?x=//evil.example"]) {
    assert.equal(new URL(`https://api.aidflow.tw${safeApiPath(ok)}`).host, "api.aidflow.tw");
  }
});

test("telHref() keeps dial characters only", () => {
  assert.equal(telHref("049-222-0119"), "tel:0492220119");
  assert.equal(telHref("+886 49 222 0119 #12"), "tel:+886492220119#12");
  assert.equal(telHref("119"), "tel:119");
  assert.equal(telHref("javascript:alert(1)"), "tel:1");
  assert.equal(telHref("洽鄉公所"), "");
  assert.equal(telHref(null), "");
});

test("routeSlug() decodes the route parameter once and accepts only slug characters", () => {
  assert.equal(routeSlug("nantou-typhoon-2026"), "nantou-typhoon-2026");
  assert.equal(routeSlug("Demo_1"), "Demo_1");
  // a Chinese slug arrives percent-encoded from the router and is decoded exactly once
  assert.equal(routeSlug("%E5%8D%97%E6%8A%95-x"), "南投-x");
  assert.equal(routeSlug("南投-x"), "南投-x");
  assert.equal(routeSlug(encodeURIComponent("花蓮縣-地震-1a2b3c4d")), "花蓮縣-地震-1a2b3c4d");
  for (const bad of ["", "a/b", "a%2Fb", "..", "%2e%2e", "..%2F..%2Fhealth", "a b", "a%20b", "a?b", "a%3Fb=1", "a#b", "a\\b", "a%5Cb", "<script>", "%3Cscript%3E", "a'b", "a\"b", "a.b", "a%00b", "%", "%E5%8D", "%25E5%258D%2597", "x".repeat(201), null, undefined, 3, ["a"]]) {
    assert.equal(routeSlug(bad), "", `value ${JSON.stringify(bad)}`);
  }
});

test("routeId() accepts a UUID and nothing else", () => {
  assert.equal(routeId("3F2B6C1E-0D6F-4C56-9C7B-0D1A6F1F2A10"), "3f2b6c1e-0d6f-4c56-9c7b-0d1a6f1f2a10");
  for (const bad of ["", "1", "3f2b6c1e0d6f4c569c7b0d1a6f1f2a10", "3f2b6c1e-0d6f-4c56-9c7b-0d1a6f1f2a1", "3f2b6c1e-0d6f-4c56-9c7b-0d1a6f1f2a10/x", "..%2F..%2F..%2F..%2Fhealth%3Fx=", "../../health", "%2e%2e", "g f2b6c1e-0d6f-4c56-9c7b-0d1a6f1f2a10", null, undefined, {}]) {
    assert.equal(routeId(bad), "", `value ${JSON.stringify(bad)}`);
  }
});

test("seg() yields exactly one path segment whatever the value", () => {
  const cases = ["a/b", "../../health?x=", "..", ".", "", "a?b#c", "a\\b", "南投-x", "a b", "%2e%2e", null, undefined, "x;y=1", "a&b"];
  for (const value of cases) {
    const out = seg(value);
    assert.match(out, /^[A-Za-z0-9\-_.!~*'()%]+$/, `value ${JSON.stringify(value)} -> ${out}`);
    const url = new URL(`https://api.aidflow.tw/v1/platforms/${out}/cases`);
    assert.deepEqual(url.pathname.split("/").length, 5, `value ${JSON.stringify(value)} changes the path shape: ${url.pathname}`);
    assert.ok(url.pathname.startsWith("/v1/platforms/") && url.pathname.endsWith("/cases"), url.pathname);
    assert.equal(url.search, "");
    assert.equal(url.hash, "");
  }
  assert.equal(seg("南投-x"), "%E5%8D%97%E6%8A%95-x");
  assert.equal(seg(".."), "_");
});

test("portalHref() / consoleHref() always stay under their prefix", () => {
  assert.equal(portalHref("demo"), "/p/demo");
  assert.equal(portalHref("demo", "cases", "0f8fad5b-d9cb-469f-a165-70867728950e"), "/p/demo/cases/0f8fad5b-d9cb-469f-a165-70867728950e");
  assert.equal(portalHref("南投-x", "report"), "/p/%E5%8D%97%E6%8A%95-x/report");
  assert.equal(consoleHref("3f2b6c1e-0d6f-4c56-9c7b-0d1a6f1f2a10"), "/console/platforms/3f2b6c1e-0d6f-4c56-9c7b-0d1a6f1f2a10");
  assert.equal(consoleHref("p1", "c1"), "/console/platforms/p1/cases/c1");
  for (const hostile of ["//evil.example", "/\\evil.example", "..", "../../login", "javascript:alert(1)", "a/../../x", ""]) {
    for (const href of [portalHref(hostile), portalHref(hostile, "cases", hostile), consoleHref(hostile), consoleHref(hostile, hostile)]) {
      const url = new URL(href, "https://aidflow.tw/somewhere");
      assert.equal(url.origin, "https://aidflow.tw", href);
      assert.ok(url.pathname.startsWith("/p/") || url.pathname.startsWith("/console/platforms/"), `${hostile} -> ${url.pathname}`);
    }
  }
});
