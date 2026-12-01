"use strict";

// Regression tests for the response headers declared in next.config.js:
// the Content-Security-Policy, the per-host API origin, validation of the
// two environment values that are written into a header, and the settings
// that remove the framework banner and the unused image optimizer.
// Run with: npm test   (node --test, no dependencies)

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");

const CONFIG = require.resolve("../next.config.js");
const KEYS = ["NODE_ENV", "EMBED_ALLOWED_ORIGINS", "NEXT_PUBLIC_API_BASE_URL", "NEXT_OUTPUT"];

/** Load next.config.js under the given environment; returns config, rules and build warnings. */
async function load(env = {}) {
  const saved = {};
  for (const key of KEYS) {
    saved[key] = process.env[key];
    delete process.env[key];
  }
  Object.assign(process.env, { NODE_ENV: "production" }, env);
  const warnings = [];
  const realWarn = console.warn;
  console.warn = (...args) => warnings.push(args.join(" "));
  try {
    delete require.cache[CONFIG];
    const config = require(CONFIG);
    const rules = await config.headers();
    return { config, rules, warnings };
  } finally {
    console.warn = realWarn;
    delete require.cache[CONFIG];
    for (const key of KEYS) {
      if (saved[key] === undefined) delete process.env[key];
      else process.env[key] = saved[key];
    }
  }
}

const header = (rule, name) => (rule.headers.find((h) => h.key.toLowerCase() === name.toLowerCase()) || {}).value;
const directive = (csp, name) => (csp.split("; ").find((d) => d.split(" ")[0] === name) || "").split(" ").slice(1);
const EMBED = "/embed/:path*";
const REST = "/((?!embed/).*)";
const rulesOf = (rules, source) => rules.filter((r) => r.source === source);

test("every page gets the baseline headers and a full policy", async () => {
  const { rules } = await load();
  for (const source of [EMBED, REST]) {
    const [first] = rulesOf(rules, source);
    assert.equal(first.has, undefined, "the first rule applies to any Host");
    assert.equal(header(first, "Strict-Transport-Security"), "max-age=63072000; includeSubDomains");
    assert.equal(header(first, "X-Content-Type-Options"), "nosniff");
    assert.equal(header(first, "Referrer-Policy"), "strict-origin-when-cross-origin");
    assert.equal(header(first, "Cross-Origin-Opener-Policy"), "same-origin");
    assert.ok(header(first, "Permissions-Policy"));
    const csp = header(first, "Content-Security-Policy");
    for (const name of ["default-src", "script-src", "style-src", "img-src", "font-src", "connect-src", "worker-src", "frame-src", "object-src", "base-uri", "form-action", "frame-ancestors"]) {
      assert.ok(directive(csp, name).length > 0, `${source}: ${name} is defined`);
    }
    assert.deepEqual(directive(csp, "default-src"), ["'self'"]);
    assert.deepEqual(directive(csp, "object-src"), ["'none'"]);
    assert.deepEqual(directive(csp, "frame-src"), ["'none'"]);
    assert.deepEqual(directive(csp, "base-uri"), ["'self'"]);
    assert.deepEqual(directive(csp, "form-action"), ["'self'"]);
    assert.deepEqual(directive(csp, "script-src-attr"), ["'none'"]);
    assert.deepEqual(directive(csp, "style-src-elem"), ["'self'"]);
  }
});

test("only the terrain bucket of the shared S3 host is allowed", async () => {
  const { rules } = await load();
  for (const rule of rules) {
    const csp = header(rule, "Content-Security-Policy");
    if (!csp) continue;
    const s3 = csp.split(/[;\s]+/).filter((s) => s.includes("amazonaws"));
    assert.ok(s3.length > 0 && s3.every((s) => s === "https://s3.amazonaws.com/elevation-tiles-prod/"), s3.join(" "));
  }
});

test("no directive is a wildcard and production has no eval", async () => {
  const { rules } = await load();
  for (const rule of rules) {
    const csp = header(rule, "Content-Security-Policy");
    if (!csp) continue;
    for (const part of csp.split("; ")) {
      const [name, ...sources] = part.split(" ");
      for (const source of sources) {
        assert.ok(!["*", "https:", "http:", "ws:", "wss:"].includes(source), `${name} ${source}`);
      }
    }
    assert.doesNotMatch(csp, /unsafe-eval/);
    assert.doesNotMatch(csp, /upgrade-insecure-requests/);
  }
});

test("only /embed may be framed, and only by the listed sites", async () => {
  const { rules, warnings } = await load({
    EMBED_ALLOWED_ORIGINS: "https://www.nantou.gov.tw, https://*.nantou.gov.tw/ HTTPS://Upper.Example.TW",
  });
  assert.deepEqual(warnings, []);
  for (const rule of rulesOf(rules, EMBED)) {
    assert.deepEqual(directive(header(rule, "Content-Security-Policy"), "frame-ancestors"), ["'self'", "https://www.nantou.gov.tw", "https://*.nantou.gov.tw", "https://upper.example.tw"]);
    assert.equal(header(rule, "X-Frame-Options"), undefined);
  }
  assert.equal(header(rulesOf(rules, EMBED)[0], "Cross-Origin-Resource-Policy"), "cross-origin");
  for (const rule of rulesOf(rules, REST)) {
    assert.deepEqual(directive(header(rule, "Content-Security-Policy"), "frame-ancestors"), ["'self'"]);
  }
  assert.equal(header(rulesOf(rules, REST)[0], "X-Frame-Options"), "SAMEORIGIN");
  assert.equal(header(rulesOf(rules, REST)[0], "Cross-Origin-Resource-Policy"), "same-origin");
});

test("while no site may embed the map, /embed also sends X-Frame-Options", async () => {
  const none = await load();
  assert.equal(header(rulesOf(none.rules, EMBED)[0], "X-Frame-Options"), "SAMEORIGIN");
  assert.deepEqual(directive(header(rulesOf(none.rules, EMBED)[0], "Content-Security-Policy"), "frame-ancestors"), ["'self'"]);
  // an allow-list cannot be written in X-Frame-Options: it must go, or the county's iframe stays blank
  const listed = await load({ EMBED_ALLOWED_ORIGINS: "https://www.nantou.gov.tw" });
  for (const rule of rulesOf(listed.rules, EMBED)) assert.equal(header(rule, "X-Frame-Options"), undefined);
  // entries that were all rejected count as "no site"
  const rejected = await load({ EMBED_ALLOWED_ORIGINS: "http://plain.example *" });
  assert.equal(header(rulesOf(rejected.rules, EMBED)[0], "X-Frame-Options"), "SAMEORIGIN");
});

test("EMBED_ALLOWED_ORIGINS entries that are not origins never reach the header", async () => {
  const hostile = [
    "https://evil.example;script-src",
    "*",
    "https://*",
    "https://a.example/path",
    "http://plain.example",
    "javascript:alert(1)",
    "https://user@a.example",
    "https://a.example:99999999",
    "'unsafe-inline'",
    "https://ok.example.tw",
  ];
  const { rules, warnings } = await load({ EMBED_ALLOWED_ORIGINS: hostile.join(" ") });
  assert.equal(warnings.length, hostile.length - 1);
  // the warning never echoes the rejected value into the build log
  for (const line of warnings) assert.doesNotMatch(line, /evil|alert|unsafe/);
  for (const rule of rules) {
    const csp = header(rule, "Content-Security-Policy");
    if (!csp) continue;
    const expected = rule.source === EMBED ? ["'self'", "https://ok.example.tw"] : ["'self'"];
    assert.deepEqual(directive(csp, "frame-ancestors"), expected);
    assert.equal(csp.split("script-src ").length, 2, "exactly one script-src directive");
    assert.doesNotMatch(csp, /evil|alert/);
  }
});

test("without a fixed API origin it is derived from the request Host", async () => {
  const { rules } = await load();
  for (const source of [EMBED, REST]) {
    const [anyHost, byHost, local] = rulesOf(rules, source);
    // unusual Host: same-origin only
    assert.ok(!directive(header(anyHost, "Content-Security-Policy"), "connect-src").some((s) => s.includes("api.")));
    // normal Host: https://api.<host>, in both the fetch and the image list
    assert.deepEqual(byHost.headers.map((h) => h.key), ["Content-Security-Policy"]);
    assert.ok(directive(header(byHost, "Content-Security-Policy"), "connect-src").includes("https://api.:apihost"));
    assert.ok(directive(header(byHost, "Content-Security-Policy"), "img-src").includes("https://api.:apihost"));
    assert.equal(byHost.has[0].type, "host");
    // localhost: the development API address lib/api.ts falls back to
    assert.ok(directive(header(local, "Content-Security-Policy"), "connect-src").includes("http://localhost:8000"));
  }
});

test("the Host pattern only lets host-name characters into the policy", async () => {
  const { rules } = await load();
  const [, byHost, local] = rulesOf(rules, REST);
  // Next anchors the pattern the same way and matches the lower-cased Host without its port
  const pattern = new RegExp(`^${byHost.has[0].value}$`);
  assert.equal("aidflow.tw".match(pattern).groups.apihost, "aidflow.tw");
  assert.equal("www.aidflow.tw".match(pattern).groups.apihost, "aidflow.tw");
  assert.equal("demo.county.gov.tw".match(pattern).groups.apihost, "demo.county.gov.tw");
  for (const host of ["evil.example; script-src *", "a b", "a,b", "a'b", "[", "-a.tw", "a..tw", "a.tw.", "", "a\r\nx-injected"]) {
    assert.equal(pattern.test(host), false, JSON.stringify(host));
  }
  const localPattern = new RegExp(`^${local.has[0].value}$`);
  assert.ok(localPattern.test("localhost") && localPattern.test("127.0.0.1"));
  assert.equal(localPattern.test("localhost.evil.example"), false);
});

test("NEXT_PUBLIC_API_BASE_URL fixes the API origin (origin only)", async () => {
  const { rules, warnings } = await load({ NEXT_PUBLIC_API_BASE_URL: "https://API.example.gov.tw/v1/" });
  assert.deepEqual(warnings, []);
  for (const source of [EMBED, REST]) {
    const forSource = rulesOf(rules, source);
    assert.equal(forSource.length, 1);
    assert.equal(forSource[0].has, undefined);
    const csp = header(forSource[0], "Content-Security-Policy");
    assert.ok(directive(csp, "connect-src").includes("https://api.example.gov.tw"));
    assert.ok(directive(csp, "img-src").includes("https://api.example.gov.tw"));
    assert.doesNotMatch(csp, /apihost|\/v1/);
  }
  const local = await load({ NEXT_PUBLIC_API_BASE_URL: "http://localhost:18000" });
  assert.ok(directive(header(rulesOf(local.rules, REST)[0], "Content-Security-Policy"), "connect-src").includes("http://localhost:18000"));
});

test("an unusable NEXT_PUBLIC_API_BASE_URL is reported and ignored", async () => {
  for (const bad of ["javascript:alert(1)", "not a url", "ftp://files.example", "https://a.example;script-src *"]) {
    const { rules, warnings } = await load({ NEXT_PUBLIC_API_BASE_URL: bad });
    const csp = rules.map((r) => header(r, "Content-Security-Policy") || "").join("\n");
    assert.equal(warnings.length, 1, `${bad}: reported once`);
    assert.equal(rulesOf(rules, REST).length, 3, `${bad}: falls back to the per-host rules`);
    assert.doesNotMatch(csp, /alert|ftp:|script-src \*/, bad);
    assert.equal(csp.split("\n")[0].split("script-src ").length, 2, bad);
  }
});

test("development adds what next dev needs, and nothing else changes", async () => {
  const { rules } = await load({ NODE_ENV: "development" });
  const csp = header(rulesOf(rules, REST)[0], "Content-Security-Policy");
  assert.ok(directive(csp, "script-src").includes("'unsafe-eval'"));
  assert.ok(directive(csp, "connect-src").includes("ws:"));
  assert.ok(directive(csp, "style-src-elem").includes("'unsafe-inline'"));
  assert.deepEqual(directive(csp, "object-src"), ["'none'"]);
});

test("console, login and unsubscribe shells are not stored", async () => {
  const { rules } = await load();
  for (const source of ["/login", "/console/:path*", "/unsubscribe"]) {
    const [rule] = rulesOf(rules, source);
    assert.ok(rule, source);
    assert.equal(header(rule, "Cache-Control"), "no-store");
  }
});

// /p and /embed render per request (force-dynamic in their layout): Next itself
// answers those with no-store.
test("no prerendered page keeps Next's one-year shared-cache lifetime", async () => {
  const { rules } = await load();
  const [home] = rulesOf(rules, "/");
  assert.equal(header(home, "Cache-Control"), "no-cache");
  const app = path.resolve(__dirname, "../app");
  const pages = [];
  (function walk(dir, route) {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      if (entry.isDirectory()) walk(path.join(dir, entry.name), `${route}/${entry.name}`);
      else if (entry.name === "page.tsx") pages.push(route || "/");
    }
  })(app, "");
  assert.ok(pages.includes("/") && pages.includes("/login"));
  const uncovered = pages.filter((route) => {
    const top = route.split("/")[1];
    if (top === "p" || top === "embed") {
      return !/export const dynamic = "force-dynamic"/.test(fs.readFileSync(path.join(app, top, "[slug]", "layout.tsx"), "utf8"));
    }
    return !rules.some((r) => header(r, "Cache-Control") && (r.source === route || (r.source.endsWith("/:path*") && `${route}/`.startsWith(r.source.slice(0, -6)))));
  });
  assert.deepEqual(uncovered, []);
});

test("no header value can carry a line break", async () => {
  const { rules } = await load({ EMBED_ALLOWED_ORIGINS: "https://a.example\r\nX-Injected: 1" });
  for (const rule of rules) for (const h of rule.headers) assert.doesNotMatch(h.value, /[\r\n]/);
});

test("framework banner and image optimizer are off", async () => {
  const { config } = await load();
  assert.equal(config.poweredByHeader, false);
  assert.deepEqual(config.images, { unoptimized: true });
  assert.equal(config.output, undefined);
  assert.equal((await load({ NEXT_OUTPUT: "standalone" })).config.output, "standalone");
});
