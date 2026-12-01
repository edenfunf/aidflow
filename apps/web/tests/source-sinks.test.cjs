"use strict";

// Source-level guard: HTML-string sinks, passwords typed in clear and plain
// http addresses stay out of the app's code.
// Run with: npm test   (node --test, no dependencies)

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");

const ROOT = path.resolve(__dirname, "..");
const files = [];
(function walk(dir) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) walk(full);
    else if (/\.(ts|tsx)$/.test(entry.name)) files.push(full);
  }
})(path.join(ROOT, "app"));
for (const dir of ["components", "lib"]) {
  (function walk(d) {
    for (const entry of fs.readdirSync(d, { withFileTypes: true })) {
      const full = path.join(d, entry.name);
      if (entry.isDirectory()) walk(full);
      else if (/\.(ts|tsx)$/.test(entry.name)) files.push(full);
    }
  })(path.join(ROOT, dir));
}
const sources = files.map((file) => ({ file: path.relative(ROOT, file), text: fs.readFileSync(file, "utf8") }));

function offenders(pattern, except = () => false) {
  const hits = [];
  for (const { file, text } of sources) {
    text.split("\n").forEach((line, i) => {
      if (pattern.test(line) && !except(file, line)) hits.push(`${file}:${i + 1}: ${line.trim().slice(0, 120)}`);
    });
  }
  return hits;
}

test("there are source files to check", () => {
  assert.ok(sources.length > 40, `only ${sources.length} files found`);
});

test("no markup string is handed to the HTML parser", () => {
  assert.deepEqual(offenders(/\.innerHTML\b|\.outerHTML\b|insertAdjacentHTML|dangerouslySetInnerHTML|document\.write|\.setHTML\(/), []);
});

test("no code is built from strings", () => {
  assert.deepEqual(offenders(/\beval\s*\(|new Function\s*\(|setTimeout\s*\(\s*["'`]|setInterval\s*\(\s*["'`]/), []);
});

test("no password is typed into a clear-text prompt", () => {
  // window.prompt remains only where a platform NAME is retyped to confirm a deletion
  const hits = offenders(/window\.prompt\s*\(|[^.\w]prompt\s*\(/, (file, line) => file === path.join("app", "console", "page.tsx") && line.includes("永久刪除"));
  assert.deepEqual(hits, []);
  for (const { file, text } of sources) {
    for (const input of text.match(/<input\b[^>]*>/g) || []) {
      if (/password|密碼/i.test(input) && !/type=\{show \? "text" : "password"\}|type="password"|type="checkbox"/.test(input)) {
        assert.fail(`${file}: a password field that is not masked: ${input.slice(0, 120)}`);
      }
    }
  }
});

test("links are built by the shared helpers, not by pasting a slug or id into a string", () => {
  assert.deepEqual(offenders(/href=\{`\/(p|embed|console)\/\$\{/), []);
  assert.deepEqual(offenders(/`\/p\/\$\{[^}]*\}[`/]/, (file) => file === path.join("app", "console", "audit", "page.tsx")), []);
  assert.deepEqual(offenders(/`\/console\/platforms\/\$\{(?!seg\()/), []);
});

test("route parameters are validated where they are read", () => {
  for (const { file, text } of sources) {
    if (!text.includes("useParams")) continue;
    assert.ok(/routeSlug\(|routeId\(/.test(text), `${file} reads useParams() without routeSlug()/routeId()`);
    assert.ok(!/const \{[^}]*\} = useParams/.test(text), `${file} destructures useParams() directly`);
  }
});

test("addresses that come from data go through the shared URL checks", () => {
  // href / src taken from an API or open-data property must be wrapped in a
  // check; a local photo preview (an object URL the page made itself) is fine
  const previews = new Set(sources.filter((src) => src.text.includes("URL.createObjectURL")).map((src) => src.file));
  const hits = offenders(/(href|src)=\{[^}]*\b(properties|status|c|f|p)\.[a-z_]*(url|homepage)[^}]*\}/i, (file, line) => /(href|src)=\{(safeHttpUrl|safeImageUrl|api\.mediaUrl)\(/.test(line) || (previews.has(file) && /src=\{p\.url\}/.test(line)));
  assert.deepEqual(hits, []);
  assert.deepEqual(offenders(/href=\{`tel:\$\{/), []);
});

test("every id or slug in an API path is encoded", () => {
  const apiSource = sources.find((s) => s.file === path.join("lib", "api.ts")).text;
  const paths = apiSource.match(/`\/v1\/[^`]*`/g) || [];
  assert.ok(paths.length > 30, `only ${paths.length} API paths found`);
  for (const p of paths) {
    // query strings are built by qs() (URLSearchParams); what is left must be seg(<name>)
    const withoutQuery = p.replace(/\$\{qs\((?:\{[^`]*?\}|[a-z]+)\)\}`$/, "`");
    for (const hole of withoutQuery.match(/\$\{[^}]*\}/g) || []) {
      assert.ok(/^\$\{seg\([a-zA-Z]+\)\}$/.test(hole), `unencoded value ${hole} in ${p}`);
    }
  }
});

test("demo controls are only shown in demo mode", () => {
  const callers = sources.filter(({ file, text }) => file !== path.join("lib", "api.ts") && /api\.(seedDemo|seedPlatformDemo|prunePlatforms)\(/.test(text));
  assert.equal(callers.length, 3);
  for (const { file, text } of callers) {
    assert.ok(text.includes("const demoMode = useDemoMode();"), `${file} offers demo data without asking for demo mode`);
    assert.ok(/\{(platform && )?demoMode (\?|&&)/.test(text), `${file} does not hide its demo control`);
  }
});

test("the report form promises nothing the installation may not do", () => {
  const { text } = sources.find((s) => s.file === path.join("app", "p", "[slug]", "report", "page.tsx"));
  assert.doesNotMatch(text, /已收到通知|會收到通知/); // a LINE group may not be bound
  assert.match(text, /email_notifications === true/); // no SMTP, no e-mail field, no subscription
  assert.match(text, /notify_opt_in: subscribed &&/);
});

test("the home page does not promise an instant notification", () => {
  const { text } = sources.find((s) => s.file === path.join("app", "page.tsx"));
  assert.doesNotMatch(text, /即時通知|立即通知|會收到通知/); // a LINE group may not be bound
});
