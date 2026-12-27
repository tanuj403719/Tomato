import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { completeDelivery } from "@/features/scenarios/definitions/completeDelivery";
import { concurrentAcceptance } from "@/features/scenarios/definitions/concurrentAcceptance";
import { duplicateRefund } from "@/features/scenarios/definitions/duplicateRefund";
import { multipleActors } from "@/features/scenarios/definitions/multipleActors";
import { nearTimeout } from "@/features/scenarios/definitions/nearTimeout";
import { restaurantRejection } from "@/features/scenarios/definitions/restaurantRejection";
import { restaurantTimeout } from "@/features/scenarios/definitions/restaurantTimeout";
import { duplicateOrder } from "@/features/scenarios/definitions/duplicateOrder";
import { finishOpenOrders } from "@/features/scenarios/definitions/finishOpenOrders";
import { nearbyRiders } from "@/features/scenarios/definitions/nearbyRiders";
import { offerTimeout } from "@/features/scenarios/definitions/offerTimeout";
import { offlineRider } from "@/features/scenarios/definitions/offlineRider";
import { riderCapacity } from "@/features/scenarios/definitions/riderCapacity";
import { countChecks } from "@/features/scenarios/runTexts";
import {
  wasBlocked,
  type RunState,
  type ScenarioDefinition,
} from "@/features/scenarios/scenario";
import type { ScenarioWorld } from "@/features/scenarios/ScenarioRun";
import { ScenarioRunner } from "@/features/scenarios/ScenarioRunner";
import { findScenario, scenarios } from "@/features/scenarios/scenarios";
import { startFakeBackend, type FakeBackend } from "@/test/fakeBackend";
import { startFakeDispatcher, type FakeDispatcher } from "@/test/fakeDispatcher";
import { createWorld } from "@/test/scenarioWorld";

/*
 * The twelve real scenarios with a small backend in memory. The clock is a fake one, so a minute of
 * waiting takes no time here. That the REAL backend behaves in the same way is checked by the
 * end-to-end tests in a browser.
 */

let backend: FakeBackend;
let dispatcher: FakeDispatcher;
let world: ScenarioWorld;
let runner: ScenarioRunner;

beforeEach(() => {
  vi.useFakeTimers();
  backend = startFakeBackend();
  // Answers need some time, as in reality. Otherwise nothing could happen at the same moment.
  backend.latencyMs = 10;
  world = createWorld(backend);
  runner = new ScenarioRunner(world);
  dispatcher = startFakeDispatcher(backend);
});

afterEach(() => {
  vi.useRealTimers();
  sessionStorage.clear();
});

/** Plays a scenario to its end, and returns what the page would show. */
async function play(scenario: ScenarioDefinition): Promise<RunState> {
  const done = runner.start(scenario);
  let isOver = false;
  void done.then(() => (isOver = true));
  // Small steps, so that a finished run does not wait for its time limit.
  for (let second = 0; !isOver && second <= scenario.maximumSeconds; second += 1) {
    await vi.advanceTimersByTimeAsync(1_000);
  }
  expect(await done).toBe(true);
  return runner.getState()!;
}

/** Returns a value that the run has shown. */
const fact = (run: RunState, name: string) =>
  run.facts.find((entry) => entry.name === name)?.value;

/** Returns the title of the step that has failed. */
const failedStep = (run: RunState) =>
  run.steps.find(({ status }) => status === "FAILED")?.title;

describe("with a backend that follows its rules", () => {
  test.each(scenarios.map((scenario) => [scenario.name, scenario] as const))(
    "%s passes, and leaves no rider with an order",
    async (_name, scenario) => {
      const run = await play(scenario);

      expect(run.problem).toBeNull();
      expect(run.status).toBe("SUCCEEDED");
      expect(run.steps.every(({ status }) => status === "SUCCEEDED")).toBe(true);
      const { passed, total } = countChecks(run);
      expect(passed).toBe(total);
      expect(total).toBeGreaterThanOrEqual(run.steps.length);
      // Everybody is free again, so the next scenario can start.
      for (const { id } of world.riders) expect(backend.countActive(id)).toBe(0);
      expect(backend.orders.map(({ id }) => id)).toEqual(run.orders.map(({ id }) => id));
    },
  );

  test("all twelve can be played one after the other in the same demo", async () => {
    for (const scenario of scenarios) {
      expect((await play(scenario)).problem).toBeNull();
    }
    // An unpaid order never reaches dispatch. One stays in a kitchen, as its scenario says. All
    // others were delivered, or cancelled and refunded.
    const open = backend.orders.filter(({ status }) => status !== "DELIVERED");
    const cancelled = open.filter(({ status }) => status === "CANCELLED");
    expect(cancelled).toHaveLength(5);
    expect(cancelled.every((order) => order.payment_status === "REFUNDED")).toBe(true);
    const rest = open.filter(({ status }) => status !== "CANCELLED");
    expect(rest.map(({ status }) => status)).toEqual(["PLACED", "PLACED", "ACCEPTED"]);
  });

  test("the complete delivery goes through every status and moves the rider", async () => {
    const run = await play(completeDelivery);

    const [order] = backend.orders;
    expect(backend.history.get(order!.id)!.map(({ status }) => status)).toEqual([
      "PLACED",
      "ACCEPTED",
      "READY",
      "PICKED_UP",
      "DELIVERED",
    ]);
    // The rider really rode to the customer, and did not only claim it.
    const rider = backend.positions.get(order!.rider_id!)!;
    expect(rider.lat).toBeCloseTo(order!.delivery_location.lat, 5);
    expect(rider.lng).toBeCloseTo(order!.delivery_location.lng, 5);
    expect(run.steps).toHaveLength(16);
  });

  test("three riders accept in the same moment, with three different tokens", async () => {
    const run = await play(concurrentAcceptance);

    const attempts = backend.received("POST", /accept$/);
    // Three at once, and the two losers once more.
    expect(attempts).toHaveLength(5);
    expect(new Set(attempts.slice(0, 3).map(({ token }) => token)).size).toBe(3);
    expect(fact(run, "Winner")).toBe("Demo Rider 1");
    expect(fact(run, "Demo Rider 1")).toBe("HTTP 200: got the order");
    expect(fact(run, "Demo Rider 2")).toBe(
      "HTTP 409: Order was already assigned to a rider",
    );
  });

  test("the offer really gets 30 seconds, and nothing shortens the wait", async () => {
    const startedAt = Date.now();
    const run = await play(offerTimeout);

    expect(Date.now() - startedAt).toBeGreaterThan(30_000);
    expect(fact(run, "Lifetime of the offer")).toBe("30 s");
    const [first, second] = backend.offers;
    expect(first!.isAccepted).toBe(false);
    expect(second!.isAccepted).toBe(true);
    expect(second!.rider_id).not.toBe(first!.rider_id);
    expect(Date.parse(second!.offered_at)).toBeGreaterThan(Date.parse(first!.expires_at));
  });

  test("the silent rider is offline only after a full minute", async () => {
    const run = await play(offlineRider);

    const step = run.steps.find(({ title }) => title.startsWith("Wait until"))!;
    expect(step.finishedAt! - step.startedAt!).toBeGreaterThan(50_000);
    expect(Number.parseFloat(fact(run, "Found offline after")!)).toBeGreaterThanOrEqual(
      1,
    );
    const asked = backend.offers.map(({ rider_id }) => rider_id);
    expect(asked).not.toContain(world.riders[0]!.id);
  });

  test("the full rider is not asked for the fourth order, but for the fifth", async () => {
    await play(riderCapacity);

    const [busy] = world.riders;
    /** Whether the first rider was asked for an order. */
    const wasAsked = (index: number) =>
      backend.offers.some(
        ({ order_id, rider_id }) =>
          order_id === backend.orders[index]!.id && rider_id === busy!.id,
      );
    expect([0, 1, 2, 3, 4].map(wasAsked)).toEqual([true, true, true, false, true]);
  });

  test("eight requests with two keys lead to two orders", async () => {
    const run = await play(duplicateOrder);

    expect(backend.received("POST", /^\/api\/orders$/)).toHaveLength(8);
    expect(fact(run, "Requests sent")).toBe("8");
    expect(fact(run, "Orders stored")).toBe("2");
    expect(fact(run, "Order of the first request")).toBe(backend.orders[0]!.id);
    expect(fact(run, "Order of the second request")).toBe(backend.orders[0]!.id);
    expect(fact(run, "Order of all copies")).toBe(backend.orders[1]!.id);
  });

  test("the measured distances belong to the stored positions", async () => {
    const run = await play(nearbyRiders);
    expect(fact(run, "Demo Rider 1")).toBe("600 m in a straight line, inside");
    expect(fact(run, "Demo Rider 2")).toBe("1.50 km in a straight line, inside");
    expect(fact(run, "Demo Rider 3")).toBe("4.00 km in a straight line, outside");
  });

  test("with one offer at a time, the nearest rider is asked first", async () => {
    dispatcher.batchSize = 1;
    for (const scenario of [
      completeDelivery,
      offerTimeout,
      riderCapacity,
      nearbyRiders,
    ]) {
      expect((await play(scenario)).problem).toBeNull();
    }
  });
});

describe("with a backend that breaks a rule, the scenario fails", () => {
  test("two riders get the same order", async () => {
    backend.mistakes.add("two-winners");
    const run = await play(concurrentAcceptance);
    expect(failedStep(run)).toBe("Verify that exactly one rider was successful");
    expect(run.problem).toContain("3 successful, 0 refused");
  });

  test("the server asks only one rider at a time, so there is no race to show", async () => {
    dispatcher.batchSize = 1;
    const run = await play(concurrentAcceptance);
    expect(failedStep(run)).toBe(
      "Wait until all three riders are asked at the same time",
    );
    expect(run.problem).toContain("Set DISPATCH_OFFER_BATCH_SIZE=3");
  });

  test("offers never expire", async () => {
    dispatcher.offerSeconds = 3_600;
    const run = await play(offerTimeout);
    expect(failedStep(run)).toBe("Nobody answers until the offer expires");
    expect(run.problem).toContain("not finished within 60 seconds");
  });

  test("riders are asked although they are offline", async () => {
    backend.mistakes.add("asks-offline");
    const run = await play(offlineRider);
    expect(failedStep(run)).toBe("Verify who is asked");
  });

  test("a full rider is asked again", async () => {
    backend.mistakes.add("ignores-capacity");
    const run = await play(riderCapacity);
    expect(failedStep(run)).toBe("A fourth order goes to somebody else");
  });

  test("the idempotency key is forgotten", async () => {
    backend.mistakes.add("forgets-keys");
    const run = await play(duplicateOrder);
    expect(failedStep(run)).toBe("Send exactly the same request again");
  });

  test("riders are asked although they are too far away", async () => {
    backend.mistakes.add("ignores-distance");
    const run = await play(nearbyRiders);
    expect(failedStep(run)).toBe("Verify who is asked");
    expect(run.problem).toContain("Demo Rider 3 is not asked");
  });

  test.each([
    ["accepts-late", restaurantTimeout],
    ["accepts-late", nearTimeout],
    ["forgets-refunds", restaurantTimeout],
    ["forgets-refunds", restaurantRejection],
    ["dispatches-cancelled", restaurantRejection],
    ["refunds-twice", duplicateRefund],
    ["mixes-customers", multipleActors],
  ] as const)("the mistake %s is noticed", async (mistake, scenario) => {
    backend.mistakes.add(mistake);
    const run = await play(scenario);
    expect(run.status).toBe("FAILED");
    expect(run.problem).not.toBeNull();
  });

  test("the restaurant timeout waits for the real deadline", async () => {
    const startedAt = Date.now();
    expect((await play(restaurantTimeout)).problem).toBeNull();
    expect(Date.now() - startedAt).toBeGreaterThan(120_000);
  });

  test("nobody looks for a rider", async () => {
    vi.spyOn(dispatcher, "step").mockImplementation(() => {});
    const run = await play(completeDelivery);
    expect(failedStep(run)).toBe("Wait for the offers of the dispatch worker");
    expect(run.problem).toContain("The event is still in the outbox.");
  });
});

describe("the preconditions", () => {
  test("a stopped worker is found before anything is changed", async () => {
    backend.operations.workers["dispatch-worker"] = "SILENT";
    const run = await play(completeDelivery);
    expect(wasBlocked(run)).toBe(true);
    expect(run.problem).toContain("Dispatch worker: No heartbeat.");
    expect(backend.orders).toHaveLength(0);
    expect(backend.received("POST", /./)).toHaveLength(0);
  });

  test("an order that is waiting for a rider blocks the start, and an unpaid one does not", async () => {
    backend.addOrder();
    expect(wasBlocked(await play(nearbyRiders))).toBe(false);

    backend.addOrder({ status: "READY", paid_at: "2026-12-27T10:00:00Z" });
    const run = await play(nearbyRiders);
    expect(wasBlocked(run)).toBe(true);
    expect(run.problem).toContain("1 waiting for a rider, 0 with a rider.");
  });

  test("a demo that ends too soon blocks the start", async () => {
    runner = new ScenarioRunner({ ...world, endsAt: Date.now() + 60_000 });
    const run = await play(offlineRider);
    expect(wasBlocked(run)).toBe(true);
    expect(run.problem).toContain("Your demo lasts at least 4 more minutes");
  });
});

test("after a cancelled run, the open orders can be delivered without deleting anything", async () => {
  const done = runner.start(riderCapacity);
  // Two orders have a rider at this moment, and a third one may be waiting.
  await vi.advanceTimersByTimeAsync(4_000);
  runner.cancel();
  await done;
  backend.addOrder({ status: "READY", paid_at: "2026-12-27T10:00:00Z" });
  const before = backend.orders.length;
  expect(wasBlocked(await play(nearbyRiders))).toBe(true);

  const run = await play(finishOpenOrders);

  expect(run.problem).toBeNull();
  expect(backend.orders).toHaveLength(before);
  expect(
    backend.orders.every(({ status }) => status === "DELIVERED" || status === "PLACED"),
  ).toBe(true);
  expect(wasBlocked(await play(nearbyRiders))).toBe(false);
});

test("the definitions are complete, and their limits fit together", () => {
  expect(scenarios).toHaveLength(12);
  expect(new Set(scenarios.map(({ id }) => id)).size).toBe(12);
  for (const scenario of [...scenarios, finishOpenOrders]) {
    expect(findScenario(scenario.id)).toBe(scenario);
    expect(scenario.expectedSeconds).toBeLessThan(scenario.maximumSeconds);
    expect(scenario.lesson.length).toBeGreaterThan(0);
    for (const { limitSeconds } of scenario.createSteps()) {
      expect(limitSeconds).toBeLessThanOrEqual(scenario.maximumSeconds);
    }
    // Two runs never share their memory.
    expect(scenario.createSteps()[1]).not.toBe(scenario.createSteps()[1]);
  }
});
