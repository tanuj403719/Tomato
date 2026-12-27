import { expect, test } from "vitest";
import { readTrackingEvent } from "@/features/tracking/trackingEvents";

const STATE = {
  order_id: "order-1",
  status: "PICKED_UP",
  payment_status: "SUCCEEDED",
  dispatch_status: "ASSIGNED",
  cancellation_reason: null,
  rider_id: "rider-1",
  rider_location: { lat: 28.6, lng: 77.2, recorded_at: "2026-01-01T10:00:00Z" },
  rider_online: true,
  updated_at: "2026-01-01T10:00:00Z",
};

/** Reads an event about order-1. */
const read = (name: string, data: unknown) =>
  readTrackingEvent(
    { name, data: typeof data === "string" ? data : JSON.stringify(data) },
    "order-1",
  );

test("the three kinds of state are understood", () => {
  expect(read("snapshot", STATE)).toEqual({
    kind: "state",
    state: STATE,
    isFinal: false,
  });
  expect(read("tracking_update", STATE)).toMatchObject({ isFinal: false });
  const delivered = { ...STATE, status: "DELIVERED", rider_location: null };
  expect(read("completed", delivered)).toMatchObject({ isFinal: true });
});

test("the server can report a problem or the end", () => {
  expect(read("tracking_unavailable", {})).toEqual({ kind: "problem" });
  expect(read("closed", { reason: "token_expired" })).toEqual({
    kind: "closed",
    reason: "token_expired",
  });
});

test.each([
  ["no JSON", "{oops"],
  ["a list", []],
  ["another order", { ...STATE, order_id: "order-2" }],
  ["an unknown status", { ...STATE, status: "EATEN" }],
  ["a latitude that is a text", { ...STATE, rider_location: { lat: "28", lng: 77 } }],
  [
    "a latitude beyond the pole",
    { ...STATE, rider_location: { ...STATE.rider_location, lat: 123 } },
  ],
  ["no date", { ...STATE, updated_at: "yesterday" }],
])("%s is ignored", (_name, data) => {
  expect(read("tracking_update", data)).toBeNull();
});

test("an event with an unknown name is ignored", () => {
  expect(read("advertisement", STATE)).toBeNull();
});
