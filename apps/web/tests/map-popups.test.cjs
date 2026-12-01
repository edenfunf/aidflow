"use strict";

// Regression tests for the map popup markup (lib/mapPopups.ts): every value
// that comes from a report or from open data is escaped, including the one
// field that used to be copied in raw (population: statistic_month) and the
// single quote.
// Run with: npm test   (node --test, no dependencies)

const assert = require("node:assert/strict");
const { test } = require("node:test");
const { lib } = require("./ts-loader.cjs");

const { clusterPopup, reportPopup, officialPopup } = lib("mapPopups.ts");

const PAYLOAD = `"'><img src=x onerror=alert(1)><script>alert(2)</script>\``;

// the complete list of tags the builders are allowed to emit, as written in the source
const ALLOWED_TAGS = [
  /^<div style="[a-z0-9:;#%. -]+">$/,
  /^<\/div>$/,
  /^<b style="color:#[0-9a-f]{6}">$/,
  /^<\/b>$/,
  /^<img src="https:\/\/[^"<>']+" alt="" style="[a-z0-9:;#%. -]+" loading="lazy"\/>$/,
  /^<a href="https?:\/\/[^"<>']+" target="_blank" rel="noopener noreferrer" style="color:#2e5aac">$/,
  /^<\/a>$/,
];

function assertInert(html, label) {
  for (const tag of html.match(/<[^>]*>/g) || []) {
    assert.ok(ALLOWED_TAGS.some((re) => re.test(tag)), `${label}: unexpected tag ${tag}`);
  }
  // nothing of the payload survives as markup or as an attribute break
  assert.ok(!html.includes("<script"), `${label}: script element`);
  assert.ok(!html.includes("<img src=x"), `${label}: injected element`);
  assert.ok(!html.includes("'"), `${label}: raw single quote`);
  assert.ok(!html.includes("`"), `${label}: raw backtick`);
  // every double quote left belongs to an attribute of an allowed tag
  const outsideTags = html.replace(/<[^>]*>/g, "");
  assert.ok(!outsideTags.includes('"'), `${label}: raw double quote in text`);
  assert.ok(!/[<>]/.test(outsideTags), `${label}: stray angle bracket`);
}

/** An object that answers PAYLOAD for every property that is read from it. */
function hostileProps(fixed = {}) {
  return new Proxy(fixed, {
    get(target, key) {
      if (typeof key !== "string") return undefined;
      return key in target ? target[key] : PAYLOAD;
    },
  });
}

const LAYERS = ["shelter", "fire_station", "water", "rainfall", "official_alert", "debris_flow", "landslide_zone", "reservoir", "population", "road_traffic", "power_outage", "unknown_layer", PAYLOAD];

test("report and cluster popups escape every field", () => {
  assertInert(reportPopup(hostileProps()), "report");
  assertInert(clusterPopup(hostileProps()), "cluster");
  const html = reportPopup({ category: "road_blocked", description: "<b>路樹倒塌</b> & 'x'", town: "仁愛鄉", created_at: "2026-11-30T10:00:00+08:00", photo_count: 2 });
  assert.ok(html.includes("道路中斷"));
  assert.ok(html.includes("&lt;b&gt;路樹倒塌&lt;/b&gt; &amp; &#39;x&#39;"));
});

test("official-layer popups escape every field, for every layer and every variant", () => {
  for (const layer of LAYERS) {
    const variants = [
      {},
      { kind: "cctv" },
      { kind: "impact" },
      { alert: "red" },
      { alert: "yellow" },
      { status: "releasing" },
      { status: "high" },
      { items: [hostileProps(), hostileProps()], hazards: [PAYLOAD, PAYLOAD] },
      { items: JSON.stringify([{ when: PAYLOAD, area: PAYLOAD, work: PAYLOAD }]), hazards: JSON.stringify([PAYLOAD]) },
      { items: PAYLOAD, hazards: PAYLOAD },
    ];
    for (const fixed of variants) {
      assertInert(officialPopup({ layer, properties: hostileProps(fixed) }), `${layer} ${JSON.stringify(Object.keys(fixed))}`);
    }
  }
});

test("population: the statistics month is escaped (it used to be copied in raw)", () => {
  const html = officialPopup({ layer: "population", properties: { name: "仁愛鄉", population: 15234, share: 0.0312, male: 8000, female: 7234, villages: 16, statistic_month: `<img src=x onerror=alert(1)>` } });
  assert.ok(!html.includes("<img"), html);
  assert.ok(html.includes("&lt;im"));
  const normal = officialPopup({ layer: "population", properties: { name: "仁愛鄉", population: 15234, share: 0.0312, male: 8000, female: 7234, villages: 16, indigenous_mountain: 12000, indigenous_share: 0.7877, statistic_month: "11510" } });
  assert.ok(normal.includes("人口 15,234 人（全縣 3.1%）"), normal);
  assert.ok(normal.includes("男 8,000 · 女 7,234 · 16 村里"));
  assert.ok(normal.includes("山地原住民 12,000 人（78.8%）"));
  assert.ok(normal.includes("戶政司 民國 115 年 10 月"));
  // a value that is not a number never reaches the markup as text
  const odd = officialPopup({ layer: "population", properties: { population: "<b>1</b>", share: "x", male: {}, female: [], statistic_month: 11510 } });
  assertInert(odd, "population odd values");
  assert.ok(odd.includes("人口 — 人（全縣 —%）"));
});

test("CCTV: only an https image and an http(s) stream address are emitted", () => {
  const good = officialPopup({ layer: "road_traffic", properties: { kind: "cctv", name: "台14線 50K", road: "台14線", mile: "50K+800", authority: "highway", image_url: "https://cctv.thb.gov.tw/snap.jpg?a=1&b=2", stream_url: "https://cctv.thb.gov.tw/live?a=1&b=2" } });
  assert.ok(good.includes('<img src="https://cctv.thb.gov.tw/snap.jpg?a=1&amp;b=2" alt=""'), good);
  assert.ok(good.includes('<a href="https://cctv.thb.gov.tw/live?a=1&amp;b=2" target="_blank" rel="noopener noreferrer"'), good);
  assertInert(good, "cctv good");
  for (const bad of ["javascript:alert(1)", "data:image/svg+xml,<svg onload=alert(1)>", "//evil.example/x.jpg", `https://x.gov.tw/" onerror="alert(1)`, "https://user:pw@x.gov.tw/a.jpg", "http://cctv.thb.gov.tw/snap.jpg"]) {
    const html = officialPopup({ layer: "road_traffic", properties: { kind: "cctv", name: "cam", image_url: bad, stream_url: bad.startsWith("http://") ? "ftp://x" : bad } });
    assert.ok(!html.includes("<img"), `${bad}: ${html}`);
    assert.ok(!html.includes("<a "), `${bad}: ${html}`);
    assert.ok(html.includes("無靜態影像"));
    assertInert(html, `cctv ${bad}`);
  }
  // a plain-http stream link is still a link (the page it opens is the provider's)
  const http = officialPopup({ layer: "road_traffic", properties: { kind: "cctv", name: "cam", stream_url: "http://cctv.example.gov.tw/live" } });
  assert.ok(http.includes('<a href="http://cctv.example.gov.tw/live"'));
});

test("labels come from the tables' own keys only", () => {
  for (const key of ["constructor", "__proto__", "toString"]) {
    const html = reportPopup({ category: key });
    assert.ok(html.includes(`>${key}</div>`), html);
    assert.ok(!html.includes("function"), html);
    const off = officialPopup({ layer: key, properties: { name: "x" } });
    assert.ok(!off.includes("function"), off);
  }
});
