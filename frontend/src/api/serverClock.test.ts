import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { ServerClock } from "@/api/serverClock";

const NOW = Date.parse("2026-01-01T10:00:00Z");

beforeEach(() => {
  vi.useFakeTimers({ now: NOW });
});

afterEach(() => {
  vi.useRealTimers();
});

test("without any answer, both clocks count as equal", () => {
  const clock = new ServerClock();
  clock.observe(undefined);
  clock.observe("no date");
  expect(clock.toServerTime()).toBe(NOW);
});

test("a computer that is two minutes slow still shows the right countdown", () => {
  const clock = new ServerClock();
  clock.observe("Thu, 01 Jan 2026 10:02:00 GMT");
  const expiresAt = Date.parse("2026-01-01T10:02:30Z");
  expect(expiresAt - clock.toServerTime()).toBe(30_000);
});

test("a slow answer does not make the estimate worse", () => {
  const clock = new ServerClock();
  clock.observe("Thu, 01 Jan 2026 10:00:00 GMT");
  // This answer was written at 10:00:01 and needed four seconds to arrive.
  vi.setSystemTime(NOW + 5_000);
  clock.observe("Thu, 01 Jan 2026 10:00:01 GMT");
  expect(clock.offsetMs).toBe(0);
});
