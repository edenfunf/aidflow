// Server side only (used by the route layouts): does the thing a page address
// names exist? Lets /p/<unknown> and /embed/<unknown> answer a real 404
// instead of a 200 page that then says "not found" (soft 404).
//
// The answer comes from the public API. Which API is fixed by configuration —
// API_INTERNAL_BASE_URL at run time, else the NEXT_PUBLIC_API_BASE_URL the
// build was given — and is never derived from the request (its Host header is
// the visitor's to choose; following it would let a visitor point this server
// at another machine). With neither variable set no lookup is made.
//
// A lookup must never be the reason a page fails or hangs: it has a short
// time limit, any answer other than a clear 404 counts as "don't know" (the
// page is served as before), and after a failure lookups pause for a while.

export type Lookup = "exists" | "missing" | "unknown";

const TIMEOUT_MS = 1500;
const REMEMBER_MS = 60_000; // an existing platform / case is not asked about again for a minute
const PAUSE_AFTER_FAILURE_MS = 30_000;
const MAX_REMEMBERED = 2000;

const HTTP_ORIGIN = /^https?:\/\/[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?(?::[0-9]{1,5})?$/i;

const remembered = new Map<string, number>(); // path -> remembered until
const inFlight = new Map<string, Promise<Lookup>>();
let pausedUntil = 0;

export function serverApiBase(env: Record<string, string | undefined> = process.env): string {
  const raw = (env["API_INTERNAL_BASE_URL"] || env["NEXT_PUBLIC_API_BASE_URL"] || "").trim();
  if (!raw) return "";
  try {
    const origin = new URL(raw).origin;
    return HTTP_ORIGIN.test(origin) ? origin : "";
  } catch {
    return "";
  }
}

async function ask(url: string): Promise<Lookup> {
  try {
    const res = await fetch(url, { method: "GET", cache: "no-store", redirect: "manual", headers: { accept: "application/json" }, signal: AbortSignal.timeout(TIMEOUT_MS) });
    // the status line is all that is needed
    res.body?.cancel().catch(() => undefined);
    if (res.status === 404) return "missing";
    if (res.status === 200) return "exists";
    return "unknown";
  } catch {
    return "unknown";
  }
}

/** `path` is an API path built by the caller from validated, encoded segments. */
export async function lookup(path: string, now: () => number = Date.now): Promise<Lookup> {
  const base = serverApiBase();
  if (!base || !path.startsWith("/v1/public/")) return "unknown";
  const until = remembered.get(path);
  if (until !== undefined) {
    if (until > now()) return "exists";
    remembered.delete(path);
  }
  if (pausedUntil > now()) return "unknown";
  const running = inFlight.get(path);
  if (running) return running;
  const job = ask(`${base}${path}`)
    .then((answer) => {
      if (answer === "exists") {
        if (remembered.size >= MAX_REMEMBERED) remembered.clear();
        remembered.set(path, now() + REMEMBER_MS);
      } else if (answer === "unknown") {
        pausedUntil = now() + PAUSE_AFTER_FAILURE_MS;
      }
      return answer;
    })
    .finally(() => inFlight.delete(path));
  inFlight.set(path, job);
  return job;
}

/** For the unit tests. */
export function resetLookupState(): void {
  remembered.clear();
  inFlight.clear();
  pausedUntil = 0;
}
