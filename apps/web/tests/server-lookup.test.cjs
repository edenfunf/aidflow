"use strict";

// Regression tests for lib/serverLookup.ts, the existence check behind the
// real 404 for unknown platforms and cases.
// What matters: the API it asks is fixed by configuration (never by the
// request), and a lookup can never be the reason a page fails.
// Run with: npm test   (node --test, no dependencies)

const assert = require("node:assert/strict");
const { beforeEach, test } = require("node:test");
const { lib } = require("./ts-loader.cjs");

const { lookup, serverApiBase, resetLookupState } = lib("serverLookup.ts");

let calls = [];
let respond = async () => new Response("{}", { status: 200 });
globalThis.fetch = async (url, init) => {
  calls.push({ url: String(url), init });
  return respond(String(url), init);
};

let clock = 1_000_000;
const now = () => clock;

beforeEach(() => {
  calls = [];
  clock = 1_000_000;
  respond = async () => new Response("{}", { status: 200 });
  resetLookupState();
  delete process.env.NEXT_PUBLIC_API_BASE_URL;
  process.env.API_INTERNAL_BASE_URL = "http://api:8000";
});

test("the API origin comes from configuration and must be a plain http(s) origin", () => {
  assert.equal(serverApiBase({ API_INTERNAL_BASE_URL: "https://api.aidflow.tw" }), "https://api.aidflow.tw");
  assert.equal(serverApiBase({ API_INTERNAL_BASE_URL: "http://api:8000/" }), "http://api:8000");
  assert.equal(serverApiBase({ API_INTERNAL_BASE_URL: "https://api.aidflow.tw/v1/" }), "https://api.aidflow.tw");
  assert.equal(serverApiBase({ NEXT_PUBLIC_API_BASE_URL: "https://api.example.gov.tw" }), "https://api.example.gov.tw");
  assert.equal(serverApiBase({ API_INTERNAL_BASE_URL: "http://api:8000", NEXT_PUBLIC_API_BASE_URL: "https://api.example.gov.tw" }), "http://api:8000");
  for (const bad of ["", "   ", "api.aidflow.tw", "file:///etc/passwd", "javascript:alert(1)", "ftp://api.aidflow.tw", "https://user:pw@api.aidflow.tw", "https://", "//api.aidflow.tw"]) {
    const base = serverApiBase({ API_INTERNAL_BASE_URL: bad });
    assert.ok(base === "" || /^https?:\/\/[a-z0-9.-]+(:\d+)?$/.test(base), `${bad} -> ${base}`);
    assert.ok(!base.includes("@"), `${bad} -> ${base}`);
  }
  assert.equal(serverApiBase({}), "");
});

test("without a configured API no request is made and the page is served as before", async () => {
  delete process.env.API_INTERNAL_BASE_URL;
  assert.equal(await lookup("/v1/public/platforms/demo", now), "unknown");
  assert.equal(calls.length, 0);
});

test("only public API paths are ever asked about", async () => {
  for (const path of ["/v1/users", "/v1/platforms/x", "//evil.example/v1/public/x", "https://evil.example/v1/public/x", "", "v1/public/platforms/demo"]) {
    assert.equal(await lookup(path, now), "unknown", path);
  }
  assert.equal(calls.length, 0);
});

test("404 means missing; 200 means exists and is remembered for a minute", async () => {
  respond = async () => new Response('{"detail":"Not found"}', { status: 404 });
  assert.equal(await lookup("/v1/public/platforms/nope", now), "missing");
  // a missing platform is asked about again (it may be published a second later)
  assert.equal(await lookup("/v1/public/platforms/nope", now), "missing");
  assert.equal(calls.length, 2);
  assert.equal(calls[0].url, "http://api:8000/v1/public/platforms/nope");
  assert.equal(calls[0].init.method, "GET");
  assert.equal(calls[0].init.redirect, "manual");
  assert.ok(calls[0].init.signal, "a time limit is set");

  respond = async () => new Response("{}", { status: 200 });
  assert.equal(await lookup("/v1/public/platforms/demo", now), "exists");
  assert.equal(await lookup("/v1/public/platforms/demo", now), "exists");
  assert.equal(calls.length, 3, "second answer came from memory");
  clock += 61_000;
  respond = async () => new Response("{}", { status: 404 });
  assert.equal(await lookup("/v1/public/platforms/demo", now), "missing", "asked again after a minute");
});

test("anything but a clear answer is 'unknown', and lookups then pause", async () => {
  for (const failure of [async () => new Response("", { status: 500 }), async () => new Response("", { status: 429 }), async () => new Response("", { status: 302, headers: { location: "https://evil.example/" } }), async () => { throw new Error("connect ECONNREFUSED"); }, async () => { throw new DOMException("timed out", "TimeoutError"); }]) {
    resetLookupState();
    calls = [];
    respond = failure;
    assert.equal(await lookup("/v1/public/platforms/demo", now), "unknown");
    assert.equal(calls.length, 1);
    // during the pause nothing is sent, for any path
    assert.equal(await lookup("/v1/public/platforms/other", now), "unknown");
    assert.equal(calls.length, 1);
    clock += 31_000;
    respond = async () => new Response("{}", { status: 200 });
    assert.equal(await lookup("/v1/public/platforms/other", now), "exists");
  }
});

test("simultaneous page views of one platform share a single request", async () => {
  let release;
  respond = () => new Promise((resolve) => { release = () => resolve(new Response("{}", { status: 200 })); });
  const all = Promise.all([lookup("/v1/public/platforms/demo", now), lookup("/v1/public/platforms/demo", now), lookup("/v1/public/platforms/demo", now)]);
  await new Promise((r) => setImmediate(r));
  release();
  assert.deepEqual(await all, ["exists", "exists", "exists"]);
  assert.equal(calls.length, 1);
});
