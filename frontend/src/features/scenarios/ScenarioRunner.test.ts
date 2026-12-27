import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { listOrders, placeOrder, updateOrderStatus } from "@/api/orders";
import { createOrderBody, placeNewOrder } from "@/features/scenarios/blocks";
import { checkPreconditions } from "@/features/scenarios/preconditions";
import { readRunNote } from "@/features/scenarios/runNote";
import type { ScenarioDefinition, ScenarioStep } from "@/features/scenarios/scenario";
import type { ScenarioRun, ScenarioWorld } from "@/features/scenarios/ScenarioRun";
import { ScenarioRunner } from "@/features/scenarios/ScenarioRunner";
import { startFakeBackend, type FakeBackend } from "@/test/fakeBackend";
import { installFakeLocks } from "@/test/fakeLocks";
import { createWorld } from "@/test/scenarioWorld";

/*
 * Tests of the runner itself, with small scenarios made for one question each. The twelve real ones
 * have a file of their own.
 */

let backend: FakeBackend;
let world: ScenarioWorld;
let runner: ScenarioRunner;

beforeEach(() => {
  vi.useFakeTimers();
  backend = startFakeBackend();
  world = createWorld(backend);
  runner = new ScenarioRunner(world);
});

afterEach(() => {
  vi.useRealTimers();
  sessionStorage.clear();
});

/** Creates a scenario from its steps. */
function createScenario(
  steps: ScenarioStep[],
  changes: Partial<ScenarioDefinition> = {},
): ScenarioDefinition {
  return {
    id: "test",
    name: "Test",
    concept: "",
    description: "",
    expectedSeconds: 1,
    maximumSeconds: 60,
    preconditions: ["time"],
    afterCancelling: "",
    lesson: [],
    createSteps: () => steps,
    ...changes,
  };
}

/** Creates a step that does something and then has one correct check. */
function step(
  title: string,
  work: (run: ScenarioRun) => unknown = () => {},
  limitSeconds = 10,
): ScenarioStep {
  return {
    title,
    limitSeconds,
    work: async (run) => {
      await work(run);
      run.check("done", true, "");
    },
  };
}

/** Lists the states of all steps. */
const statuses = () => runner.getState()!.steps.map(({ status }) => status);

test("the steps run one after the other, and never at the same time", async () => {
  const events: string[] = [];
  const steps = ["one", "two", "three"].map((name, index) =>
    step(name, async (run) => {
      events.push(`${name} begins`);
      // The first step is the slowest. If they ran together, it would end last.
      await run.sleep(300 - index * 100);
      events.push(`${name} ends`);
    }),
  );
  const done = runner.start(createScenario(steps));

  await vi.advanceTimersByTimeAsync(100);
  expect(statuses()).toEqual(["RUNNING", "PENDING", "PENDING"]);
  await vi.advanceTimersByTimeAsync(1_000);

  expect(await done).toBe(true);
  expect(events).toEqual([
    "one begins",
    "one ends",
    "two begins",
    "two ends",
    "three begins",
    "three ends",
  ]);
  expect(statuses()).toEqual(["SUCCEEDED", "SUCCEEDED", "SUCCEEDED"]);
  const { status, startedAt, finishedAt } = runner.getState()!;
  expect(status).toBe("SUCCEEDED");
  expect(finishedAt! - startedAt).toBe(600);
});

test("a wrong check fails the run, and the steps after it are never done", async () => {
  const last = vi.fn<() => void>();
  await runner.start(
    createScenario([
      step("fine"),
      step("wrong", (run) => run.check("The sky is green", false, "It is blue.")),
      step("last", () => last()),
    ]),
  );

  expect(statuses()).toEqual(["SUCCEEDED", "FAILED", "CANCELLED"]);
  expect(last).not.toHaveBeenCalled();
  const { status, problem, steps } = runner.getState()!;
  expect(status).toBe("FAILED");
  expect(problem).toBe("The sky is green: this is not true. It is blue.");
  expect(steps[1]!.checks).toEqual([
    { label: "The sky is green", hasPassed: false, evidence: "It is blue." },
  ]);
  expect(steps[2]!.startedAt).toBeNull();
});

test("a step without a check is not a success, because it has proven nothing", async () => {
  await runner.start(
    createScenario([{ title: "Only waits", limitSeconds: 5, work: async () => {} }]),
  );
  expect(runner.getState()).toMatchObject({
    status: "FAILED",
    problem: "This step has checked nothing, so it proves nothing.",
  });
});

test("a refusal of the backend fails the step, in the words of the backend", async () => {
  await runner.start(
    createScenario([
      checkPreconditions(),
      step("cook without payment", async (run) => {
        const { id } = await placeNewOrder(run);
        await updateOrderStatus(run.restaurant.client, id, "ACCEPTED");
      }),
    ]),
  );

  const { problem, steps } = runner.getState()!;
  expect(problem).toBe("The backend refused. Order has not been paid");
  // The real answers are written down: who asked, for what, and the status.
  expect(steps[1]!.calls).toMatchObject([
    {
      who: "Demo Customer 1",
      method: "POST",
      path: "/api/orders",
      status: 201,
      refusal: null,
    },
    {
      who: "Delhi Spice Kitchen",
      method: "POST",
      status: 409,
      refusal: "Order has not been paid",
    },
  ]);
});

test("a step that takes too long fails, and its request is ended", async () => {
  backend.hold("GET", /^\/api\/orders$/);
  const done = runner.start(
    createScenario([
      step(
        "ask",
        (run) =>
          listOrders(run.customer.client, { statuses: [], cursor: null, limit: 1 }),
        5,
      ),
      step("never"),
    ]),
  );

  await vi.advanceTimersByTimeAsync(4_900);
  expect(runner.getState()!.status).toBe("RUNNING");
  await vi.advanceTimersByTimeAsync(200);
  await done;

  expect(runner.getState()).toMatchObject({
    status: "FAILED",
    problem: "This step was not finished within 5 seconds.",
  });
  expect(statuses()).toEqual(["FAILED", "CANCELLED"]);
});

test("waiting for an answer ends at the limit, and says what the last answer was", async () => {
  const read = vi.fn(() => Promise.resolve(2));
  const done = runner.start(
    createScenario([
      step(
        "wait",
        (run) =>
          run.until({
            label: "Waiting for three",
            read,
            isDone: (count) => count === 3,
            describe: (count) => `${count} of 3.`,
          }),
        10,
      ),
    ]),
  );
  await vi.advanceTimersByTimeAsync(3_500);
  expect(runner.getState()!.waiting).toEqual({
    label: "Waiting for three",
    endsAt: null,
    latest: "2 of 3.",
  });
  await vi.advanceTimersByTimeAsync(60_000);
  await done;

  expect(runner.getState()!.problem).toBe(
    "This step was not finished within 10 seconds. Last answer: 2 of 3.",
  );
  // Once a second, and not once more after the end.
  expect(read).toHaveBeenCalledTimes(10);
});

test("a short failure of the network does not end a wait, but a refusal does", async () => {
  /** Asks for the orders until there is an answer. */
  const wait = (title: string) =>
    step(title, (run) =>
      run.until({
        label: "Waiting",
        read: () =>
          listOrders(run.customer.client, { statuses: [], cursor: null, limit: 1 }),
        isDone: () => true,
        describe: () => "",
      }),
    );
  backend.disturb("GET", /orders/, { kind: "lost-request" });
  const first = runner.start(createScenario([wait("network")]));
  await vi.advanceTimersByTimeAsync(2_000);
  await first;
  expect(runner.getState()!.status).toBe("SUCCEEDED");

  backend.disturb("GET", /orders/, { kind: "answer", status: 403, detail: "No." });
  const second = runner.start(createScenario([wait("refusal")]));
  await vi.advanceTimersByTimeAsync(2_000);
  await second;
  expect(runner.getState()).toMatchObject({
    status: "FAILED",
    problem: "The backend refused. No.",
  });
});

test("the whole scenario has a limit too, however short its steps are", async () => {
  const steps = Array.from({ length: 5 }, (_, index) =>
    step(`step ${index}`, (run) => run.sleep(3_000), 4),
  );
  const done = runner.start(createScenario(steps, { maximumSeconds: 7 }));
  await vi.advanceTimersByTimeAsync(20_000);
  await done;

  expect(statuses()).toEqual([
    "SUCCEEDED",
    "SUCCEEDED",
    "FAILED",
    "CANCELLED",
    "CANCELLED",
  ]);
  expect(runner.getState()!.problem).toBe(
    "The whole scenario was not finished within 7 seconds.",
  );
});

test("cancelling stops all further requests, but keeps what the backend has stored", async () => {
  const done = runner.start(
    createScenario([
      checkPreconditions(),
      step("order", placeNewOrder),
      step("wait", (run) => run.sleep(5_000)),
      step("order again", placeNewOrder),
    ]),
  );
  await vi.advanceTimersByTimeAsync(1_000);
  runner.cancel();
  await done;
  await vi.advanceTimersByTimeAsync(60_000);

  expect(statuses()).toEqual(["SUCCEEDED", "SUCCEEDED", "CANCELLED", "CANCELLED"]);
  expect(runner.getState()).toMatchObject({
    status: "CANCELLED",
    problem: "You cancelled this run.",
    orders: [{ id: backend.orders[0]!.id, customerNumber: 1 }],
  });
  expect(backend.received("POST", /^\/api\/orders$/)).toHaveLength(1);
  expect(backend.orders).toHaveLength(1);
});

test("an answer that arrives after cancelling changes nothing", async () => {
  const release = backend.hold("POST", /^\/api\/orders$/);
  const done = runner.start(
    createScenario([checkPreconditions(), step("order", placeNewOrder)]),
  );
  await vi.advanceTimersByTimeAsync(100);
  runner.cancel();
  await done;
  const ended = runner.getState();

  release();
  await vi.advanceTimersByTimeAsync(1_000);

  expect(runner.getState()).toBe(ended);
  expect(ended!.orders).toEqual([]);
});

test("a step that ignores the end cannot send anything any more", async () => {
  let isOver = false;
  const done = runner.start(
    createScenario([
      checkPreconditions(),
      step("stubborn", async (run) => {
        // Not `run.sleep`, so it does not notice that the run has ended.
        await new Promise((resolve) => setTimeout(resolve, 1_000));
        isOver = true;
        await placeOrder(run.customer.client, createOrderBody(run), "key");
      }),
    ]),
  );
  await vi.advanceTimersByTimeAsync(500);
  runner.cancel();
  await done;
  expect(isOver).toBe(false);
  await vi.advanceTimersByTimeAsync(1_000);

  expect(isOver).toBe(true);
  expect(backend.orders).toHaveLength(0);
  expect(runner.getState()!.status).toBe("CANCELLED");
});

test("two quick clicks start only one run", async () => {
  const scenario = createScenario([checkPreconditions(), step("order", placeNewOrder)]);
  const results = [runner.start(scenario), runner.start(scenario)];
  await vi.advanceTimersByTimeAsync(1_000);

  expect(await Promise.all(results)).toEqual([true, false]);
  expect(backend.orders).toHaveLength(1);
});

test("while another tab plays a scenario, this one cannot start any", async () => {
  const otherTab = installFakeLocks().forTab("other-tab");
  let finish = () => {};
  const other = otherTab.request(
    `tomato-live:scenario:${world.sessionId}`,
    { ifAvailable: true },
    () => new Promise<void>((resolve) => (finish = resolve)),
  );
  const scenario = createScenario([checkPreconditions(), step("order", placeNewOrder)]);

  expect(await runner.start(scenario)).toBe(false);
  expect(runner.getState()).toBeNull();
  expect(backend.orders).toHaveLength(0);

  // A closed tab gives the lock back, and the refusal has left nothing behind.
  finish();
  await other;
  expect(await runner.start(scenario)).toBe(true);
  expect(backend.orders).toHaveLength(1);
});

test("a demo in another session is not blocked", async () => {
  const locks = installFakeLocks();
  void locks
    .forTab("other-tab")
    .request(
      "tomato-live:scenario:another-session",
      { ifAvailable: true },
      () => new Promise<void>(() => {}),
    );
  expect(await runner.start(createScenario([step("one")]))).toBe(true);
});

test("the lock is given back after a failure as well", async () => {
  const locks = installFakeLocks().forTab("other-tab");
  await runner.start(
    createScenario([step("wrong", (run) => run.check("no", false, ""))]),
  );
  expect((await locks.query()).held).toEqual([]);
});

test("riders whom the scenario has started stop at the end, and others keep riding", async () => {
  const place = { lat: 28.6, lng: 77 };
  const [first, second] = world.riders.map((rider, index) =>
    world.fleet.get(rider, index, place),
  );
  first!.start();
  const done = runner.start(
    createScenario([
      checkPreconditions(),
      step(
        "ride",
        async (run) => {
          for (const { simulator } of run.riders) {
            simulator.rideTo({ label: "far away", location: { lat: 29, lng: 77 } });
          }
          await run.sleep(20_000);
        },
        30,
      ),
    ]),
  );
  await vi.advanceTimersByTimeAsync(8_000);
  expect(second!.getState().status).toBe("running");
  runner.cancel();
  await done;

  expect(first!.getState()).toMatchObject({ status: "running", destination: null });
  expect(second!.getState()).toMatchObject({ status: "paused", destination: null });
  // The backend agrees: only one of them still sends.
  backend.requests = [];
  await vi.advanceTimersByTimeAsync(20_000);
  const senders = backend.received("POST", /location$/).map(({ path }) => path);
  expect(new Set(senders)).toEqual(
    new Set([`/api/riders/${world.riders[0]!.id}/location`]),
  );
});

test("no timer is left behind, however a run ends", async () => {
  // The store of the page may have timers of its own, which have nothing to do with a run.
  const before = vi.getTimerCount();
  /** Plays a scenario whose riders move, and ends it in some way. */
  const play = async (end: () => void) => {
    const done = runner.start(
      createScenario([
        checkPreconditions(),
        step("ride", async (run) => {
          run.riders.forEach(({ simulator }) => simulator.start());
          await run.sleep(7_000);
        }),
      ]),
    );
    await vi.advanceTimersByTimeAsync(3_000);
    // One for each rider, the pause, the step and the whole scenario. Not more.
    expect(vi.getTimerCount() - before).toBe(6);
    end();
    await vi.advanceTimersByTimeAsync(10_000);
    await done;
    expect(vi.getTimerCount()).toBe(before);
  };
  await play(() => runner.cancel());
  expect(runner.getState()!.status).toBe("CANCELLED");
  await play(() => {});
  expect(runner.getState()!.status).toBe("SUCCEEDED");
  await play(() => runner.stop("The demo session has ended."));
  expect(runner.getState()!.problem).toBe("The demo session has ended.");
});

test("every request carries the token of its actor, and no token is ever written down", async () => {
  await runner.start(
    createScenario([
      checkPreconditions(),
      step("order", async (run) => {
        const { id } = await placeNewOrder(run);
        await run.expectRefusal("wrong role", 409, () =>
          updateOrderStatus(run.restaurant.client, id, "READY"),
        );
      }),
    ]),
  );
  const tokens = backend.requests.flatMap(({ path, token }) =>
    path.startsWith("/api/orders") ? [token] : [],
  );
  expect(tokens).toEqual([
    expect.stringMatching(/^customer-1.*-token/),
    expect.stringMatching(/^restaurant-1.*-token/),
  ]);
  expect(JSON.stringify(runner.getState())).not.toContain("-token-");
});

test("a note survives a reload while a run goes on, and disappears with its end", async () => {
  const done = runner.start(
    createScenario([
      checkPreconditions(),
      step("order", placeNewOrder),
      step("wait", (run) => run.sleep(5_000)),
    ]),
  );
  await vi.advanceTimersByTimeAsync(1_000);
  expect(readRunNote(world.sessionId)).toEqual({
    sessionId: world.sessionId,
    scenarioId: "test",
    step: "wait",
    orderIds: [backend.orders[0]!.id],
  });
  expect(readRunNote("another session")).toBeNull();
  await vi.advanceTimersByTimeAsync(5_000);
  await done;
  expect(readRunNote(world.sessionId)).toBeNull();
});

test.each(["{", '"text"', '{"sessionId":"session-1"}', '{"sessionId":1,"orderIds":[2]}'])(
  "a damaged note is ignored: %s",
  (text) => {
    sessionStorage.setItem("tomato-live:scenario-run", text);
    expect(readRunNote("session-1")).toBeNull();
  },
);

test("the same question is counted, and not listed again and again", async () => {
  const done = runner.start(
    createScenario([
      step("ask", async (run) => {
        for (let round = 0; round < 3; round += 1) {
          await listOrders(run.customer.client, { statuses: [], cursor: null, limit: 1 });
          await run.sleep(100);
        }
      }),
    ]),
  );
  await vi.advanceTimersByTimeAsync(1_000);
  await done;
  expect(runner.getState()!.steps[0]!.calls).toMatchObject([{ method: "GET", count: 3 }]);
});

test("a mistake in a scenario is reported, and not hidden", async () => {
  const log = vi.spyOn(console, "error").mockImplementation(() => {});
  await runner.start(
    createScenario([
      step("broken", () => Promise.reject(new TypeError("x is undefined"))),
    ]),
  );
  expect(runner.getState()!.problem).toBe("The scenario itself has a mistake.");
  expect(log).toHaveBeenCalled();
});
