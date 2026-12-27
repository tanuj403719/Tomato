import { expect, test } from "vitest";
import { createFleetPoints } from "@/features/operations/fleetPoints";
import type { FleetRider } from "@/types/operations";

const rider: FleetRider = {
  id: "rider",
  name: "Demo Rider 1",
  capacity: 3,
  active_orders: 2,
  free_capacity: 1,
  open_offers: 0,
  is_online: true,
  location: { lat: 28.6, lng: 77 },
  last_seen_at: "2026-12-27T10:00:00Z",
};

/** Returns the sign of a rider on the map, or undefined if there is none. */
function pointOf(changes: Partial<FleetRider>, isStale = false) {
  return createFleetPoints({
    riders: [{ ...rider, ...changes }],
    orders: [],
    restaurants: [],
    nameOf: () => "Demo Customer 1",
    isStale,
  })[0];
}

test("the sign of a rider shows the load, and a ring for an open offer", () => {
  expect(pointOf({})).toMatchObject({
    detail: "Online, 2 of 3 orders",
    count: 2,
    hasRing: false,
    isOld: false,
  });
  expect(pointOf({ open_offers: 1 })).toMatchObject({
    detail: "Online, 2 of 3 orders, 1 open offer",
    hasRing: true,
  });
});

test("a position only counts as current if somebody has just confirmed it", () => {
  expect(pointOf({ is_online: false })?.isOld).toBe(true);
  // Redis does not answer: not online, but not offline either.
  expect(pointOf({ is_online: null })).toMatchObject({
    isOld: true,
    detail: expect.stringMatching(/^Presence unknown/) as string,
  });
  // The backend has not answered for a while, so its last answer proves nothing any more.
  expect(pointOf({}, true)?.isOld).toBe(true);
  expect(pointOf({}, true)?.detail).not.toMatch(/^Online/);
});

test("nobody gets an invented place", () => {
  expect(pointOf({ location: null })).toBeUndefined();
});
