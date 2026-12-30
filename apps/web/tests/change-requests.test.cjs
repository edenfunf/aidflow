"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { lib } = require("./ts-loader.cjs");
const { requestLocation } = lib("reportLocation.ts");
const { portalFilters } = lib("portalFilters.ts");

test("a downward drag folds the sheet, while tapping and horizontal motion do not", () => {
  const { sheetSwipe } = lib("atlasLayout.ts");
  assert.equal(sheetSwipe(4, 51), "collapsed");
  assert.equal(sheetSwipe(-7, -44), "normal");
  assert.equal(sheetSwipe(2, 4), null);
  assert.equal(sheetSwipe(48, 39), null);
  assert.equal(sheetSwipe(0, 52, true), null);
  assert.equal(sheetSwipe(0, 74, true), "collapsed");
  assert.equal(sheetSwipe(0, -120, true), null);
});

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

test("a console group counts cases, includes all categories, and flags a critical member", () => {
  const { consoleGroup } = lib("pinGroups.ts");
  const rows = ["fallen_tree", "flooding", "flooding"].map((category, i) =>
    ({ properties: { category, id: String(i), critical: i === 2 ? 1 : 0, n: 5 } }));
  const snapshot = JSON.stringify(rows);
  const info = consoleGroup(rows);
  assert.equal(info.caseCount, 3);
  assert.equal(info.critical, 1);
  assert.equal(info.category_label, "積淹水 2 件\n路樹倒塌 1 件");
  assert.equal(info.title, "3 件災情，含極高風險，積淹水 2 件、路樹倒塌 1 件");
  assert.equal(consoleGroup(rows.slice(0, 2)).critical, 0);
  assert.equal(JSON.stringify(rows), snapshot);
});

test("console pins show every category without duplicating the total", () => {
  const { consoleGroup } = lib("pinGroups.ts");
  const a = { properties: { category_label: "道路中斷" } };
  const b = { properties: { category_label: "土石流" } };
  assert.equal(consoleGroup([a, a]).category_label, "道路中斷");
  assert.equal(consoleGroup([a, b]).category_label, "道路中斷\n土石流");
  assert.equal(consoleGroup([a, a, b, b]).category_label, "道路中斷 2 件\n土石流 2 件");
  assert.equal(consoleGroup([a, a, b, b]).caseCount, 4);
});

test("status totals use the complete filtered list and include closed cases", () => {
  const { statusCounts } = lib("caseGroups.ts");
  const rows = ["pending", "pending", "pending", "active", "active", "active", "done"].map(phase => ({ phase }));
  assert.deepEqual(statusCounts(rows, 7), { all: 7, open: 6, pending: 3, active: 3, community: 0, submitted: 0, done: 1 });
  assert.equal(statusCounts(rows.slice(0, 3), 7), null);
  const assisted = statusCounts([{ phase: "community", status: "community_submitted" }], 1);
  assert.equal(assisted.submitted, 1);
  assert.equal(assisted.community, 1);
  assert.equal(assisted.all, 1);
});

test("an unlabelled marker still reserves its space", () => {
  const { pinLabelOffsets } = lib("pinGroups.ts");
  const group = { x: 160, y: 75, width: 46, height: 62, labelWidth: 0, labelHeight: 0 };
  const single = { ...group, y: 147, labelWidth: 82, labelHeight: 26 };
  const [a,b] = pinLabelOffsets([group, single], 320, 400);
  assert.deepEqual(a, {x:0, y:0});
  assert.ok(b.y > 0 || b.y <= -70 || Math.abs(b.x) > 64);
});

test("phone console captions clear the radar time, controls and neighbouring pin heads", () => {
  const { pinLabelOffsets } = lib("pinGroups.ts");
  // The county-wide view has three vertically aligned pins in the south.
  for (const width of [286, 326, 356, 396]) {
    const pins = [
      [156,343,46,62,106,104], [262,105,46,62,73,45], [98,339,46,62,103,65],
      [102,449,46,62,73,65], [98,392,38,61,58,26],
    ].map(([x,y,w,height,labelWidth,labelHeight]) => ({
      x:x + (width - 356)/2, y, width:w, height, labelWidth, labelHeight, head:w/2,
    }));
    const occupied = [[width-48,392,38,114], [width-34,526,24,24], [10,520,223,32], [8,8,153,38]]
      .map(([left,top,w,h]) => ({left,top,right:left+w,bottom:top+h}));
    const shifts = pinLabelOffsets(pins, width, 560, occupied);
    assert.equal(shifts[4].side, true);
    occupied.push(...pins.map(p => ({ left:p.x-p.width/2, right:p.x+p.width/2, top:p.y, bottom:p.y+p.height })));
    shifts.forEach(({x,y}, i) => {
      const p = pins[i], left = p.x+x-p.labelWidth/2, bottom = p.y-3+y;
      const right = left+p.labelWidth, top = bottom-p.labelHeight;
      assert.ok(left >= 0 && right <= width && top >= 0 && bottom <= 560);
      assert.ok(occupied.every(r => right <= r.left || left >= r.right || bottom <= r.top || top >= r.bottom));
      occupied.push({ left, right, top, bottom });
    });
  }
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

test("county view keeps every category when cases, clusters and single reports coincide", () => {
  const { reportCaptions, groupCaption } = lib("pinGroups.ts");
  const point = (x, category) => ({
    geometry: { type: "Point", coordinates: [x, 50] },
    properties: { category },
  });
  const flood = point(50, "flooding");
  const tree = point(50, "fallen_tree");
  const fire = point(55, "fire");
  const reports = [flood, tree, tree, fire];
  const county = ([x, y]) => ({ x, y });
  const street = ([x, y]) => ({ x: (x - 50) * 20 + 30, y });
  assert.equal(groupCaption([flood, tree, flood]), "積淹水\n路樹倒塌");
  assert.deepEqual(reportCaptions([flood], reports, county, 360, 640), [
    { position: [50, 50], text: "路樹倒塌\n火災" },
  ]);
  assert.equal(reportCaptions([], reports, county, 360, 640)[0].text, "積淹水\n路樹倒塌\n火災");
  assert.deepEqual(reportCaptions([flood], reports, street, 360, 640).map(row => row.text), ["路樹倒塌", "火災"]);
  assert.equal(reportCaptions([], [fire], county, 360, 640)[0].text, "火災");
});

test("nearby reports reuse their own case caption until zoom or filters separate them", () => {
  const { reportCaptions } = lib("pinGroups.ts");
  const point = (x, category = "flooding", case_id = "a") => ({
    geometry: { type: "Point", coordinates: [x, 50] }, properties: { category, case_id },
  });
  const rows = [point(50)];
  const captions = (cases, reports, zoom = 1) => reportCaptions(
    cases, reports, ([x,y]) => ({ x: 50 + (x - 50) * zoom, y }), 390, 560
  ).map(item => item.text);
  assert.deepEqual(captions(rows, [point(52)]), []);
  assert.deepEqual(captions(rows, [point(52)], 20), ["積淹水"]);
  assert.deepEqual(captions([], [point(52)]), ["積淹水"]);
  assert.deepEqual(captions(rows, [point(52), point(52, "flooding", "b")]), ["積淹水"]);
  assert.deepEqual(captions(rows, [point(52, "fire")]), ["火災"]);
});

test("public captions avoid the toolbar and stay on screen at the top edge", () => {
  const { pinLabelOffsets } = lib("pinGroups.ts");
  const pin = { x: 140, y: 8, width: 24, height: 24, labelWidth: 80, labelHeight: 48 };
  const panel = { left: 0, top: 0, right: 360, bottom: 120 };
  const [offset] = pinLabelOffsets([pin], 360, 640, [panel]);
  assert.ok(pin.y - pin.labelHeight - 3 + offset.y > panel.bottom);
  assert.ok(pin.y - 3 + offset.y <= 640);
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

const { publicMarkers } = lib("pinGroups.ts");
const project = ([x,y]) => ({x,y});
function incident(id, x, y, category = "flooding", severity = "high") {
  return { type: "Feature", id, geometry: { type: "Point", coordinates: [x,y] }, properties: {
    town: "埔里鎮", layer: "incident_cases", category, severity,
  } };
}

test("100 reports at one position have one short caption, with every record accessible", () => {
  const rows = Array.from({length:100}, (_, i) => incident(i, 160, 120));
  rows[92] = incident(92, 160, 120, "fire", "critical");
  for (const layer of ["incident_cases", "report_clusters", "citizen_reports"]) {
    for (const row of rows) row.properties.layer = layer;
    const result = publicMarkers(rows, project, 320, 230);
    assert.equal(result.length, 1);
    assert.equal(result[0].text, "多種災情");
    assert.equal(result[0].samePoint, true);
    assert.equal(result[0].urgent, true);
    assert.deepEqual(result[0].rows, rows);
  }
});

test("zoom separates nearby labels, with identical locations always grouped", () => {
  const rows = [incident(1,90,100), incident(2,90,100,"fallen_tree"), incident(3,120,100)];
  const near = publicMarkers(rows, project, 390, 410);
  assert.equal(near.length, 1);
  assert.equal(near[0].text, "埔里鎮");
  const far = publicMarkers(rows, ([x,y]) => ({ x: 80 + (x-90)*7, y }), 390, 410);
  assert.deepEqual(far.map(g => g.rows.length), [2,1]);
  assert.equal(far[1].text, "積淹水");
});

test("upright pins reserve the caption and full stem, using side labels in short views", () => {
  const row = incident("a", 150, 130);
  const [normal] = publicMarkers([row], project, 480, 390, []);
  const [short] = publicMarkers([row], project, 320, 175, []);
  assert.equal(normal.compact, false);
  assert.equal(short.compact, true);
  assert.ok(normal.height > short.height);
  assert.ok(normal.width < short.width);
  for (const pin of [normal, short]) {
    assert.equal(pin.left + pin.head, pin.x);
    assert.equal(pin.top + pin.height, pin.y);
  }
  const [right] = publicMarkers([incident("b", 280, 130)], project, 320, 175, []);
  assert.ok(right.head > right.width / 2);
  assert.equal(right.left + right.head, right.x);
});

test("dense public markers stay apart and preserve all in-view rows across map sizes", () => {
  for (const [w,h] of [[320,190],[360,394],[390,580],[740,212],[1280,480],[1440,820]]) {
    const rows = Array.from({length:180}, (_,i) => incident(i, (i*73)%w, (i*239)%h, i%3 ? "flooding" : "fallen_tree"));
    const groups = publicMarkers([...rows, incident(-1,-1,-1)], project, w,h);
    assert.deepEqual(groups.flatMap(g => g.rows.map(r => r.id)).sort((a,b) => a-b), rows.map(r => r.id));
    for (const [i, g] of groups.entries()) {
      assert.ok(g.left >= 0 && g.left + g.width <= w && g.top >= 0 && g.top + g.height <= h);
      assert.ok(g.left + g.width <= w-65 || g.top + g.height <= h-192);
      for (const other of groups.slice(0,i)) {
        assert.ok(g.top >= other.top + other.height + 10 || other.top >= g.top + g.height + 10 ||
          g.left >= other.left + other.width + 10 || other.left >= g.left + g.width + 10);
      }
    }
  }
});

test("a busy point can be filtered without changing the map total or losing urgent rows", () => {
  const { incidentList } = lib("portalFilters.ts");
  const rows = Array.from({length: 100}, (_, i) => {
    const row = incident(String(i), 105, 130, i === 7 ? "fire" : "flooding", i === 4 ? "critical" : "medium");
    row.properties.created_at = new Date(1000 * i).toISOString();
    return row;
  });
  const all = incidentList(rows, "");
  assert.equal(all.listed.length, 100);
  assert.deepEqual(all.listed.slice(0, 2).map(row => row.id), ["4","99"]);
  const onlyFire = incidentList(rows, "fire");
  assert.equal(onlyFire.listed.length, 1);
  assert.equal(onlyFire.listed[0].id, "7");
  assert.deepEqual(onlyFire.options.map(([, value]) => value.count), [99,1]);
  assert.equal(publicMarkers(rows, project, 390, 400)[0].rows.length, 100);
  assert.equal(incidentList(rows.filter(row => row.id !== "7"), "fire").listed.length, 99);
  assert.equal(incidentList(rows.slice(0,3), "").options.length, 0);
});

test("same type at the same point keeps its category; adjacent points do not claim a common location", () => {
  const rows = [incident("1",120,140), incident("2",120,140)];
  const [same] = publicMarkers(rows, project, 400, 500);
  assert.equal(same.samePoint, true);
  assert.equal(same.text, "積淹水");
  rows.push(incident("3",125,145,"fallen_tree"));
  const [near] = publicMarkers(rows, project, 400, 500);
  assert.equal(near.samePoint, false);
  assert.equal(near.text, "埔里鎮");
});

test("atlas labels avoid measured tools, expanded credits and navigation without moving their anchors", () => {
  const exclusions = [
    {left:0, right:480, top:0, bottom:68},
    {left:426, right:470, top:218, bottom:350},
    {left:8, right:400, top:266, bottom:352},
  ];
  for (const [x,y] of [[38,42],[450,342],[150,314],[215,206]]) {
    const [pin] = publicMarkers([incident(1,x,y)], project, 480,360, exclusions);
    assert.deepEqual([pin.x,pin.y], [x,y]);
    for (const box of exclusions) {
      assert.ok(pin.left + pin.width <= box.left || pin.left >= box.right ||
        pin.top + pin.height <= box.top || pin.top >= box.bottom);
    }
  }
});

test("same-point category counts, ordering and totals survive filtering for 2 to 100 records", () => {
  const { incidentList } = lib("portalFilters.ts");
  for (const count of [2,5,10,50,100]) {
    const rows = Array.from({length:count}, (_, i) => incident(String(i), 160, 100));
    rows[count-1] = incident(String(count-1), 160, 100, "fire", "critical");
    const [marker] = publicMarkers(rows, project, 320,195);
    assert.equal(marker.rows.length, count);
    assert.equal(marker.samePoint, true);
    assert.equal(incidentList(rows, "").listed[0].properties.severity, "critical");
    const { options, listed } = incidentList(rows, "fire");
    assert.deepEqual(options.map(([,entry]) => entry.count), [count-1,1]);
    assert.equal(listed.length, 1);
    assert.ok(marker.width <= 180);
  }
});

test("official captions and incident boxes can share coordinates on a phone", () => {
  const { pinLabelOffsets } = lib("pinGroups.ts");
  const [marker] = publicMarkers([incident(1,160,112)],project,320,210);
  const alert = { x:160, y:100, width:24, height:24, labelWidth:126, labelHeight:30 };
  const occupied = {left:marker.left, right:marker.left+marker.width, top:marker.top, bottom:marker.top+marker.height};
  const [offset] = pinLabelOffsets([alert],320,210,[occupied]);
  const top = alert.y - 33 + offset.y;
  assert.ok(top >= 0 && top + 30 <= 210);
  assert.ok(top > occupied.bottom || top + 30 < occupied.top);
});

test("a narrow drawer can separate a chain of nearby locations without moving the tips", () => {
  const rows = [54, 119, 130, 148, 178, 229, 264].map((x,i) => incident(String(i), x, 98));
  const pins = publicMarkers(rows, project, 320, 215, [{left:146,right:278,top:161,bottom:205}]);
  assert.ok(pins.length > 1);
  assert.equal(pins.flatMap(p => p.rows).length, 7);
  for (const pin of pins) {
    assert.ok(pin.left < pin.x && pin.x < pin.left + pin.width);
    assert.equal(pin.y, pin.top + pin.height);
  }
});

test("six nearby cases split into outward facing pins in the short 320px drawer", () => {
  const coords = [[203,92], [117,101], [168,64], [181,58], [201,91], [167,142]];
  const rows = coords.map(([x,y],i) => incident(i,x,y,i % 2 ? "flooding" : "fallen_tree"));
  const pins = publicMarkers(rows,project,320,215,[{left:146,right:278,top:161,bottom:205}]);
  assert.deepEqual(pins.map(p=>p.rows.length), [1,5]);
  assert.ok(pins[0].left + pins[0].width + 10 <= pins[1].left);
  for (const pin of pins) assert.equal(pin.left + pin.head, pin.x);
});

const { incidentArea } = lib("incidentArea.ts");
test("only a selected incident case feeds the ground disc", () => {
  const row = incident("a",120.965,23.962);
  assert.equal(incidentArea(undefined), null);
  row.properties.case_number = "NT-20261130-0007";
  const result = incidentArea(row);
  assert.equal(result.polygon, null);
  assert.match(result.label, /回報人數/);
  assert.deepEqual(result.data.features.map(f => f.geometry), [row.geometry]);
  assert.equal(result.data.features[0].properties.selected, 1);
  for (const layer of ["citizen_reports", "report_clusters"]) {
    row.properties.layer = layer;
    assert.equal(incidentArea(row), null);
  }
});

test("the original circle input is distinct reporters, independent of case number, total reports and severity", () => {
  const row = incident("a",120.965,23.962);
  row.properties.report_count = 99;
  row.properties.phase = "active";
  for (const count of [undefined,0,2,4,100]) {
    row.properties.unique_reporter_count = count;
    const disc = incidentArea(row).data.features[0];
    assert.equal(disc.properties.n, count || 1);
    assert.equal(disc.properties.phaseColor, "#1d4ed8");
    row.properties.severity = "critical";
    row.properties.case_number = "NT-20261130-0009";
    assert.equal(incidentArea(row).data.features[0].properties.n, count || 1);
  }
});

test("a published polygon replaces the count disc, malformed geometry falls back to the original disc", () => {
  const row = incident("a",120.965,23.962);
  const ring = [[120.964,23.961],[120.966,23.961],[120.965,23.963],[120.964,23.961]];
  const polygon = { type: "Polygon", coordinates: [ring] };
  row.properties.public_impact_area = polygon;
  const result = incidentArea(row);
  assert.equal(result.label, "本案影響範圍");
  assert.deepEqual(result.data.features.map(f => f.geometry), [polygon]);
  for (const coordinates of [[], [ring.slice(1)], [[null,...ring]], [[[NaN,0],...ring]]]) {
    row.properties.public_impact_area = {type:"Polygon",coordinates};
    assert.equal(incidentArea(row).polygon, null);
    assert.equal(incidentArea(row).data.features[0].geometry.type, "Point");
  }
});
