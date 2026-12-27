import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { benchmarks } from "@/features/operations/benchmarks";
import { toAxisPercent } from "@/features/operations/durationAxis";
import { startFakeBackend, type FakeBackend } from "@/test/fakeBackend";
import { OPERATOR_CODE } from "@/test/fakeOperations";
import { renderApp } from "@/test/renderApp";

let backend: FakeBackend;

beforeEach(() => {
  backend = startFakeBackend();
});

afterEach(() => {
  vi.useRealTimers();
});

/** Finds a card by its heading. */
const card = (name: string) => screen.findByRole("region", { name });

/** Returns the texts of a row of a table, without the picture. */
function rowOf(table: HTMLElement, name: RegExp): string[] {
  const row = within(table).getByRole("rowheader", { name }).closest("tr")!;
  return [...row.querySelectorAll("td")].map((cell) => cell.textContent);
}

/* -------------------------------------------------------------- historical */

test("earlier load tests are called historical, with date and computer", async () => {
  renderApp("/operations/performance");
  const panel = await card("Earlier load tests");
  expect(panel).toHaveTextContent("Historical, not live");
  expect(panel).toHaveTextContent(/Measured on 27 December 2026 .*Apple M2, 8 cores/);
  expect(panel).toHaveTextContent("on battery in low power mode");
  expect(panel).toHaveTextContent("What these numbers do not say");
  expect(panel).toHaveTextContent("reports/final_performance_report.md");
  // They need no demo and send no request.
  expect(backend.received("GET", /demo\/operations/)).toHaveLength(0);
});

test("the shown results are the measured ones", async () => {
  renderApp("/operations/performance");
  const panel = await card("Earlier load tests");
  const run = benchmarks.runs.find(({ id }) => id === "higher peak")!;
  await userEvent.selectOptions(within(panel).getByLabelText("Test"), run.title);

  expect(panel).toHaveTextContent("Requests27,047Sent in 60 seconds.");
  expect(panel).toHaveTextContent("Unexpected failures062 more were refused on purpose");
  expect(panel).toHaveTextContent("Orders per second5.93of 6 planned");
  expect(panel).toHaveTextContent("Locations per second200of 200 planned");
  const table = within(panel).getByRole("table", { name: "Durations of the requests" });
  expect(rowOf(table, /Place an order/).slice(0, 4)).toEqual([
    "378",
    "10 ms",
    "23 ms",
    "78 ms",
  ]);
  const dispatch = within(panel).getByRole("table", { name: "Durations of dispatch" });
  expect(rowOf(dispatch, /Ready to first offer/)[1]).toBe("177 ms");
});

test("a test with several parts also shows its limit", async () => {
  renderApp("/operations/performance");
  const panel = await card("Earlier load tests");
  expect(within(panel).queryByLabelText("Part of the test")).not.toBeInTheDocument();

  await userEvent.selectOptions(
    within(panel).getByLabelText("Test"),
    "Until something gives way",
  );
  await userEvent.selectOptions(
    within(panel).getByLabelText("Part of the test"),
    "Step 3: 1,500 riders",
  );

  expect(panel).toHaveTextContent("Unexpected failures0");
  expect(panel).toHaveTextContent(
    "p95 of POST /api/riders/{id}/offers/{id}/accept is 1273 ms",
  );
});

test("every measured endpoint has a name for people", async () => {
  renderApp("/operations/performance");
  const table = within(await card("Earlier load tests")).getByRole("table", {
    name: "Durations of the requests",
  });
  for (const row of within(table).getAllByRole("rowheader")) {
    expect(row.textContent).toMatch(/^[A-Z][a-z].*(GET|POST) \/api/);
  }
});

test("the axis gives every factor of ten the same room", () => {
  const step = toAxisPercent(10) - toAxisPercent(1);
  expect(toAxisPercent(1000) - toAxisPercent(100)).toBeCloseTo(step);
  // Nothing leaves the picture.
  expect(toAxisPercent(0.0001)).toBe(0);
  expect(toAxisPercent(1e9)).toBe(100);
  for (const { steps, dispatch } of benchmarks.runs) {
    const all = [
      ...steps.flatMap((s) => Object.values(s.endpoints)),
      ...Object.values(dispatch),
    ];
    for (const { p50, p99 } of all) {
      expect(toAxisPercent(p50)).toBeGreaterThan(0);
      expect(toAxisPercent(p99)).toBeLessThan(100);
    }
  }
});

/* -------------------------------------------------------------------- live */

test("the speed of the own orders is live and has no percentiles", async () => {
  backend.startSession();
  backend.addOrder();
  backend.operations.timings[1] = {
    name: "READY_TO_FIRST_OFFER",
    count: 2,
    shortest_ms: 90,
    median_ms: 130,
    longest_ms: 1_250,
  };
  renderApp("/operations/performance");

  const panel = await card("Speed of your orders");
  const table = await within(panel).findByRole("table");
  expect(panel).toHaveTextContent("Live, only your demo");
  expect(rowOf(table, /Ready to first offer/)).toEqual(["2", "90 ms", "130 ms", "1.3 s"]);
  // Nothing measured is a dash and no zero.
  expect(rowOf(table, /Placed to delivered/)).toEqual(["0", "–", "–", "–"]);
  expect(panel).not.toHaveTextContent("p95");
});

test("bars and places show the state of the demo", async () => {
  const { riders } = backend.startSession();
  backend.addOrder();
  backend.addOrder();
  backend.addOrder({
    status: "READY",
    dispatch_status: "ASSIGNED",
    rider_id: riders[0]!.id,
  });
  renderApp("/operations/performance");
  const chart = await card("Orders by food status");
  await within(chart).findByText("Ready for pickup");
  expect(chart).toHaveTextContent(
    "Placed2Accepted0Ready for pickup1Picked up0Delivered0Cancelled0",
  );
  expect(await card("Places of the riders")).toHaveTextContent(
    "Demo Rider 11 of 3 places taken, 2 free",
  );
});

/* --------------------------------------------------------------- operators */

/** Opens the part that is only for operators, and returns the card. */
async function openOperatorView(): Promise<HTMLElement> {
  const panel = await card("Whole system");
  await userEvent.click(
    within(panel).getByRole("button", { name: "Open operator view" }),
  );
  return panel;
}

test("a visitor who only looks at the page asks nothing that is for operators", async () => {
  backend.startSession();
  renderApp("/operations/performance");
  // Until then, the page has asked everything it asks by itself.
  await card("Places of the riders");
  expect(backend.received("GET", /api\/operations/)).toHaveLength(0);

  const panel = await openOperatorView();
  await within(panel).findByLabelText("Operator code");
  expect(backend.received("GET", /api\/operations/)).toHaveLength(1);

  await userEvent.click(
    within(panel).getByRole("button", { name: "Close operator view" }),
  );
  expect(within(panel).queryByLabelText("Operator code")).not.toBeInTheDocument();
});

test("a demo session does not open the numbers of the whole system", async () => {
  backend.startSession();
  renderApp("/operations/performance");
  const panel = await openOperatorView();
  expect(await within(panel).findByLabelText("Operator code")).toBeInTheDocument();
  expect(panel).not.toHaveTextContent("41");
  expect(panel).not.toHaveTextContent("Outbox");
});

test("an operator signs in, sees all queues, and signs out again", async () => {
  renderApp("/operations/performance");
  const panel = await openOperatorView();
  const code = await within(panel).findByLabelText("Operator code");
  await userEvent.type(code, "wrong");
  await userEvent.click(within(panel).getByRole("button", { name: "Sign in" }));
  expect(await within(panel).findByRole("alert")).toHaveTextContent(
    "The operator code is not correct",
  );

  await userEvent.clear(code);
  await userEvent.type(code, `${OPERATOR_CODE}{Enter}`);

  await within(panel).findByText("Outbox: waiting");
  expect(panel).toHaveTextContent("Outbox: waiting41");
  expect(panel).toHaveTextContent("40 should be sent now, 3 failed before");
  expect(panel).toHaveTextContent("The oldest has waited 1 min");
  // Four numbers of the stream and the jobs that must not be confused.
  expect(panel).toHaveTextContent("Stream: not received7");
  expect(panel).toHaveTextContent("Stream: not confirmed4");
  expect(panel).toHaveTextContent("Stream: length5,000");
  expect(panel).toHaveTextContent("Dispatch jobs: due2");
  expect(panel).toHaveTextContent("Reasons: TimeoutError (1)");

  await userEvent.click(within(panel).getByRole("button", { name: "Sign out" }));
  expect(await within(panel).findByLabelText("Operator code")).toBeInTheDocument();
  expect(panel).not.toHaveTextContent("Outbox: waiting");
  // The code was only in the body of the sign-in, and nothing is stored in the browser.
  expect(localStorage).toHaveLength(0);
  expect(sessionStorage).toHaveLength(0);
});

test("a queue whose server does not answer is unavailable and not empty", async () => {
  backend.operations.isOperatorSignedIn = true;
  Object.assign(backend.operations.system, {
    outbox: null,
    jobs: null,
    offers: null,
    rejected_messages: null,
  });
  renderApp("/operations/performance");
  const panel = await openOperatorView();
  await within(panel).findByText("Outbox: waiting");
  expect(panel).toHaveTextContent("Outbox: waitingUnavailable");
  expect(panel).toHaveTextContent("Dispatch jobs: dueUnavailable");
  expect(panel).toHaveTextContent("Rejected messagesUnavailable");
  // Redis is a different server.
  expect(panel).toHaveTextContent("Stream: length5,000");
});

test("when the sign-in expires, the numbers disappear", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  backend.operations.isOperatorSignedIn = true;
  renderApp("/operations/performance");
  const panel = await openOperatorView();
  await within(panel).findByText("Outbox: waiting");

  backend.operations.isOperatorSignedIn = false;
  await act(() => vi.advanceTimersByTimeAsync(10_100));

  expect(await within(panel).findByLabelText("Operator code")).toBeInTheDocument();
  expect(panel).not.toHaveTextContent("Outbox: waiting");
});

test("a server without operator access says so", async () => {
  backend.operations.operatorCode = null;
  renderApp("/operations/performance");
  const panel = await openOperatorView();
  await waitFor(() => expect(panel).toHaveTextContent("Switched off on this server"));
  expect(within(panel).queryByLabelText("Operator code")).not.toBeInTheDocument();
});

test("the processes of the workers are listed one by one", async () => {
  backend.operations.isOperatorSignedIn = true;
  const now = new Date().toISOString();
  backend.operations.system.workers = [
    {
      type: "dispatch-worker",
      state: "DEGRADED",
      running_instances: 1,
      last_heartbeat_at: now,
      last_success_at: null,
      known_instances: 2,
      instances: [
        {
          id: "worker-0123abcd",
          state: "DEGRADED",
          last_heartbeat_at: now,
          started_at: now,
          last_success_at: null,
          problems: { offers: "TimeoutError" },
          recent_errors: 4,
        },
        {
          id: "worker-4567cdef",
          state: "STOPPED",
          last_heartbeat_at: now,
          started_at: now,
          last_success_at: now,
          problems: {},
          recent_errors: 0,
        },
      ],
    },
  ];
  renderApp("/operations/performance");
  await openOperatorView();
  const table = await screen.findByRole("table", { name: "Worker processes" });
  const [, first, second] = within(table).getAllByRole("row");
  expect(first).toHaveTextContent(
    /Dispatch workerworker-0123abcdRunning with errors.*–offers: TimeoutError$/,
  );
  expect(second).toHaveTextContent(/worker-4567cdefStopped.*None$/);
});
