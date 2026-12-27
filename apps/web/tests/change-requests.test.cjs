"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { lib } = require("./ts-loader.cjs");
const { requestLocation } = lib("reportLocation.ts");
const { portalFilters } = lib("portalFilters.ts");

test("GPS requests a precise location once, falls back on denial or unsupported browsers", () => {
  const coords = { latitude: 23.9, longitude: 120.8, accuracy: 12 };
  const answers = [];
  const record = (c) => answers.push(c);
  let options;
  requestLocation({ getCurrentPosition(ok, fail, opts) { options = opts; ok({ coords }); fail(); } }, record);
  assert.equal(options.enableHighAccuracy, true);
  requestLocation({ getCurrentPosition(ok, fail) { fail(); } }, record);
  requestLocation(undefined, record);
  assert.deepEqual(answers, [coords, null, null]);
});

test("a manual point and a timeout each supersede late GPS fixes", async () => {
  let late;
  const pending = { getCurrentPosition(ok) { late = ok; } };
  const answers = [];
  const cancel = requestLocation(pending, (coords) => answers.push(coords));
  cancel();
  late({ coords: {} });
  assert.deepEqual(answers, []);
  await new Promise((resolve) => requestLocation(pending, (coords) => { answers.push(coords); resolve(); }, 1));
  late({ coords: {} });
  assert.deepEqual(answers, [null]);
});

test("category chips use actual cases, not layer totals, after filters and merges", () => {
  const row = (case_id, category, phase, layer = "incident_cases") =>
    ({ properties: { layer, category_layer: "flooding", case_id, category, phase } });
  const rows = [
    row("a", "heavy_rain", "active"), row("b", "flooding", "pending"),
    row("b", "heavy_rain", null, "citizen_reports")
  ];
  assert.deepEqual(portalFilters(rows, "all", { incident_cases: false }, []).features, [rows[2]]);
  assert.deepEqual(portalFilters(rows, "all", { citizen_reports: false }, []).features, rows.slice(0, 2));
  const all = portalFilters(rows, "all", {}, ["flooding"]);
  assert.deepEqual(all.categories, { heavy_rain: 1, flooding: 1 });
  assert.deepEqual(all.features, [rows[0]]);
  assert.deepEqual(portalFilters(rows, "pending", {}, []).features, rows.slice(1));
  assert.deepEqual(portalFilters(rows, "all", { flooding: false }, []).categories, {});
});

test("overlapping pins split on zoom and exact overlaps stay together", () => {
  const { pinGroups } = lib("pinGroups.ts");
  const points = [{ x: 51, y: 50 }, { x: 53, y: 51 }, { x: 51, y: 50 }, { x: 200, y: 52 }];
  assert.deepEqual(pinGroups(points, (p) => p).map((g) => g.length), [3, 1]);
  assert.deepEqual(pinGroups(points, (p) => ({ x: p.x * 40, y: p.y * 40 })).map((g) => g.length), [2, 1, 1]);
});

const { caseFilters, caseStage, filterSuffix, validHelperPhone } = lib("citizenCases.ts");
const event = { towns: ["埔里鎮"], report_categories: [{ key: "flooding" }] };

test("citizens can distinguish available help from submitted evidence", () => {
  assert.deepEqual(caseStage("all"), {});
  assert.deepEqual(caseStage("pending"), { phase: "pending" });
  assert.deepEqual(caseStage("community_submitted"), { status: "community_submitted" });
  assert.deepEqual(caseStage("community_open"), { status: "community_open" });
});

test("case detail preserves valid filters, sort and town when returning", () => {
  const values = { phase: "active", town: "埔里鎮", category: "flooding", severity: "critical", sort: "reports_desc" };
  const suffix = filterSuffix(caseFilters(new URLSearchParams(values), event));
  assert.deepEqual(caseFilters(new URLSearchParams(suffix), event), values);
});

test("reset removes default values and filters from a different event", () => {
  const q = new URLSearchParams("town=unknown&category=invalid&phase=private&sort=unknown&severity=unknown&token=test");
  assert.equal(filterSuffix(caseFilters(q, event)), "");
  assert.equal(filterSuffix(caseFilters(new URLSearchParams(), event)), "");
});

test("assistance form accepts local and international formats supported by the API", () => {
  for (const phone of ["049-1234567", "(02) 1234-5678", "0912345678", "+886 912 345 678"]) assert.equal(validHelperPhone(phone), true);
  for (const phone of ["123", "", "09123456789", "+886ABC123456", "0912345678#"]) assert.equal(validHelperPhone(phone), false);
});

const { groupChoices, steps, nextCaption, validatePhotos } = lib("citizenReport.ts");

test("the guided form keeps all and only the current event's categories", () => {
  const keys = ["other","fire","flooding","road_blocked","gas_leak","fallen_tree","power_outage","building_damage","earthquake","medical_need","heavy_rain"];
  const options = keys.map(key => ({key}));
  const { main, more, other } = groupChoices(options);
  assert.equal(main.length,6);
  assert.equal(other.key, "other");
  assert.deepEqual([...main, ...more, other].map(c => c.key).sort(), [...keys].sort());
  assert.deepEqual(groupChoices([{key:"power_outage"}]), {main:[{key:"power_outage"}],more:[],other:undefined});
  assert.deepEqual(options.map(c=>c.key), keys);
});

test("the photo step sends the report and the button always says so", () => {
  assert.equal(steps.length, 3);
  for (const present of [false,true]) {
    for (let i = 0; i < 2; i++) assert.doesNotMatch(nextCaption(i,present,present,present), /送出/);
    for (const same of [false,true]) assert.match(nextCaption(2,present,present,same), /送出/);
    assert.match(nextCaption(3,present,present,present), /確認送出/);
  }
  assert.match(nextCaption(2,true,true,true), /補充/);
  assert.match(nextCaption(1,false,false,false), /不填地點/);
  assert.match(nextCaption(2,false,false,false), /不加照片/);
  assert.match(nextCaption(3,true,true,true), /補充/);
});

test("photo selection explains failures without silently dropping extra photos", () => {
  const jpeg = { type:"image/jpeg", size:8*1024*1024 };
  assert.equal(validatePhotos([jpeg],1),"");
  assert.match(validatePhotos([jpeg,jpeg],1),/1 張/);
  assert.match(validatePhotos([{...jpeg,size:jpeg.size+1}],5),/8 MB/);
  assert.match(validatePhotos([{...jpeg,size:0}],5),/無法/);
  assert.match(validatePhotos([{...jpeg,type:"application/pdf"}],5),/無法/);
});

test("receipt distinguishes a typed landmark from no location", () => {
  const { receiptMessage } = lib("citizenReport.ts");
  const msg = "通報成功、系統已受理並將由專人檢視。未提供位置，將另行確認。";
  assert.equal(receiptMessage(msg," ",false),msg);
  assert.match(receiptMessage(msg,"國小",false), /已收到您填寫的地點/);
  assert.equal(receiptMessage("已併入現有案件。","國小",true),"已併入現有案件。");
});

test("public pin captions stay inside the viewport and separate adjacent labels", () => {
  const { pinLabelOffsets } = lib("pinGroups.ts");
  const pin = { x:170, y:180, width:38, height:61, labelWidth:128, labelHeight:26 };
  const duo = [pin, { ...pin, x:270, labelWidth:78 }];
  const copy = JSON.stringify(duo);
  const [a,b] = pinLabelOffsets(duo,390);
  assert.ok(b.y !== a.y || pin.x + a.x + 64 < 270 + b.x - 39);
  assert.equal(JSON.stringify(duo),copy);
  for (const x of [25,360]) {
    const placed = pinLabelOffsets([{ ...pin, x }],390)[0];
    assert.ok(x+placed.x >= 70 && x+placed.x <= 320);
  }
  assert.deepEqual(pinLabelOffsets([pin],390), [{x:0,y:0}]);
});

test("every overview tab has a count and the tabs add up to the total", () => {
  const { stageCounts, CASE_TABS } = lib("citizenCases.ts");
  const counts = stageCounts({ cases_total: 12, cases_pending: 3, cases_active: 4, cases_community: 2, cases_community_submitted: 1, cases_done: 3 });
  assert.deepEqual(Object.keys(counts).sort(), CASE_TABS.map(([value]) => value).sort());
  assert.equal(counts.community_open, 1);
  const { all, ...stages } = counts;
  assert.equal(Object.values(stages).reduce((a, b) => a + b, 0), all);
});

test("nearby similar cases stay together, by distance then time", () => {
  const { groupNearbyCases } = lib("caseGroups.ts");
  const at = (h) => new Date(Date.UTC(2026, 11, 24, h)).toISOString();
  const row = (id, extra) => ({ id, category: "flooding", severity: "medium", lat: 23.96, lon: 120.96, created_at: at(1), ...extra });
  const rows = [
    row("far", { lat: 23.98 }),
    row("lead", { severity: "high" }),
    row("other-kind", { category: "fire" }),
    row("300m", { lat: 23.9627 }),
    row("same-later", { created_at: at(9) }),
    row("same-soon", { created_at: at(2), category: "embankment_damage" }),
    row("two-days", { created_at: at(60) }),
  ];
  const copy = JSON.stringify(rows);
  const ids = groupNearbyCases(rows).map((g) => g.map((c) => c.id));
  assert.deepEqual(ids[0], ["lead", "same-soon", "same-later", "300m"]);
  assert.deepEqual(ids.slice(1), [["far"], ["other-kind"], ["two-days"]]);
  assert.equal(JSON.stringify(rows), copy);
  assert.deepEqual(groupNearbyCases([]), []);
});

test("the console groups the same categories as the API", () => {
  const fs = require("node:fs"), path = require("node:path");
  const source = fs.readFileSync(path.join(__dirname, "../../api/app/domain/categories.py"), "utf8");
  const block = source.slice(source.indexOf("SIMILAR_GROUPS: tuple"), source.indexOf("def are_similar"));
  const api = [...block.matchAll(/frozenset\(\{([^}]*)\}\)/g)].map((m) => [...m[1].matchAll(/"(\w+)"/g)].map((x) => x[1]));
  assert.deepEqual(lib("caseGroups.ts").SIMILAR_GROUPS, api);
});
