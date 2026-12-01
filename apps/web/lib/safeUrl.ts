// One place for every value that ends up in a URL, a link or an HTML string
// and did not originate in this code: route parameters, ids, and addresses
// handed over by the API or by third-party open data.
//
// No imports on purpose: the unit tests load this file directly.

/** HTML text / attribute escaping for the few strings that are parsed as HTML
 * (map popups). Covers both quote characters, so the result is safe inside a
 * single- or double-quoted attribute as well as in text. */
export function esc(v: unknown): string {
  return String(v ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;")
    .replace(/`/g, "&#96;");
}

/** Own-property lookup in a label / colour / icon table whose key comes from
 * data: `table[key]` alone would also answer for "constructor", "__proto__" … */
export function pick<T>(table: Record<string, T>, key: unknown): T | undefined {
  return typeof key === "string" && Object.prototype.hasOwnProperty.call(table, key) ? table[key] : undefined;
}

function parseAbsolute(v: unknown, schemes: string[]): string {
  if (typeof v !== "string") return "";
  const raw = v.trim();
  // the scheme must be written out: no relative, protocol-relative or
  // whitespace/control-character tricks that a URL parser would forgive
  if (!raw || raw.length > 2048 || /[\u0000- \u007f\\<>"'`]/.test(raw)) return "";
  if (!/^https?:\/\/[^/?#]/i.test(raw)) return "";
  let u: URL;
  try {
    u = new URL(raw);
  } catch {
    return "";
  }
  if (!schemes.includes(u.protocol)) return "";
  if (!u.hostname || u.username || u.password) return "";
  return u.href;
}

/** A link target taken from data: the normalised URL when it is a plain
 * http(s) address, otherwise "" (javascript:, data:, credentials, garbage). */
export function safeHttpUrl(v: unknown): string {
  return parseAbsolute(v, ["https:", "http:"]);
}

/** An image address taken from data: https only (the pages are served over
 * https, and the Content-Security-Policy lists https image hosts only). */
export function safeImageUrl(v: unknown): string {
  return parseAbsolute(v, ["https:"]);
}

/** A path the API returned for one of its own resources ("/v1/public/media/…").
 * It is appended to the API origin, so it must really be a path: a value like
 * "@evil.example/x" or "//evil.example" would name another host. */
export function safeApiPath(v: unknown): string {
  if (typeof v !== "string" || v.length > 2048) return "";
  // one leading slash, then a real first segment; no backslash, space or control character anywhere
  if (!/^\/[^/\\]/.test(v) || /[\u0000-\u0020\u007f\\]/.test(v)) return "";
  const segments = v.split(/[?#]/)[0].split("/");
  if (segments.some((s) => s === "." || s === "..")) return "";
  return v;
}

/** tel: link for a phone number configured on a platform. */
export function telHref(v: unknown): string {
  const digits = String(v ?? "").replace(/[^0-9+#*]/g, "");
  return digits ? `tel:${digits}` : "";
}

const SLUG = /^[\p{L}\p{N}\p{M}_-]{1,200}$/u;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function decodeOnce(v: unknown): string {
  if (typeof v !== "string" || !v || v.length > 2048) return "";
  try {
    return decodeURIComponent(v);
  } catch {
    return "";
  }
}

/** A platform slug read from the address bar. Next hands route parameters
 * over percent-encoded, so the value is decoded once here and must then have
 * the shape the API's slug generator produces: letters and digits of any
 * script (a county outside the romanisation table yields a Chinese slug),
 * "_" and "-". Anything else becomes "" and the page treats it as not found. */
export function routeSlug(v: unknown): string {
  const s = decodeOnce(v).normalize("NFC");
  return SLUG.test(s) ? s : "";
}

/** A record id (platform, case, report …) read from the address bar or from
 * data: a UUID in lower case, or "". */
export function routeId(v: unknown): string {
  const s = decodeOnce(v);
  return UUID.test(s) ? s.toLowerCase() : "";
}

/** One path segment, percent-encoded. "." and ".." would be resolved away by
 * the browser, and an empty segment would address the parent collection, so
 * those three are replaced by a segment that cannot match anything. */
export function seg(v: unknown): string {
  const s = String(v ?? "");
  if (s === "" || s === "." || s === "..") return "_";
  return encodeURIComponent(s);
}

/** Public portal address of a platform: /p/<slug>[/more/segments]. */
export function portalHref(slug: unknown, ...rest: unknown[]): string {
  return ["/p", seg(slug), ...rest.map(seg)].join("/");
}

/** Console address of a platform, and of a case inside it. */
export function consoleHref(platformId: unknown, caseId?: unknown): string {
  const base = `/console/platforms/${seg(platformId)}`;
  return caseId === undefined || caseId === null || caseId === "" ? base : `${base}/cases/${seg(caseId)}`;
}
