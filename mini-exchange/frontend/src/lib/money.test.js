import { test } from "node:test";
import assert from "node:assert/strict";
import { centsToInput, formatCents, parseDollarsToCents } from "./money.js";

test("parses dollars to integer cents without float error", () => {
  assert.equal(parseDollarsToCents("0.29"), 29);
  assert.equal(parseDollarsToCents("1.15"), 115); // 1.15*100 = 114.99999 in floats
  assert.equal(parseDollarsToCents("100"), 10000);
  assert.equal(parseDollarsToCents("100.5"), 10050);
  assert.equal(parseDollarsToCents("$1,234.05"), 123405);
  assert.equal(parseDollarsToCents(".75"), 75);
  assert.equal(parseDollarsToCents(" 7. "), 700);
});

test("rejects invalid prices", () => {
  for (const bad of ["", "abc", "1.234", "-5", "1e3", "1..2", "12.3.4", "99999999"]) {
    assert.equal(parseDollarsToCents(bad), null, bad);
  }
});

test("formats cents", () => {
  assert.equal(formatCents(123456), "1,234.56");
  assert.equal(formatCents(5, { symbol: true }), "$0.05");
  assert.equal(formatCents(null), "—");
  assert.equal(centsToInput(10050), "100.50");
});
