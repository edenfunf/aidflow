"use strict";

// Lets the node:test files load the app's TypeScript modules directly, with
// no build step and no dependency: Node 24 strips the type annotations itself;
// this hook only supplies what the bundler normally does for imports — the
// "@/…" alias and the missing ".ts" extension.

const fs = require("node:fs");
const path = require("node:path");
const { registerHooks } = require("node:module");
const { pathToFileURL, fileURLToPath } = require("node:url");

const ROOT = path.resolve(__dirname, "..");

registerHooks({
  resolve(specifier, context, nextResolve) {
    let target = null;
    if (specifier.startsWith("@/")) target = path.join(ROOT, specifier.slice(2));
    else if (specifier.startsWith(".") && context.parentURL && context.parentURL.startsWith("file:")) {
      target = path.resolve(path.dirname(fileURLToPath(context.parentURL)), specifier);
    }
    if (target && !path.extname(target) && fs.existsSync(`${target}.ts`)) {
      // the app's modules use import/export: say so instead of letting Node guess
      return { ...nextResolve(pathToFileURL(`${target}.ts`).href, context), format: "module-typescript" };
    }
    return nextResolve(specifier, context);
  },
});

module.exports = { ROOT, lib: (name) => require(path.join(ROOT, "lib", name)) };
