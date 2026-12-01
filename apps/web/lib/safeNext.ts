// Where to send a staff member after sign-in or a forced password change.
// The value arrives in the address bar (?next=…), so anyone can put anything
// there by mailing a link to the real login page. It is only followed when it
// is a path inside the console of this very site; everything else lands on
// the console home.
//
// A prefix test is not enough. URL parsers read "\" as "/" and drop tab and
// newline characters, so "/\evil.example" and "/<tab>/evil.example" both mean
// "//evil.example" (another site); "/.//evil.example" stays on this site while
// being parsed but its path is "//evil.example", which means another site the
// moment it is navigated to. Hence: refuse those characters outright, let the
// URL parser normalise the rest, and check the result, not the input.

export const DEFAULT_NEXT = "/console";

export function safeNext(raw: string | null | undefined, origin: string): string {
  if (typeof raw !== "string" || raw.length === 0 || raw.length > 2048) return DEFAULT_NEXT;
  // exactly one leading slash: a path on this site, not "//host" and not "scheme:"
  if (raw.charAt(0) !== "/" || raw.charAt(1) === "/") return DEFAULT_NEXT;
  // backslash, ASCII control characters (tab, CR, LF …) and DEL never belong in a path
  if (/[\\\u0000-\u001f\u007f]/.test(raw)) return DEFAULT_NEXT;
  let base: URL;
  let target: URL;
  try {
    base = new URL(origin);
    target = new URL(raw, base);
  } catch {
    return DEFAULT_NEXT;
  }
  if (target.origin !== base.origin) return DEFAULT_NEXT;
  if (target.username || target.password) return DEFAULT_NEXT;
  const path = target.pathname;
  // after normalisation ("/console/..//host" → "//host") the path must still be a console path
  if (path.startsWith("//") || path.includes("\\")) return DEFAULT_NEXT;
  if (path !== "/console" && !path.startsWith("/console/")) return DEFAULT_NEXT;
  return `${path}${target.search}${target.hash}`;
}
