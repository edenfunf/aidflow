// Contents of /.well-known/security.txt (RFC 9116). Who to tell about a
// security problem is a fact about the installation, not about the source
// code: the contact is the operator's and comes from SECURITY_CONTACT at run
// time. Without a usable value there is no file (404).

// the file must carry an expiry less than a year ahead; it is generated on
// every request, so the date moves along for as long as the site is running
const VALID_DAYS = 180;
const MAX_CONTACTS = 5;
const MAX_LENGTH = 300;

// printable ASCII only: one value is one line of the file
const PRINTABLE = /^[\x21-\x7e]+$/;
const MAILBOX = /^[A-Za-z0-9._%+-]{1,64}@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$/;

function contact(raw: string): string | null {
  if (raw.length > MAX_LENGTH || !PRINTABLE.test(raw)) return null;
  const mail = /^mailto:(.+)$/i.exec(raw);
  if (mail) return MAILBOX.test(mail[1]) ? `mailto:${mail[1]}` : null;
  if (!/^https:\/\//i.test(raw)) return null;
  try {
    const url = new URL(raw);
    if (url.protocol !== "https:" || url.username || url.password || !url.hostname.includes(".")) return null;
    return url.href;
  } catch {
    return null;
  }
}

/** Usable contacts of a SECURITY_CONTACT value (comma- or space-separated). */
export function securityContacts(value: string | undefined): { contacts: string[]; rejected: number } {
  const entries = (value || "").split(/[\s,]+/).filter(Boolean);
  const contacts: string[] = [];
  let rejected = 0;
  for (const entry of entries) {
    const ok = contact(entry);
    if (!ok || contacts.length >= MAX_CONTACTS) rejected += 1;
    else if (!contacts.includes(ok)) contacts.push(ok);
  }
  return { contacts, rejected };
}

/** The file, or null when no usable contact is configured. */
export function securityTxt(value: string | undefined, now: Date = new Date()): string | null {
  const { contacts } = securityContacts(value);
  if (contacts.length === 0) return null;
  const expires = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() + VALID_DAYS));
  return [
    "# 發現本站的安全弱點，請透過下列管道私下通報，請勿公開揭露或存取他人資料。",
    ...contacts.map((c) => `Contact: ${c}`),
    `Expires: ${expires.toISOString()}`,
    "Preferred-Languages: zh-TW, en",
    "",
  ].join("\n");
}

let warned = false;

/** The answer to GET /.well-known/security.txt. */
export function securityTxtResponse(value: string | undefined, now: Date = new Date()): Response {
  const { rejected } = securityContacts(value);
  if (rejected > 0 && !warned) {
    warned = true;
    // the value itself stays out of the log
    console.warn(`[security.txt] SECURITY_CONTACT: ignored ${rejected} value(s); use mailto:name@host or https://…, at most ${MAX_CONTACTS}`);
  }
  const body = securityTxt(value, now);
  const headers = { "Content-Type": "text/plain; charset=utf-8", "X-Content-Type-Options": "nosniff" };
  if (body === null) return new Response("Not Found\n", { status: 404, headers: { ...headers, "Cache-Control": "no-store" } });
  return new Response(body, { status: 200, headers: { ...headers, "Cache-Control": "public, max-age=3600" } });
}
