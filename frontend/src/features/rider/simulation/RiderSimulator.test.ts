import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { Fleet } from "@/features/rider/simulation/Fleet";
import { distanceMeters } from "@/features/rider/simulation/geo";
import { RiderSimulator } from "@/features/rider/simulation/RiderSimulator";
import type { RiderActor } from "@/features/session/actor";
import type { Location, RiderLocationUpdate } from "@/types/api";

const START = { lat: 28.6, lng: 77.2 };
/** About 1.1 kilometres north of the start. */
const TARGET = { label: "Restaurant", location: { lat: 28.61, lng: 77.2 } };

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

/** Confirms a position, as the backend does. */
const confirm = ({ lat, lng }: Location): RiderLocationUpdate => ({
  rider_id: "rider",
  lat,
  lng,
  recorded_at: new Date().toISOString(),
});

/** Creates a simulator with a backend that answers at once. */
function create() {
  const send = vi.fn((location: Location, signal: AbortSignal) =>
    signal.aborted
      ? Promise.reject(new Error("aborted"))
      : Promise.resolve(confirm(location)),
  );
  const simulator = new RiderSimulator({
    start: START,
    intervalMs: 5_000,
    metersPerStep: 200,
    send,
  });
  return { simulator, send };
}

/** Lets time pass. */
const wait = (milliseconds: number) => vi.advanceTimersByTimeAsync(milliseconds);

test("nothing is sent before the start", async () => {
  const { send } = create();
  await wait(60_000);
  expect(send).not.toHaveBeenCalled();
});

test("a position is sent at once and then every five seconds", async () => {
  const { simulator, send } = create();
  simulator.start();
  await wait(0);
  expect(send).toHaveBeenCalledTimes(1);
  await wait(20_000);
  expect(send).toHaveBeenCalledTimes(5);
});

test("starting twice does not send twice as often", async () => {
  const { simulator, send } = create();
  simulator.start();
  simulator.start();
  simulator.pause();
  simulator.start();
  simulator.start();
  await wait(2_000);
  // Between two messages, when no request is on its way.
  simulator.start();
  expect(vi.getTimerCount()).toBe(1);
  await wait(18_000);
  expect(send).toHaveBeenCalledTimes(5);
});

test("pausing stops the messages, and starting continues them", async () => {
  const { simulator, send } = create();
  simulator.start();
  await wait(5_000);
  simulator.pause();
  await wait(60_000);
  expect(send).toHaveBeenCalledTimes(2);
  expect(simulator.getState().status).toBe("paused");
  expect(vi.getTimerCount()).toBe(0);

  simulator.start();
  await wait(0);
  expect(send).toHaveBeenCalledTimes(3);
});

test("a slow backend never gets two requests at once", async () => {
  const { simulator, send } = create();
  let running = 0;
  let most = 0;
  send.mockImplementation(async (location) => {
    most = Math.max(most, ++running);
    await new Promise((resolve) => setTimeout(resolve, 12_000));
    running--;
    return confirm(location);
  });
  simulator.start();
  // Impatient clicks in the middle of a request.
  await wait(1_000);
  simulator.pause();
  simulator.start();
  simulator.jumpTo({ lat: 28.7, lng: 77.3 });
  await wait(47_000);
  expect(most).toBe(1);
  expect(send).toHaveBeenCalledTimes(4);
});

test("a time is only shown as confirmed if the backend has confirmed it", async () => {
  const { simulator, send } = create();
  let answer!: (update: RiderLocationUpdate) => void;
  send.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
  simulator.start();
  await wait(3_000);
  expect(simulator.getState().confirmed).toBeNull();

  answer({ ...confirm(START), recorded_at: "2026-01-01T10:00:00Z" });
  await wait(0);
  expect(simulator.getState().confirmed?.recorded_at).toBe("2026-01-01T10:00:00Z");

  send.mockRejectedValueOnce(new Error("offline"));
  await wait(5_000);
  // The failure is visible, and the old time stays.
  expect(simulator.getState().problem).not.toBeNull();
  expect(simulator.getState().confirmed?.recorded_at).toBe("2026-01-01T10:00:00Z");

  await wait(5_000);
  expect(simulator.getState().problem).toBeNull();
});

test("the rider rides to the target in steps and stays there", async () => {
  const { simulator, send } = create();
  simulator.rideTo(TARGET);
  await wait(0);
  // The first message only says where the rider is.
  expect(send.mock.lastCall![0]).toEqual(START);
  await wait(5_000);
  expect(distanceMeters(START, send.mock.lastCall![0])).toBeCloseTo(200, 0);

  await wait(30_000);
  expect(simulator.getState()).toMatchObject({
    position: TARGET.location,
    destination: null,
    status: "running",
  });
  const count = send.mock.calls.length;
  await wait(5_000);
  // The phone of a waiting rider continues to report.
  expect(send).toHaveBeenCalledTimes(count + 1);
  expect(send.mock.lastCall![0]).toEqual(TARGET.location);
});

test("a rider whose message failed does not move on", async () => {
  const { simulator, send } = create();
  simulator.rideTo(TARGET);
  await wait(0);
  send.mockRejectedValueOnce(new Error("offline"));
  await wait(5_000);
  expect(simulator.getState().position).toEqual(START);
  await wait(5_000);
  expect(distanceMeters(START, simulator.getState().position)).toBeCloseTo(200, 0);
});

test("a place chosen on the map is sent at once, without a second timer", async () => {
  const { simulator, send } = create();
  simulator.start();
  await wait(1_000);
  simulator.jumpTo({ lat: 28.65, lng: 77.25 });
  await wait(0);
  expect(send.mock.lastCall![0]).toEqual({ lat: 28.65, lng: 77.25 });
  expect(vi.getTimerCount()).toBe(1);

  // While paused, only the marker moves.
  simulator.pause();
  simulator.jumpTo({ lat: 28.66, lng: 77.26 });
  await wait(20_000);
  expect(send).toHaveBeenCalledTimes(2);
  expect(simulator.getState().position).toEqual({ lat: 28.66, lng: 77.26 });
});

test("a rider whose ride is cancelled stays there, and keeps sending", async () => {
  const { simulator, send } = create();
  simulator.start();
  simulator.rideTo(TARGET);
  await wait(10_000);
  simulator.halt();
  const { position, destination, status } = simulator.getState();
  expect(destination).toBeNull();
  expect(status).toBe("running");
  expect(distanceMeters(position, TARGET.location)).toBeGreaterThan(100);

  send.mockClear();
  await wait(10_000);
  expect(send).toHaveBeenCalledTimes(2);
  expect(simulator.getState().position).toEqual(position);
});

test("stopping ends the timer and the request on its way", async () => {
  const { simulator, send } = create();
  let signal: AbortSignal | undefined;
  send.mockImplementation((location, given) => {
    signal = given;
    return new Promise((resolve) => setTimeout(() => resolve(confirm(location)), 2_000));
  });
  simulator.start();
  await wait(1_000);
  simulator.stop();
  expect(signal!.aborted).toBe(true);
  await wait(60_000);
  expect(send).toHaveBeenCalledTimes(1);
  // The late answer has no effect any more.
  expect(simulator.getState()).toMatchObject({ status: "paused", confirmed: null });
});

test("a known position is taken over only before the first start", async () => {
  const { simulator } = create();
  simulator.adopt({ lat: 28.7, lng: 77.3 });
  expect(simulator.getState().position).toEqual({ lat: 28.7, lng: 77.3 });
  simulator.start();
  await wait(0);
  simulator.adopt(START);
  expect(simulator.getState().position).toEqual({ lat: 28.7, lng: 77.3 });
});

test("a fleet has exactly one simulator for each rider", () => {
  const fleet = new Fleet({ intervalMs: 5_000, speedKmh: 72 });
  const rider = (id: string) => ({ id }) as RiderActor;
  const first = fleet.get(rider("a"), 0, START);
  expect(fleet.get(rider("a"), 0, START)).toBe(first);
  const second = fleet.get(rider("b"), 1, START);
  expect(second).not.toBe(first);
  expect(second.getState().position).not.toEqual(first.getState().position);
});
