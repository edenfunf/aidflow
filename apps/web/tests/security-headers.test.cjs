"use strict";

// Regression tests for security-headers.cjs, the preload that gives Next's
// own redirects and bare error answers the baseline security headers.
// Run with: npm test   (node --test, no dependencies)

const assert = require("node:assert/strict");
const http = require("node:http");
const { after, before, test } = require("node:test");

const preload = require("../security-headers.cjs");

let server;
let base;

const routes = {
  // what Next's trailing-slash redirect looks like: status, Location, a bare body
  "/console/": (res) => {
    res.statusCode = 308;
    res.setHeader("Location", "/console");
    res.end("/console");
  },
  "/embed/demo/": (res) => {
    res.statusCode = 308;
    res.setHeader("Location", "/embed/demo");
    res.end("/embed/demo");
  },
  // a routed page: next.config.js has already set its own values
  "/page": (res) => {
    res.setHeader("Strict-Transport-Security", "max-age=1");
    res.setHeader("Content-Security-Policy", "default-src 'self'");
    res.setHeader("X-Frame-Options", "SAMEORIGIN");
    res.setHeader("Cache-Control", "s-maxage=31536000");
    res.setHeader("Cross-Origin-Resource-Policy", "cross-origin");
    res.setHeader("Content-Type", "text/html; charset=utf-8");
    res.setHeader("X-Powered-By", "Next.js");
    res.setHeader("x-nextjs-cache", "HIT");
    res.setHeader("x-nextjs-prerender", "1");
    res.setHeader("x-nextjs-stale-time", "300");
    res.end("<p>page</p>");
  },
  "/embed/page": (res) => {
    res.setHeader("Content-Security-Policy", "frame-ancestors 'self' https://www.example.gov.tw");
    res.setHeader("Content-Type", "text/html; charset=utf-8");
    res.end("<p>embed</p>");
  },
  "/router-data": (res) => {
    res.setHeader("Content-Type", "text/x-component");
    res.setHeader("x-nextjs-cache", "HIT");
    res.setHeader("x-nextjs-prerender", "1");
    res.setHeader("x-nextjs-stale-time", "300");
    res.end("0:{}");
  },
  "/writehead-object": (res) => {
    res.writeHead(200, { "content-security-policy": "default-src 'self'", "Content-Type": "text/plain" });
    res.end("ok");
  },
  "/writehead-array": (res) => {
    res.writeHead(200, "OK", ["Cache-Control", "public, max-age=60", "Content-Security-Policy", "default-src 'self'", "X-Frame-Options", "SAMEORIGIN"]);
    res.end("ok");
  },
  "/not-modified": (res) => {
    res.statusCode = 304;
    res.end();
  },
  "/not-allowed": (res) => {
    res.statusCode = 405;
    res.setHeader("Allow", "GET, HEAD");
    res.end("Method Not Allowed");
  },
  "/bad": (res) => {
    res.statusCode = 400;
    res.end("Bad Request");
  },
};

before(async () => {
  server = http.createServer((req, res) => {
    const handler = routes[req.url.split("?")[0]];
    if (handler) handler(res);
    else {
      res.statusCode = 404;
      res.end("not found");
    }
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  base = `http://127.0.0.1:${server.address().port}`;
});

after(() => new Promise((resolve) => server.close(resolve)));

/** Raw response headers, so a duplicated header cannot hide behind a merge. */
function get(path) {
  return new Promise((resolve, reject) => {
    http
      .get(base + path, (res) => {
        res.resume();
        res.on("end", () => {
          const all = {};
          for (let i = 0; i < res.rawHeaders.length; i += 2) {
            const name = res.rawHeaders[i].toLowerCase();
            (all[name] = all[name] || []).push(res.rawHeaders[i + 1]);
          }
          resolve({ status: res.statusCode, all, one: (name) => (all[name] || []).join(" | ") });
        });
      })
      .on("error", reject);
  });
}

const BASELINE = {
  "strict-transport-security": "max-age=63072000; includeSubDomains",
  "x-content-type-options": "nosniff",
  "referrer-policy": "strict-origin-when-cross-origin",
  "permissions-policy": "camera=(self), geolocation=(self), microphone=()",
  "cross-origin-opener-policy": "same-origin",
};

test("a header-less redirect leaves with the whole baseline", async () => {
  const r = await get("/console/");
  assert.equal(r.status, 308);
  assert.equal(r.one("location"), "/console");
  for (const [name, value] of Object.entries(BASELINE)) assert.equal(r.one(name), value, name);
  assert.equal(r.one("cross-origin-resource-policy"), "same-origin");
  assert.equal(r.one("content-security-policy"), "default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'");
  assert.equal(r.one("x-frame-options"), "DENY");
  assert.equal(r.one("content-type"), "text/plain; charset=utf-8");
});

test("bare error answers get the baseline too", async () => {
  for (const path of ["/bad", "/no-such-route"]) {
    const r = await get(path);
    for (const [name, value] of Object.entries(BASELINE)) assert.equal(r.one(name), value, `${path} ${name}`);
    assert.match(r.one("content-security-policy"), /frame-ancestors 'none'/);
    assert.equal(r.one("x-frame-options"), "DENY");
  }
});

test("a redirect towards the embeddable map does not refuse framing", async () => {
  const r = await get("/embed/demo/");
  assert.equal(r.status, 308);
  assert.equal(r.one("strict-transport-security"), BASELINE["strict-transport-security"]);
  assert.equal(r.all["x-frame-options"], undefined);
  assert.doesNotMatch(r.one("content-security-policy"), /frame-ancestors/);
  assert.match(r.one("content-security-policy"), /^default-src 'none'/);
  assert.equal(r.one("cross-origin-resource-policy"), "cross-origin");
});

test("values the application set are kept, once", async () => {
  const r = await get("/page");
  assert.deepEqual(r.all["strict-transport-security"], ["max-age=1"]);
  assert.deepEqual(r.all["content-security-policy"], ["default-src 'self'"]);
  assert.deepEqual(r.all["x-frame-options"], ["SAMEORIGIN"]);
  assert.deepEqual(r.all["cross-origin-resource-policy"], ["cross-origin"]);
  assert.deepEqual(r.all["content-type"], ["text/html; charset=utf-8"]);
  assert.equal(r.one("x-content-type-options"), "nosniff");
});

test("the embed page keeps its own framing policy and gets no X-Frame-Options", async () => {
  const r = await get("/embed/page");
  assert.deepEqual(r.all["content-security-policy"], ["frame-ancestors 'self' https://www.example.gov.tw"]);
  assert.equal(r.all["x-frame-options"], undefined);
});

test("headers passed to writeHead() are respected", async () => {
  const object = await get("/writehead-object");
  assert.deepEqual(object.all["content-security-policy"], ["default-src 'self'"]);
  assert.equal(object.all["x-frame-options"], undefined);
  assert.equal(object.one("strict-transport-security"), BASELINE["strict-transport-security"]);

  const array = await get("/writehead-array");
  assert.deepEqual(array.all["content-security-policy"], ["default-src 'self'"]);
  assert.deepEqual(array.all["x-frame-options"], ["SAMEORIGIN"]);
  assert.equal(array.one("x-content-type-options"), "nosniff");
});

test("framework banners are removed from pages, router data keeps what the client reads", async () => {
  const page = await get("/page");
  for (const name of ["x-powered-by", "x-nextjs-cache", "x-nextjs-prerender", "x-nextjs-stale-time"]) {
    assert.equal(page.all[name], undefined, name);
  }
  const data = await get("/router-data");
  assert.equal(data.all["x-nextjs-cache"], undefined);
  assert.deepEqual(data.all["x-nextjs-prerender"], ["1"]);
  assert.deepEqual(data.all["x-nextjs-stale-time"], ["300"]);
});

test("304 gets no invented Content-Type", async () => {
  const r = await get("/not-modified");
  assert.equal(r.status, 304);
  assert.equal(r.all["content-type"], undefined);
  assert.equal(r.one("strict-transport-security"), BASELINE["strict-transport-security"]);
});

test("an answer without a caching rule is not stored; a rule the app set is kept", async () => {
  for (const path of ["/console/", "/embed/demo/", "/not-allowed", "/bad", "/no-such-route", "/writehead-object"]) {
    assert.deepEqual((await get(path)).all["cache-control"], ["no-store"], path);
  }
  assert.deepEqual((await get("/page")).all["cache-control"], ["s-maxage=31536000"]);
  assert.deepEqual((await get("/writehead-array")).all["cache-control"], ["public, max-age=60"]);
  assert.equal((await get("/not-modified")).all["cache-control"], undefined);
});

test("loading the preload twice wraps writeHead once", () => {
  const wrapped = http.ServerResponse.prototype.writeHead;
  preload.install();
  assert.equal(http.ServerResponse.prototype.writeHead, wrapped);
});

test("a bare 405 says what its body is", async () => {
  const r = await get("/not-allowed");
  assert.equal(r.status, 405);
  assert.equal(r.one("content-type"), "text/plain; charset=utf-8");
  assert.equal(r.one("allow"), "GET, HEAD");
  for (const [name, value] of Object.entries(BASELINE)) assert.equal(r.one(name), value, name);
});
