/** @type {import('next').NextConfig} */

// Response headers for every route. Evaluated at build time: the values end
// up in .next/routes-manifest.json. The redirects Next generates itself
// (trailing slash, double slash) skip this list; the Docker image covers them
// with security-headers.cjs (see Dockerfile).

const isDev = process.env.NODE_ENV === "development";

// scheme://host[:port] and nothing else. A value with a path, a space, a
// comma or a semicolon could end the directive it is written into and start
// another one, so anything that does not match is dropped (and reported in
// the build log) instead of being copied into a header.
const HOST = "[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*";
const PORT = "(?::[0-9]{1,5})?";
const HTTP_ORIGIN = new RegExp(`^https?://${HOST}${PORT}$`);
const HTTPS_ORIGIN_OR_WILDCARD = new RegExp(`^https://(?:\\*\\.)?${HOST}${PORT}$`);
const LOCAL_ORIGIN = new RegExp(`^http://(?:localhost|127\\.0\\.0\\.1)${PORT}$`);

function warn(message) {
  console.warn(`[next.config] ${message}`);
}

// Only the embeddable map may be framed, and only by the sites listed in
// EMBED_ALLOWED_ORIGINS (space- or comma-separated, e.g.
// "https://www.nantou.gov.tw https://*.nantou.gov.tw"). Every other page
// refuses to be framed (clickjacking protection). Read at build time.
const embedOrigins = (process.env.EMBED_ALLOWED_ORIGINS || "")
  .split(/[\s,]+/)
  .map((s) => s.trim().toLowerCase().replace(/\/$/, ""))
  .filter(Boolean)
  .filter((origin) => {
    const ok = HTTPS_ORIGIN_OR_WILDCARD.test(origin) || LOCAL_ORIGIN.test(origin);
    if (!ok) warn("EMBED_ALLOWED_ORIGINS: ignored an entry that is not an https://host[:port] origin");
    return ok;
  });

// The API origin the browser talks to. lib/api.ts uses
// NEXT_PUBLIC_API_BASE_URL when it is set at build time; otherwise it derives
// https://api.<host> from the page's own host (http://localhost:8000 on
// localhost). The policy below follows the same rule.
function fixedApiOrigin() {
  const raw = (process.env.NEXT_PUBLIC_API_BASE_URL || "").trim();
  if (!raw) return null;
  let origin = "";
  try {
    origin = new URL(raw).origin;
  } catch {
    origin = "";
  }
  if (HTTP_ORIGIN.test(origin)) return origin;
  warn("NEXT_PUBLIC_API_BASE_URL is not an http(s) origin; the policy falls back to api.<host>");
  return null;
}
const FIXED_API = fixedApiOrigin();

// The terrain tiles live in one bucket of a host every AWS customer shares, so
// the source is limited to that bucket's path (CSP matches by path prefix).
// Third-party hosts the pages really load from (lib/mapStyle.ts, live layers):
// OpenFreeMap style / vector tiles / glyphs / sprites, the OSM raster
// fallback, AWS terrain tiles; road CCTV stills served by government hosts
// (TDX: *.thb.gov.tw today); the LINE bot's profile picture in the console.
const MAP_HOSTS = ["https://tiles.openfreemap.org", "https://tile.openstreetmap.org", "https://s3.amazonaws.com/elevation-tiles-prod/"];
const IMAGE_HOSTS = ["https://*.gov.tw", "https://profile.line-scdn.net"];

function contentSecurityPolicy(apiSources, frameAncestors) {
  const directives = [
    ["default-src", "'self'"],
    // Next's App Router ships its flight data as inline <script> elements,
    // and prerendered pages cannot carry a per-request nonce.
    ["script-src", "'self'", "'unsafe-inline'", ...(isDev ? ["'unsafe-eval'"] : [])],
    // ...but no inline event handlers (onclick="", onerror=""): the app has none.
    ["script-src-attr", "'none'"],
    // Inline style="" attributes are everywhere (React style props, map
    // popups); <style> elements are not used, so they stay blocked.
    // style-src is the fallback for browsers without -elem / -attr support.
    ["style-src", "'self'", "'unsafe-inline'"],
    ["style-src-elem", "'self'", ...(isDev ? ["'unsafe-inline'"] : [])],
    ["style-src-attr", "'unsafe-inline'"],
    ["img-src", "'self'", "data:", "blob:", ...apiSources, ...MAP_HOSTS, ...IMAGE_HOSTS],
    ["font-src", "'self'"],
    ["connect-src", "'self'", ...apiSources, ...MAP_HOSTS, ...(isDev ? ["ws:", "wss:"] : [])],
    // MapLibre's worker is served from /maplibre-gl-worker.js
    ["worker-src", "'self'", "blob:"],
    ["child-src", "'self'", "blob:"],
    ["frame-src", "'none'"],
    ["object-src", "'none'"],
    ["base-uri", "'self'"],
    ["form-action", "'self'"],
    ["manifest-src", "'self'"],
    ["frame-ancestors", "'self'", ...frameAncestors],
  ];
  return directives.map((d) => d.join(" ")).join("; ");
}

const CSP = "Content-Security-Policy";

const common = [
  // HSTS: the site is HTTPS-only. Two years, subdomains included.
  { key: "Strict-Transport-Security", value: "max-age=63072000; includeSubDomains" },
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
  { key: "Permissions-Policy", value: "camera=(self), geolocation=(self), microphone=()" },
  // No Cross-Origin-Embedder-Policy on purpose: require-corp would block the
  // CCTV stills and map tiles, which are served without CORP headers.
  { key: "Cross-Origin-Opener-Policy", value: "same-origin" },
];

// One set of rules per source. When several rules match a request, a later
// rule's value replaces an earlier one with the same header name.
function rulesFor(source, extraHeaders, frameAncestors) {
  const policy = (apiSources) => ({ key: CSP, value: contentSecurityPolicy(apiSources, frameAncestors) });
  if (FIXED_API) return [{ source, headers: [...common, ...extraHeaders, policy([FIXED_API])] }];
  return [
    // any Host that is not a plain host name: same-origin only
    { source, headers: [...common, ...extraHeaders, policy([])] },
    // aidflow.tw and www.aidflow.tw -> https://api.aidflow.tw. Next matches
    // the lower-cased Host without its port against ^...$ and substitutes the
    // named group, so only host-name characters can reach the header.
    { source, has: [{ type: "host", value: `(?:www\\.)?(?<apihost>${HOST})` }], headers: [policy(["https://api.:apihost"])] },
    { source, has: [{ type: "host", value: "(?:localhost|127\\.0\\.0\\.1)" }], headers: [policy(["http://localhost:8000"])] },
  ];
}

// The signed-in console, the login page and the unsubscribe page (its URL
// carries a token) are static shells without data, but there is no reason for
// a shared cache or the back/forward cache to keep them.
const noStore = [{ key: "Cache-Control", value: "no-store" }];

// Next marks a prerendered page "s-maxage=31536000": a cache in front of this
// server could keep the home page of an old release, which asks for scripts
// that no longer exist. Every other page is either listed below or rendered
// per request (no-store); hashed files under /_next/static stay cacheable.
const revalidate = [{ key: "Cache-Control", value: "no-cache" }];

const nextConfig = {
  // standalone is for the Docker image (NEXT_OUTPUT is set in the Dockerfile);
  // a local `next build && next start` uses the default output.
  output: process.env.NEXT_OUTPUT === "standalone" ? "standalone" : undefined,
  reactStrictMode: true,
  // no "X-Powered-By: Next.js" banner
  poweredByHeader: false,
  // The app uses plain <img>; with this the unused /_next/image optimizer
  // endpoint answers 404 instead of fetching and re-encoding images.
  images: { unoptimized: true },
  async headers() {
    return [
      // The embeddable map: frame-ancestors lists the allowed sites and the
      // document may be loaded by another origin. X-Frame-Options cannot
      // express a list of sites, so it is only sent while no site is allowed
      // (then it says the same as frame-ancestors 'self').
      ...rulesFor(
        "/embed/:path*",
        [
          { key: "Cross-Origin-Resource-Policy", value: "cross-origin" },
          ...(embedOrigins.length === 0 ? [{ key: "X-Frame-Options", value: "SAMEORIGIN" }] : []),
        ],
        embedOrigins,
      ),
      // everything except /embed
      ...rulesFor(
        "/((?!embed/).*)",
        [
          { key: "X-Frame-Options", value: "SAMEORIGIN" },
          { key: "Cross-Origin-Resource-Policy", value: "same-origin" },
        ],
        [],
      ),
      { source: "/", headers: revalidate },
      { source: "/login", headers: noStore },
      { source: "/console/:path*", headers: noStore },
      { source: "/unsubscribe", headers: noStore },
    ];
  },
};

module.exports = nextConfig;
