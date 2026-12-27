import { expect, test } from "vitest";
import {
  formatCountdown,
  formatDuration,
  formatMilliseconds,
  formatMoney,
  formatNumber,
  shortId,
} from "@/lib/format";
import { createUuid } from "@/lib/uuid";

test.each([
  [-5_000, "0 s"],
  [59_999, "59 s"],
  [60_000, "1 min"],
  [3_600_000, "1 h 0 min"],
  [7_199_000, "1 h 59 min"],
  [49 * 3_600_000, "2 days"],
])("a duration of %i ms is %s", (milliseconds, text) => {
  expect(formatDuration(milliseconds)).toBe(text);
});

test.each([
  [3.34, "3.3 ms"],
  [127.4, "127 ms"],
  [4_770, "4.8 s"],
  [180_000, "3 min"],
])("a measured duration of %f ms is %s", (milliseconds, text) => {
  expect(formatMilliseconds(milliseconds)).toBe(text);
});

test("rounding must not make a measured result look better", () => {
  // With one decimal, 5.98 orders per second would have become 6, which is the planned number.
  expect(formatNumber(5.98)).toBe("5.98");
  expect(formatNumber(51_236)).toBe("51,236");
});

test("a countdown shows every second", () => {
  expect([5, 60, 119].map(formatCountdown)).toEqual(["5 s", "1 min 0 s", "1 min 59 s"]);
});

test("amounts always have two decimals", () => {
  expect(formatMoney(349)).toBe("₹349.00");
  expect(formatMoney(0.5)).toBe("₹0.50");
});

test("an ID is shortened for people", () => {
  expect(shortId("3fa85f64-5717-4562-b3fc-2c963f66afa6")).toBe("#3FA85F");
});

test("every UUID is different and has the standard form", () => {
  const ids = Array.from({ length: 1000 }, createUuid);
  expect(new Set(ids).size).toBe(1000);
  for (const id of ids) {
    expect(id).toMatch(
      /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/,
    );
  }
});
