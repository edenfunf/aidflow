"use strict";

// Regression tests for the redirect after sign-in / forced password change:
// it only ever leads to a page of this site's console.
// Run with: npm test   (node --test, no dependencies)

const assert = require("node:assert/strict");
const { test } = require("node:test");
const { lib } = require("./ts-loader.cjs");

const { safeNext, DEFAULT_NEXT } = lib("safeNext.ts");
const ORIGIN = "https://aidflow.tw";

/** Where a browser would really end up: the helper's answer resolved the way window.location.assign does it. */
const landsOn = (raw, origin = ORIGIN) => new URL(safeNext(raw, origin), `${origin}/login`);

const HOSTILE = [
  // the bypasses of the old startsWith check
  "/\\evil.example",
  "/\\\\evil.example/x",
  "/\\/evil.example",
  "/\t/evil.example",
  "/\n/evil.example",
  "/\r/evil.example",
  "/\t\\evil.example",
  "\t//evil.example",
  " //evil.example",
  // protocol-relative and absolute
  "//evil.example",
  "//evil.example/console",
  "///evil.example",
  "////evil.example/console/",
  "https://evil.example",
  "https://evil.example/console",
  "http://aidflow.tw.evil.example/console",
  "https:evil.example",
  "//aidflow.tw@evil.example/console",
  // the bypass of the first proposed fix: same origin while parsing, another site when followed
  "/.//evil.example",
  "/./\\evil.example",
  "/x/..//evil.example",
  "/console/..//evil.example",
  "/console/../..//evil.example/console",
  "/console/..\\..\\evil.example",
  // percent-encoded forms as they would arrive if a value were decoded twice
  "/%5Cevil.example",
  "/%09/evil.example",
  "/%2F/evil.example",
  "/%2e/%2fevil.example",
  "/.%2F/evil.example",
  "%2F%2Fevil.example",
  // other schemes and junk
  "javascript:alert(1)",
  "JaVaScRiPt:alert(1)",
  "/javascript:alert(1)",
  "data:text/html,<script>alert(1)</script>",
  "vbscript:msgbox(1)",
  "console",
  "console/x",
  "./console",
  "../console",
  "?next=//evil.example",
  "#//evil.example",
  "/\u0000/evil.example",
  "/console\u0000",
  "/\u007f/evil.example",
  // not the console: stays on the site but is not a place sign-in leads to
  "/",
  "/login",
  "/login?next=//evil.example",
  "/console/../login?next=x",
  "/consolex",
  "/console.evil.example",
  "/p/demo",
  "/unsubscribe?token=abcdefghijkl",
  "",
  null,
  undefined,
  42,
  {},
];

test("anything that is not a console path of this site falls back to /console", () => {
  for (const raw of HOSTILE) {
    assert.equal(safeNext(raw, ORIGIN), DEFAULT_NEXT, `value ${JSON.stringify(raw)}`);
  }
});

test("whatever comes in, the browser stays on this origin and inside /console", () => {
  const extra = ["/console//evil.example", "/console/\\evil.example", "/console/%2F%2Fevil.example", "/console/x?next=//evil.example#//evil.example"];
  for (const raw of [...HOSTILE, ...extra]) {
    const url = landsOn(raw);
    assert.equal(url.origin, ORIGIN, `value ${JSON.stringify(raw)} leaves the site: ${url.href}`);
    assert.ok(url.pathname === "/console" || url.pathname.startsWith("/console/"), `value ${JSON.stringify(raw)} -> ${url.pathname}`);
  }
});

test("console paths are kept, with their query and fragment", () => {
  const kept = {
    "/console": "/console",
    "/console/": "/console/",
    "/console/cases?x=1#h": "/console/cases?x=1#h",
    "/console/platforms/3f2b6c1e-0d6f-4c56-9c7b-0d1a6f1f2a10": "/console/platforms/3f2b6c1e-0d6f-4c56-9c7b-0d1a6f1f2a10",
    "/console/platforms/3f2b6c1e-0d6f-4c56-9c7b-0d1a6f1f2a10/cases/0f8fad5b-d9cb-469f-a165-70867728950e?tab=a#x": "/console/platforms/3f2b6c1e-0d6f-4c56-9c7b-0d1a6f1f2a10/cases/0f8fad5b-d9cb-469f-a165-70867728950e?tab=a#x",
    "/console/users": "/console/users",
    // dot segments are resolved, not copied
    "/console/a/../users": "/console/users",
    "/console/./audit": "/console/audit",
  };
  for (const [raw, expected] of Object.entries(kept)) assert.equal(safeNext(raw, ORIGIN), expected, raw);
});

test("the value survives the two hops of a forced password change", () => {
  // login -> /console/account?force=1&next=<encoded> -> safeNext again
  for (const raw of ["/console/platforms/abc?tab=cases", "/\\evil.example", "/.//evil.example"]) {
    const first = safeNext(raw, ORIGIN);
    const hop = new URL(`/console/account?force=1&next=${encodeURIComponent(first)}`, ORIGIN);
    const second = safeNext(hop.searchParams.get("next"), ORIGIN);
    assert.equal(second, first);
    assert.equal(new URL(second, ORIGIN).origin, ORIGIN);
  }
});

test("works for any origin the site is served from, and refuses an unusable one", () => {
  assert.equal(safeNext("/console/users", "http://localhost:13000"), "/console/users");
  assert.equal(landsOn("/\\evil.example", "http://localhost:13000").origin, "http://localhost:13000");
  assert.equal(safeNext("/console/users", "not an origin"), DEFAULT_NEXT);
  assert.equal(safeNext("/console/users", ""), DEFAULT_NEXT);
});

test("an over-long value is not followed", () => {
  assert.equal(safeNext(`/console/${"a".repeat(3000)}`, ORIGIN), DEFAULT_NEXT);
});
