"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { lib } = require("./ts-loader.cjs");
const { outsideCounty } = lib("countyArea.ts");

// about 20 km square around 24.0, 121.0
const box = [[[120.9, 23.9], [121.1, 23.9], [121.1, 24.1], [120.9, 24.1], [120.9, 23.9]]];

test("only a position clearly beyond the outline is outside", () => {
  assert.equal(outsideCounty(box, 24, 121), false);
  assert.equal(outsideCounty(box, 25.0613, 121.6408), true);
  assert.equal(outsideCounty(box, 24, 121.104), false); // about 400 m
  assert.equal(outsideCounty(box, 24, 121.107), true); // about 700 m
});

test("without an outline nothing is outside; islands and unclosed rings work", () => {
  for (const none of [null, undefined, []]) assert.equal(outsideCounty(none, 25, 121.5), false);
  const island = [[121.5, 24], [121.6, 24], [121.6, 24.1], [121.5, 24.1]];
  assert.equal(outsideCounty([...box, island], 24.05, 121.55), false);
  assert.equal(outsideCounty([...box, island], 24.05, 121.3), true);
});
