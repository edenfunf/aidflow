"use strict";

// Loaded before the Next.js standalone server (Dockerfile:
//   node --require ./security-headers.cjs server.js).
//
// next.config.js headers() covers every routed response, but not the
// redirects Next generates itself (/console/ -> /console, //x -> /x) nor the
// plain "Bad Request" answers: those leave the server with no HSTS and no
// other security header. This file fills in whatever is absent just before the
// status line is written, so no response can go out without the baseline. It
// never replaces a header the application has already set.

const http = require("node:http");

const INSTALLED = Symbol.for("aidflow.securityHeaders");

// keep in step with `common` in next.config.js
const BASELINE = [
  ["Strict-Transport-Security", "max-age=63072000; includeSubDomains"],
  ["X-Content-Type-Options", "nosniff"],
  ["Referrer-Policy", "strict-origin-when-cross-origin"],
  ["Permissions-Policy", "camera=(self), geolocation=(self), microphone=()"],
  ["Cross-Origin-Opener-Policy", "same-origin"],
];

// A response that reached this point without a policy is not one of the
// app's pages (those get the full policy from next.config.js): it is a
// redirect or a bare error body, which loads nothing and may not be framed.
const FALLBACK_POLICY = "default-src 'none'; base-uri 'none'; form-action 'none'";
const NO_FRAMING = "; frame-ancestors 'none'";

// /embed/<slug> is the one page other sites may frame (next.config.js lists
// who). A redirect on the way there (/embed/<slug>/ -> /embed/<slug>) must
// not refuse framing on its own, or the county's iframe could stay blank.
const EMBED_PATH = /^\/+embed\//;

// Framework banners and cache diagnostics. The App Router client reads the
// last two on its own data fetches (Content-Type text/x-component), so they
// are only removed from every other response (HTML pages, files, errors).
const BANNERS = ["X-Powered-By", "x-nextjs-cache"];
const ROUTER_DIAGNOSTICS = ["x-nextjs-prerender", "x-nextjs-stale-time"];

/** Lower-cased names of the headers passed straight to writeHead(). */
function namesIn(headers) {
  const names = new Set();
  if (Array.isArray(headers)) {
    if (headers.length > 0 && Array.isArray(headers[0])) {
      for (const pair of headers) names.add(String(pair[0]).toLowerCase());
    } else {
      for (let i = 0; i < headers.length; i += 2) names.add(String(headers[i]).toLowerCase());
    }
  } else if (headers && typeof headers === "object") {
    for (const name of Object.keys(headers)) names.add(name.toLowerCase());
  }
  return names;
}

function fillIn(res, statusCode, args) {
  if (res.headersSent) return;
  // writeHead(status[, statusMessage][, headers])
  const passed = namesIn(typeof args[0] === "string" ? args[1] : args[0]);
  const has = (name) => passed.has(name.toLowerCase()) || res.hasHeader(name);

  const request = res.req;
  const embed = EMBED_PATH.test((request && request.url) || "");

  for (const [name, value] of BASELINE) {
    if (!has(name)) res.setHeader(name, value);
  }
  if (!has("Cross-Origin-Resource-Policy")) {
    res.setHeader("Cross-Origin-Resource-Policy", embed ? "cross-origin" : "same-origin");
  }
  if (!has("Content-Security-Policy")) {
    res.setHeader("Content-Security-Policy", embed ? FALLBACK_POLICY : FALLBACK_POLICY + NO_FRAMING);
    if (!embed && !has("X-Frame-Options")) res.setHeader("X-Frame-Options", "DENY");
  }
  const status = Number(statusCode) || res.statusCode;
  // Nothing here may be stored unless the application said so. A 304 must not
  // change the freshness of the copy it confirms.
  if (status !== 304 && !has("Cache-Control")) res.setHeader("Cache-Control", "no-store");

  // Next's own redirects send the target, and its 405 answers the words
  // "Method Not Allowed", as a bare text body with no type.
  const bareText = (status >= 300 && status < 400 && status !== 304) || status === 405;
  if (bareText && !has("Content-Type")) {
    res.setHeader("Content-Type", "text/plain; charset=utf-8");
  }

  for (const name of BANNERS) res.removeHeader(name);
  const isRouterData = String(res.getHeader("Content-Type") || "").startsWith("text/x-component");
  if (!isRouterData) {
    for (const name of ROUTER_DIAGNOSTICS) res.removeHeader(name);
  }
}

function install() {
  const proto = http.ServerResponse.prototype;
  if (proto[INSTALLED]) return;
  const writeHead = proto.writeHead;
  proto.writeHead = function writeHeadWithSecurityHeaders(statusCode, ...args) {
    try {
      fillIn(this, statusCode, args);
    } catch {
      // never let a header default take a response down
    }
    return writeHead.call(this, statusCode, ...args);
  };
  Object.defineProperty(proto, INSTALLED, { value: true });
}

install();

module.exports = { BASELINE, FALLBACK_POLICY, NO_FRAMING, install };
