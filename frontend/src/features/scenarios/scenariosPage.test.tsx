import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { scenarios } from "@/features/scenarios/scenarios";
import { ACCESS_CODE, startFakeBackend, type FakeBackend } from "@/test/fakeBackend";
import { startFakeDispatcher } from "@/test/fakeDispatcher";
import { installFakeLocks } from "@/test/fakeLocks";
import { renderApp } from "@/test/renderApp";

/*
 * The page of the scenarios, as visitors use it: with the mouse, over several pages, and with
 * everything that can come in between.
 */

// A whole minute with a page that is drawn anew several times a second. That needs real time too,
// and more of it while the computer runs the other test files.
vi.setConfig({ testTimeout: 30_000 });

let backend: FakeBackend;

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  backend = startFakeBackend();
  backend.latencyMs = 10;
});

afterEach(() => {
  vi.useRealTimers();
  sessionStorage.clear();
});

/** Lets time pass in small pieces, so that the page is drawn again in between. */
async function pass(seconds: number) {
  for (let second = 0; second < seconds; second += 1) {
    await act(() => vi.advanceTimersByTimeAsync(1_000));
  }
}

/** Finds the card of a scenario. */
const card = (name: string) => screen.findByRole("region", { name });

/** Presses the start button of a scenario. */
async function start(name: string) {
  await userEvent.click(await screen.findByRole("button", { name: `Start ${name}` }));
}

/** Lists the steps of the current run with the state that screen readers hear. */
function steps(): string[] {
  const list = screen.getByRole("list", { name: "Steps" });
  return [...list.children].map(
    (item) =>
      /, (not started|running|passed|failed|cancelled|not run)/.exec(
        item.textContent,
      )![1]!,
  );
}

test("without a demo, there is the form to start one, and the reliability tests", async () => {
  renderApp("/operations/scenarios");
  expect(await screen.findByText("Start a demo session first")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /^Start Complete/ })).toBeNull();
  expect(
    screen.getByRole("heading", { name: "And when something breaks?" }),
  ).toBeVisible();

  await userEvent.type(screen.getByLabelText("Access code"), ACCESS_CODE);
  await userEvent.click(screen.getByRole("button", { name: "Start demo" }));
  await card("Complete Delivery Journey");
});

test("every scenario says what it shows, what it needs and how long it takes", async () => {
  backend.startSession();
  renderApp("/operations/scenarios");
  for (const { name, concept, expectedSeconds, maximumSeconds } of scenarios) {
    const region = within(await card(name));
    expect(region.getByText(concept)).toBeInTheDocument();
    expect(region.getByText(`Takes about ${expectedSeconds} s.`)).toBeInTheDocument();
    expect(
      region.getByText(`It is stopped after ${maximumSeconds} s at the latest.`),
    ).toBeInTheDocument();
    expect(region.getByText("Before the start")).toBeInTheDocument();
    expect(region.getByText(/^What happens in \d+ steps$/)).toBeInTheDocument();
    expect(region.getByRole("button", { name: `Start ${name}` })).toBeEnabled();
  }
  // Looking at the page starts nothing.
  expect(backend.received("POST", /^(?!.*session)/)).toEqual([]);
});

test("the records of a scenario that is over quickly are there at once", async () => {
  startFakeDispatcher(backend);
  backend.startSession();
  renderApp("/operations/scenarios");
  await start("Duplicate Order Protection");
  // Two seconds are less than the usual pause of five between two questions.
  await pass(2);
  expect(screen.getByText(/^Passed: /)).toBeVisible();
  const lastOrder = backend.requests.findLastIndex(({ path }) => path === "/api/orders");
  const lastQuestion = backend.requests.findLastIndex(({ path }) =>
    path.endsWith("/operations/activity"),
  );
  expect(lastQuestion).toBeGreaterThan(lastOrder);
});

test("a complete delivery from the click to the result", async () => {
  startFakeDispatcher(backend);
  backend.startSession();
  renderApp("/operations/scenarios");
  await start("Complete Delivery Journey");

  // The keyboard focus moves to the run, because the button can be far below.
  const title = await screen
    .findByRole("heading", { name: "Complete Delivery Journey", level: 2 })
    .catch(() => null);
  const heading = title ?? document.getElementById("run-title")!;
  expect(heading).toHaveFocus();
  expect(screen.getByText(/^Keep this browser tab open and visible/)).toBeVisible();
  await pass(3);
  expect(steps().slice(0, 3)).toEqual(["passed", "passed", "passed"]);
  expect(steps().at(-1)).toBe("not started");
  expect(steps().filter((state) => state === "running")).toHaveLength(1);
  // Nothing else can be started meanwhile.
  for (const button of screen.getAllByRole("button", { name: /^Start / })) {
    expect(button).toBeDisabled();
  }

  await pass(60);

  expect(screen.getByText(/^Passed: \d+ checks, all of them true\.$/)).toBeVisible();
  expect(new Set(steps())).toEqual(new Set(["passed"]));
  expect(screen.getByRole("heading", { name: "What you have just seen" })).toBeVisible();
  const [order] = backend.orders;
  expect(order!.status).toBe("DELIVERED");
  const links = within(screen.getByRole("region", { name: "Orders of this scenario" }));
  expect(links.getByRole("link", { name: /^Whole history/ })).toHaveAttribute(
    "href",
    `/operations/orders/${order!.id}`,
  );
  expect(links.getByRole("link", { name: /^Page of the customer/ })).toHaveAttribute(
    "href",
    `/customer/orders/${order!.id}?customer=1`,
  );
  // The speed is not a secret.
  expect(screen.getByText(/much faster than real ones/)).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Start Nearby Rider Selection" }),
  ).toBeEnabled();
  // No token has reached the page.
  expect(document.body.textContent).not.toMatch(/-token-/);
});

test("the real requests of a step are listed with their real answers", async () => {
  backend.startSession();
  renderApp("/operations/scenarios");
  await start("Duplicate Order Protection");
  await pass(5);

  const list = screen.getByRole("list", { name: "Steps" });
  const calls = within(list).getAllByText("/api/orders", {
    exact: false,
    selector: ".font-mono",
  });
  expect(calls.length).toBeGreaterThan(3);
  expect(list).toHaveTextContent(
    "Idempotency-Key was already used with a different request",
  );
  expect(list).toHaveTextContent(/POST \/api\/orders 201/);
  expect(list).toHaveTextContent(/POST \/api\/orders 200/);
  expect(list).toHaveTextContent(/POST \/api\/orders 409/);
});

test("other pages remind the visitor of the run, and can cancel it", async () => {
  startFakeDispatcher(backend);
  backend.startSession();
  const router = renderApp("/operations/scenarios");
  await start("Offer Expiration and Retry");
  await pass(5);
  expect(screen.queryByRole("complementary", { name: "Demo scenario" })).toBeNull();

  await act(() => router.navigate("/customer"));
  const banner = () => screen.getByRole("complementary", { name: "Demo scenario" });
  expect(banner()).toHaveTextContent("Offer Expiration and Retry: running");
  expect(banner()).toHaveTextContent(/Step \d+ of \d+/);
  await userEvent.click(within(banner()).getByRole("button", { name: "Cancel" }));
  expect(banner()).toHaveTextContent("Offer Expiration and Retry: cancelled");

  // The page of the scenarios shows the end, and then nobody has to be told again.
  await userEvent.click(within(banner()).getByRole("link", { name: "Show the result" }));
  expect(screen.getByText("The scenario was cancelled.")).toBeVisible();
  // In the summary, and at the step at which it happened.
  expect(screen.getAllByText("You cancelled this run.")).toHaveLength(2);
  expect(screen.getByText(/was not undone/)).toBeVisible();
  await act(() => router.navigate("/customer"));
  expect(screen.queryByRole("complementary", { name: "Demo scenario" })).toBeNull();
});

test("a scenario goes on while the visitor looks at other pages", async () => {
  startFakeDispatcher(backend);
  backend.startSession();
  const router = renderApp("/operations/scenarios");
  await start("Complete Delivery Journey");
  await pass(2);
  await act(() => router.navigate("/operations/map"));
  await pass(20);
  await act(() => router.navigate("/"));
  await pass(45);

  const banner = screen.getByRole("complementary", { name: "Demo scenario" });
  expect(banner).toHaveTextContent("Complete Delivery Journey: passed");
  expect(backend.orders[0]!.status).toBe("DELIVERED");
  await userEvent.click(within(banner).getByRole("button", { name: "Close" }));
  expect(screen.queryByRole("complementary", { name: "Demo scenario" })).toBeNull();
});

test("cancelling keeps the order and says so", async () => {
  startFakeDispatcher(backend);
  backend.startSession();
  renderApp("/operations/scenarios");
  await start("Offer Expiration and Retry");
  await pass(6);
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));

  expect(backend.orders).toHaveLength(1);
  expect(steps()).toContain("cancelled");
  expect(steps()).toContain("not run");
  expect(screen.getByRole("region", { name: "Orders of this scenario" })).toBeVisible();
  // The way out, without deleting anything.
  expect(screen.getByRole("region", { name: "Tidy up" })).toBeVisible();
  backend.requests = [];
  await pass(10);
  expect(backend.received("POST", /./)).toEqual([]);
});

test("a stopped worker is explained, and nothing is changed", async () => {
  backend.startSession();
  backend.operations.workers["dispatch-worker"] = "SILENT";
  renderApp("/operations/scenarios");
  await start("Complete Delivery Journey");
  await pass(1);

  expect(screen.getByText("The scenario could not start.")).toBeVisible();
  expect(screen.getAllByText(/Dispatch worker: No heartbeat\./).length).toBeGreaterThan(
    0,
  );
  expect(screen.getByText("Nothing was changed.")).toBeVisible();
  expect(backend.orders).toHaveLength(0);
});

test("an order that is in the way can be finished with one click", async () => {
  startFakeDispatcher(backend);
  backend.startSession();
  backend.addOrder({ status: "READY", paid_at: "2026-12-27T10:00:00Z" });
  renderApp("/operations/scenarios");
  await start("Nearby Rider Selection");
  await pass(1);
  expect(screen.getByText("The scenario could not start.")).toBeVisible();

  await userEvent.click(screen.getByRole("button", { name: "Finish the open orders" }));
  await pass(15);
  expect(backend.orders.map(({ status }) => status)).toEqual(["DELIVERED"]);
  expect(screen.getByText(/^Passed: /)).toBeVisible();

  await start("Nearby Rider Selection");
  await pass(15);
  expect(screen.getByText(/^Passed: /)).toBeVisible();
});

test("ending the demo ends the run, and the next demo begins without it", async () => {
  startFakeDispatcher(backend);
  backend.startSession();
  const router = renderApp("/operations/scenarios");
  await start("Complete Delivery Journey");
  await pass(4);
  await act(() => router.navigate("/"));
  await userEvent.click(screen.getByRole("button", { name: "End demo" }));
  await screen.findByLabelText("Access code");
  expect(screen.queryByRole("complementary", { name: "Demo scenario" })).toBeNull();

  backend.requests = [];
  await pass(10);
  expect(backend.received("POST", /./)).toEqual([]);

  await userEvent.type(screen.getByLabelText("Access code"), ACCESS_CODE);
  await userEvent.click(screen.getByRole("button", { name: "Start demo" }));
  await act(() => router.navigate("/operations/scenarios"));
  await card("Complete Delivery Journey");
  expect(screen.queryByRole("list", { name: "Steps" })).toBeNull();
  expect(
    screen.getByRole("button", { name: "Start Complete Delivery Journey" }),
  ).toBeEnabled();
});

test("another session in the same browser ends the run, and gets nothing from it", async () => {
  startFakeDispatcher(backend);
  backend.startSession();
  renderApp("/operations/scenarios");
  await start("Offer Expiration and Retry");
  await pass(4);

  // Another tab has ended the demo and started a new one.
  const next = backend.startSession();
  backend.requests = [];
  await act(async () => {
    window.dispatchEvent(new Event("visibilitychange"));
    document.dispatchEvent(new Event("visibilitychange"));
    await vi.advanceTimersByTimeAsync(100);
  });
  await waitFor(() =>
    expect(screen.getByText(/^Another demo session was started/)).toBeVisible(),
  );
  expect(screen.queryByRole("list", { name: "Steps" })).toBeNull();

  await pass(10);
  // No request of the old run was sent for the new customer, restaurant or riders.
  expect(backend.received("POST", /./)).toEqual([]);
  expect(
    backend.orders.filter(({ customer_id }) => customer_id === next.customers[0]!.id),
  ).toEqual([]);
});

test("at the end of the session, the run stops even without an answer of the backend", async () => {
  startFakeDispatcher(backend);
  // Long enough to be allowed to start (4 minutes), and over before the end of the wait.
  backend.startSession({ expires_in_seconds: 245 });
  renderApp("/operations/scenarios");
  await screen.findByRole("button", { name: "Start Offline Rider Detection" });
  await pass(1);
  await start("Offline Rider Detection");
  await pass(3);
  expect(steps()).toContain("running");
  await pass(245);
  backend.requests = [];
  await pass(30);
  expect(backend.received("POST", /./)).toEqual([]);
});

test("a reload is explained, with the orders that are left", async () => {
  const { id } = backend.startSession();
  const order = backend.addOrder();
  sessionStorage.setItem(
    "tomato-live:scenario-run",
    JSON.stringify({
      sessionId: id,
      scenarioId: "offer-timeout",
      step: "Nobody answers until the offer expires",
      orderIds: [order.id],
    }),
  );
  renderApp("/operations/scenarios");
  expect(
    await screen.findByText(/“Offer Expiration and Retry” was interrupted/),
  ).toBeVisible();
  expect(screen.getByText(/It was at the step “Nobody answers/)).toHaveTextContent(
    "order #000001",
  );
  expect(screen.getByRole("region", { name: "Tidy up" })).toBeVisible();

  await userEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(screen.queryByText(/was interrupted/)).toBeNull();
  expect(sessionStorage).toHaveLength(0);
});

test("while another tab plays a scenario, nothing can be started here", async () => {
  const { id } = backend.startSession();
  const otherTab = installFakeLocks().forTab("other-tab");
  let finish = () => {};
  void otherTab.request(
    `tomato-live:scenario:${id}`,
    { ifAvailable: true },
    () => new Promise<void>((resolve) => (finish = resolve)),
  );
  renderApp("/operations/scenarios");
  expect(await screen.findByText("A scenario is running in another tab.")).toBeVisible();
  for (const button of screen.getAllByRole("button", { name: /^Start / })) {
    expect(button).toBeDisabled();
  }

  finish();
  await pass(3);
  expect(screen.queryByText("A scenario is running in another tab.")).toBeNull();
  expect(
    screen.getByRole("button", { name: "Start Nearby Rider Selection" }),
  ).toBeEnabled();
});

test("this tab's own run is not called a run in another tab", async () => {
  installFakeLocks();
  startFakeDispatcher(backend);
  backend.startSession();
  renderApp("/operations/scenarios");
  await start("Offer Expiration and Retry");
  await pass(6);
  expect(screen.queryByText("A scenario is running in another tab.")).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  await pass(3);
  expect(screen.queryByText("A scenario is running in another tab.")).toBeNull();
  expect(
    screen.getByRole("button", { name: "Start Nearby Rider Selection" }),
  ).toBeEnabled();
});

test("the browser asks before it closes the tab, but only during a run", async () => {
  /** Tries to close the tab, and tells whether the browser would ask. */
  const wouldAsk = () =>
    !window.dispatchEvent(new Event("beforeunload", { cancelable: true }));
  startFakeDispatcher(backend);
  backend.startSession();
  renderApp("/operations/scenarios");
  await card("Complete Delivery Journey");
  expect(wouldAsk()).toBe(false);
  await start("Complete Delivery Journey");
  await pass(2);
  expect(wouldAsk()).toBe(true);
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(wouldAsk()).toBe(false);
});

test("the reliability tests are called historical, and have no button", async () => {
  backend.startSession();
  renderApp("/operations/scenarios");
  const section = await screen.findByRole("region", {
    name: "And when something breaks?",
  });
  const topics = [
    "Transactional outbox",
    "Redis failure recovery",
    "Duplicate stream messages",
    "Worker restart recovery",
    "Lost-event reconciliation",
  ];
  for (const topic of topics) {
    const region = within(within(section).getByRole("region", { name: topic }));
    expect(region.getByText("Historical result")).toBeInTheDocument();
    expect(region.getByText("What was broken:")).toBeInTheDocument();
    expect(region.getByText("Broken rules").parentElement).toHaveTextContent(/0$/);
  }
  expect(within(section).queryByRole("button")).toBeNull();
  expect(section).toHaveTextContent(
    "You see the stored results of that test, not live numbers.",
  );
});
