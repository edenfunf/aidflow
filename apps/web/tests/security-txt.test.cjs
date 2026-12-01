"use strict";

// /.well-known/security.txt: the contact comes from SECURITY_CONTACT, only
// mailto: and https: values reach the file, and without one there is no file.
// Run with: npm test   (node --test, no dependencies)

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { ROOT, lib } = require("./ts-loader.cjs");

const { securityContacts, securityTxt, securityTxtResponse } = lib("securityTxt.ts");
const route = require(path.join(ROOT, "app", ".well-known", "security.txt", "route.ts"));

const NOW = new Date("2026-12-01T08:30:00Z");

test("mailto: and https: contacts are written one per line, with an expiry under a year", () => {
  const body = securityTxt("mailto:security@example.gov.tw, https://www.example.gov.tw/report?a=1", NOW);
  const lines = body.split("\n");
  assert.ok(lines.includes("Contact: mailto:security@example.gov.tw"));
  assert.ok(lines.includes("Contact: https://www.example.gov.tw/report?a=1"));
  const expires = new Date(lines.find((l) => l.startsWith("Expires: ")).slice(9));
  const days = (expires - NOW) / 86_400_000;
  assert.ok(days > 30 && days < 365, `${days} days`);
  // every line is a comment, a known field or the final newline
  for (const line of lines) assert.match(line, /^(#.*|Contact: \S+|Expires: \S+|Preferred-Languages: zh-TW, en|)$/);
});

test("unset or unusable values give no file", () => {
  for (const bad of [
    undefined, "", "   ", ",",
    "security@example.gov.tw", "http://example.gov.tw/", "tel:+886-49-000000", "javascript:alert(1)", "data:text/plain,x",
    "mailto:", "mailto:nobody", "mailto:a@b", "mailto:a@example.gov.tw?bcc=x@evil.example", "mailto:a@example.gov.tw%0aContact",
    "https://", "https://localhost/", "https://user:pw@example.gov.tw/", "https:example.gov.tw",
    `https://example.gov.tw/${"a".repeat(400)}`, "https://example.gov.tw/\u0000",
  ]) {
    assert.equal(securityTxt(bad, NOW), null, String(bad));
  }
});

test("a value cannot add a line of its own to the file", () => {
  const body = securityTxt("mailto:a@example.gov.tw\nPolicy:https://evil.example/ \r\nExpires:2099", NOW);
  assert.ok(!body.includes("evil.example"));
  assert.equal(body.match(/^Expires:/gm).length, 1);
  assert.equal(body.match(/^Contact:/gm).length, 1);
});

test("bad entries are dropped, duplicates and more than five contacts are not repeated", () => {
  assert.deepEqual(securityContacts("ftp://x.example MAILTO:a@example.gov.tw mailto:a@example.gov.tw"), { contacts: ["mailto:a@example.gov.tw"], rejected: 1 });
  const many = Array.from({ length: 9 }, (_, i) => `mailto:a${i}@example.gov.tw`).join(",");
  assert.equal(securityContacts(many).contacts.length, 5);
});

test("the response is plain text, 404 and uncached when nothing is configured", async () => {
  const ok = securityTxtResponse("mailto:security@example.gov.tw", NOW);
  assert.equal(ok.status, 200);
  assert.equal(ok.headers.get("content-type"), "text/plain; charset=utf-8");
  assert.equal(ok.headers.get("x-content-type-options"), "nosniff");
  assert.match(await ok.text(), /^Contact: mailto:security@example\.gov\.tw$/m);
  const none = securityTxtResponse(undefined, NOW);
  assert.equal(none.status, 404);
  assert.equal(none.headers.get("content-type"), "text/plain; charset=utf-8");
  assert.equal(none.headers.get("cache-control"), "no-store");
  assert.ok(!(await none.text()).includes("Contact"));
});

test("the route reads the environment on every request", async () => {
  const before = process.env.SECURITY_CONTACT;
  try {
    assert.equal(route.dynamic, "force-dynamic");
    delete process.env.SECURITY_CONTACT;
    assert.equal(route.GET().status, 404);
    process.env.SECURITY_CONTACT = "https://www.example.gov.tw/security";
    assert.match(await route.GET().text(), /^Contact: https:\/\/www\.example\.gov\.tw\/security$/m);
  } finally {
    if (before === undefined) delete process.env.SECURITY_CONTACT;
    else process.env.SECURITY_CONTACT = before;
  }
});

test("no fixed security.txt is shipped in the image", () => {
  assert.ok(!fs.existsSync(path.join(ROOT, "public", ".well-known")));
});
