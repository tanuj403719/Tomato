import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { startFakeBackend, type FakeBackend } from "@/test/fakeBackend";
import { renderApp } from "@/test/renderApp";

let backend: FakeBackend;

beforeEach(() => {
  backend = startFakeBackend();
});

afterEach(() => {
  vi.useRealTimers();
});

/** Returns the text of a tile: its value, its unit and its definition. */
function tile(label: string): string {
  const name = screen.getByText(label, { selector: "dt, dt *" });
  return name.closest("div")!.textContent.slice(label.length);
}

/** Waits until the overview shows numbers. */
const waitForTiles = () => screen.findByText("Riders online");

/** Returns the requests of the control center for a view. */
const asked = (view: string) =>
  backend.received("GET", new RegExp(`^/api/demo/operations/${view}$`));

/** Returns the state of a part of the backend in the panel. */
function stateOf(name: string): string | null | undefined {
  const panel = screen.getByRole("region", { name: "System status" });
  return within(panel).getByText(name).closest("div")?.querySelector("dd")?.textContent;
}

/* ---------------------------------------------------------------- overview */

test("the landing page leads to the control center of a running demo", async () => {
  backend.startSession();
  const router = renderApp("/");
  await userEvent.click(
    await screen.findByRole("link", { name: "Open Dispatch Control Center" }),
  );
  expect(router.state.location.pathname).toBe("/operations");
  await waitForTiles();
});

test("while the numbers are loading, there are none", async () => {
  backend.startSession();
  const release = backend.hold("GET", /operations\/overview$/);
  renderApp("/operations");
  expect(await screen.findByText("Loading the numbers")).toBeInTheDocument();
  expect(screen.getByText("No answer yet.")).toBeInTheDocument();
  expect(screen.queryByText("Riders online")).not.toBeInTheDocument();
  release();
  await waitForTiles();
});

test("the numbers of the overview come from the backend, each with its definition", async () => {
  const { riders } = backend.startSession();
  backend.moveRider(riders[0]!.id, { lat: 28.601, lng: 77 });
  backend.moveRider(riders[1]!.id, { lat: 28.602, lng: 77 });
  backend.addOrder();
  const ready = backend.addOrder({ status: "READY", dispatch_status: "OFFER_PENDING" });
  backend.addOffer(riders[0]!, ready);
  backend.addOffer(riders[1]!, ready);
  backend.addOrder({
    status: "PICKED_UP",
    dispatch_status: "ASSIGNED",
    rider_id: riders[1]!.id,
  });
  backend.addOrder({ status: "DELIVERED", dispatch_status: "COMPLETED" });

  renderApp("/operations");
  await waitForTiles();
  await screen.findByText(/within the last 60 seconds/);

  expect(tile("Riders online")).toMatch(/^2of 3Sent a location/);
  expect(tile("Active orders")).toMatch(/^3Neither delivered nor cancelled/);
  expect(tile("Awaiting a rider")).toMatch(/^1The food is ready/);
  expect(tile("Open offers")).toMatch(/^2Riders can accept/);
  expect(tile("Places taken")).toMatch(/^1of 9.*8 are free, 5 of them online/);
  expect(tile("Delivered")).toMatch(/^1of 4/);
  // Whose numbers these are.
  expect(screen.getByText(/^Only your demo/)).toHaveTextContent("#SESSIO");
});

test("the numbers follow the demo without a click", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  backend.startSession();
  renderApp("/operations");
  await waitForTiles();
  expect(tile("Active orders")).toMatch(/^0/);

  backend.addOrder();
  await act(() => vi.advanceTimersByTimeAsync(5_100));

  expect(tile("Active orders")).toMatch(/^1/);
});

test("coming back to a page shows the present, and not the last visit", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  backend.startSession();
  const router = renderApp("/operations");
  await waitForTiles();
  expect(tile("Active orders")).toMatch(/^0/);

  await act(() => router.navigate("/operations/performance"));
  backend.addOrder();
  await act(() => vi.advanceTimersByTimeAsync(2_000));
  expect(asked("overview")).toHaveLength(1);
  await act(() => router.navigate("/operations"));

  // `waitFor` gives up after one second. The next regular question would come after five.
  await waitFor(() => expect(tile("Active orders")).toMatch(/^1/));
});

test("without Redis, presence is unavailable and never zero", async () => {
  const { riders } = backend.startSession();
  backend.moveRider(riders[0]!.id, { lat: 28.601, lng: 77 });
  backend.operations.isRedisDown = true;

  renderApp("/operations");
  await waitForTiles();

  expect(tile("Riders online")).toMatch(/^Unavailable.*nobody knows who is online/);
  // PostgreSQL still answers, so the other numbers are real.
  expect(tile("Places taken")).toMatch(/^0of 9.*9 are free\./);
  expect(stateOf("Outbox publisher")).toBe("Unknown");
  expect(stateOf("Dispatch worker")).toBe("Unknown");
});

test("without PostgreSQL, there is an explanation instead of zeros", async () => {
  backend.startSession();
  const detail = "The database is temporarily unavailable";
  for (const view of ["overview", "riders", "orders", "activity"]) {
    backend.disturb("GET", new RegExp(`/operations/${view}$`), {
      kind: "answer",
      status: 503,
      detail,
    });
  }
  renderApp("/operations");

  expect(await screen.findByText("The numbers could not be loaded")).toBeInTheDocument();
  expect(screen.getAllByText(detail).length).toBeGreaterThan(1);
  expect(screen.queryByText("Riders online")).not.toBeInTheDocument();

  // The next round succeeds by itself, or after a click.
  await userEvent.click(screen.getAllByRole("button", { name: "Try again" })[0]!);
  await waitForTiles();
});

test("old numbers stay visible, but they are called old", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  backend.startSession();
  backend.addOrder();
  renderApp("/operations");
  await waitForTiles();
  const before = screen.getByText(/^Last update at/).textContent;

  backend.disturb("GET", /operations\/overview$/, { kind: "lost-request" });
  await act(() => vi.advanceTimersByTimeAsync(5_100));

  expect(screen.getByText("This is out of date.")).toBeInTheDocument();
  expect(tile("Active orders")).toMatch(/^1/);
  // The time is the one of the last answer, and not of the last attempt.
  expect(screen.getByText(/^Last update at/).textContent).toBe(before);

  await act(() => vi.advanceTimersByTimeAsync(5_100));
  expect(screen.queryByText("This is out of date.")).not.toBeInTheDocument();
});

test("a server that hangs makes the numbers old as well", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  backend.startSession();
  renderApp("/operations/riders");
  await screen.findByRole("region", { name: "Demo Rider 1" });

  const release = backend.hold("GET", /operations\/riders$/);
  await act(() => vi.advanceTimersByTimeAsync(9_000));
  expect(screen.queryByText("This is out of date.")).not.toBeInTheDocument();
  await act(() => vi.advanceTimersByTimeAsync(13_000));

  expect(screen.getByText("This is out of date.")).toBeInTheDocument();
  // While one question is running, no second one is sent.
  expect(asked("riders")).toHaveLength(2);
  release();
});

test("an empty demo explains the first steps", async () => {
  backend.startSession();
  const router = renderApp("/operations");
  expect(
    await screen.findByText("Nothing has happened in this demo yet"),
  ).toBeInTheDocument();
  const steps = screen.getByText("Three steps bring this page to life:").parentElement!;
  await userEvent.click(within(steps).getByRole("link", { name: "Rider Portal" }));
  expect(router.state.location.pathname).toBe("/rider");
});

test("a tile leads to the list that explains its number", async () => {
  const { riders } = backend.startSession();
  backend.addOrder();
  backend.addOrder({ status: "READY", dispatch_status: "SEARCHING" });
  backend.addOrder({
    status: "READY",
    dispatch_status: "ASSIGNED",
    rider_id: riders[0]!.id,
  });
  renderApp("/operations");
  await waitForTiles();
  expect(tile("Awaiting a rider")).toMatch(/^1/);

  await userEvent.click(screen.getByRole("link", { name: "Awaiting a rider" }));

  const table = await screen.findByRole("table", { name: /Orders/ });
  await waitFor(() => expect(within(table).getAllByRole("rowheader")).toHaveLength(1));
  expect(within(table).getByRole("rowheader")).toHaveTextContent("#000002");
});

/* ----------------------------------------------------------------- workers */

test.each([
  ["RUNNING", "Running"],
  ["DEGRADED", "Running with errors"],
  ["STOPPED", "Stopped"],
  ["SILENT", "No heartbeat"],
  ["NOT_SEEN", "Not seen today"],
  ["UNKNOWN", "Unknown"],
] as const)("a worker in the state %s is called %s", async (state, label) => {
  backend.startSession();
  backend.operations.workers["dispatch-worker"] = state;
  renderApp("/operations");
  await waitFor(() => expect(stateOf("Dispatch worker")).toBe(label));
  // The other parts are judged on their own.
  expect(stateOf("Outbox publisher")).toBe("Running");
  expect(stateOf("Redis")).toBe("Up");
});

test("if nobody can be asked about the workers, their state is unknown", async () => {
  backend.startSession();
  backend.disturb("GET", /operations\/workers$/, { kind: "lost-request" });
  renderApp("/operations");
  await waitFor(() => expect(stateOf("Dispatch worker")).toBe("Unknown"));
});

/* --------------------------------------------------------------------- map */

test("the map shows only what is known about each rider", async () => {
  const { riders } = backend.startSession();
  const [online, gone] = riders;
  backend.moveRider(online!.id, { lat: 28.601, lng: 77 });
  backend.positions.set(gone!.id, {
    lat: 28.602,
    lng: 77,
    recorded_at: new Date(Date.now() - 120_000).toISOString(),
  });
  backend.addOrder({
    status: "READY",
    dispatch_status: "ASSIGNED",
    rider_id: online!.id,
  });
  // There is nothing to see on a map about an order that has arrived.
  backend.addOrder({ status: "DELIVERED", dispatch_status: "COMPLETED" });

  renderApp("/operations/map");
  const list = await screen.findByRole("list", { name: "Positions on the map" });
  await waitFor(() => expect(within(list).getAllByRole("listitem")).toHaveLength(6));

  const [place, , , customer, first, second] = within(list).getAllByRole("button");
  expect(place).toHaveTextContent("Delhi Spice Kitchen");
  expect(customer).toHaveTextContent("Demo Customer 1");
  expect(customer).toHaveTextContent("#000001 ready for pickup");
  expect(first).toHaveTextContent("Demo Rider 1");
  expect(first).toHaveTextContent("Online, 1 of 3 orders");
  expect(first).not.toHaveTextContent("last known position");
  expect(second).toHaveTextContent("Offline, 0 of 3 orders, last known position");
  // The third rider has never sent a location, so there is no place for them.
  expect(screen.getByText(/^Not on the map:/).parentElement).toHaveTextContent(
    "Demo Rider 3 (Offline, no location yet)",
  );
});

test("choosing somebody on the map shows the details", async () => {
  const { riders } = backend.startSession();
  backend.moveRider(riders[0]!.id, { lat: 28.601, lng: 77 });
  const order = backend.addOrder({
    status: "PICKED_UP",
    payment_status: "SUCCEEDED",
    dispatch_status: "ASSIGNED",
    rider_id: riders[0]!.id,
  });
  const router = renderApp("/operations/map");
  expect(await screen.findByText("Nothing selected")).toBeInTheDocument();

  await userEvent.click(await screen.findByRole("button", { name: /Demo Rider 1/ }));
  const rider = screen.getByRole("region", { name: "Demo Rider 1" });
  expect(rider).toHaveTextContent("1 of 3 places taken, 2 free");
  expect(rider).toHaveTextContent("PresenceOnline");
  expect(within(rider).getByRole("link", { name: /#000001/ })).toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: /Demo Customer 1/ }));
  const details = screen.getByRole("region", { name: "Demo Customer 1" });
  expect(details).toHaveTextContent("Order #000001");
  expect(details).toHaveTextContent("RestaurantDelhi Spice Kitchen");
  expect(details).toHaveTextContent("FoodPicked up");
  expect(details).toHaveTextContent("PaymentPaid");
  expect(details).toHaveTextContent("RiderDemo Rider 1");
  await userEvent.click(screen.getByRole("link", { name: /^Show the whole history/ }));
  expect(router.state.location.pathname).toBe(`/operations/orders/${order.id}`);
});

test("the search radius is the configured one, and does not promise too much", async () => {
  backend.startSession();
  renderApp("/operations/map");
  await userEvent.click(
    await screen.findByRole("checkbox", { name: "Show the search radius (3 km)" }),
  );
  expect(screen.getByText(/Being inside is not enough/)).toBeInTheDocument();
});

/* ------------------------------------------------------------------ orders */

test("the table of orders can be filtered and read page by page", async () => {
  backend.startSession();
  for (let number = 0; number < 20; number++) {
    backend.addOrder(
      number % 5 ? {} : { status: "ACCEPTED", payment_status: "SUCCEEDED" },
    );
  }
  const router = renderApp("/operations/orders");
  const rows = () => screen.getAllByRole("rowheader").map((row) => row.textContent);
  await screen.findByRole("table", { name: "Orders, newest first" });
  expect(rows()).toHaveLength(15);
  expect(rows()[0]).toBe("#000020");

  await userEvent.click(screen.getByRole("button", { name: "Older" }));
  await waitFor(() => expect(rows()).toHaveLength(5));
  expect(screen.getByText("Page 2")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Older" })).toBeDisabled();

  // Another filter begins with its first page, and the address remembers it.
  await userEvent.selectOptions(screen.getByLabelText("Food status"), "Accepted");
  await waitFor(() =>
    expect(rows()).toEqual(["#000016", "#000011", "#000006", "#000001"]),
  );
  expect(router.state.location.search).toBe("?status=accepted");
  expect(screen.queryByText(/^Page/)).not.toBeInTheDocument();
  const last = asked("orders").at(-1)!.params;
  expect(last.getAll("status")).toEqual(["ACCEPTED"]);
  expect(last.get("cursor")).toBeNull();
});

test("one row says everything about an order, and food, money and dispatch apart", async () => {
  const { riders } = backend.startSession();
  backend.addOrder({
    status: "READY",
    payment_status: "SUCCEEDED",
    dispatch_status: "ASSIGNED",
    rider_id: riders[2]!.id,
  });
  renderApp("/operations/orders");
  const row = (await screen.findByRole("rowheader")).closest("tr")!;
  const cells = within(row)
    .getAllByRole("cell")
    .map((cell) => cell.textContent);
  expect(cells.slice(0, 6)).toEqual([
    "Demo Customer 1",
    "Delhi Spice Kitchen",
    "Ready for pickup",
    "Paid",
    "Rider assigned",
    "Demo Rider 3",
  ]);
  expect(cells[6]).toMatch(/^\d\d:\d\d:\d\d$/);
});

test("nonsense in the address shows all orders", async () => {
  backend.startSession();
  backend.addOrder();
  renderApp("/operations/orders?status=<script>&dispatch=nope");
  expect(await screen.findByRole("rowheader")).toHaveTextContent("#000001");
  expect(screen.getByLabelText("Food status")).toHaveDisplayValue("All");
});

test("the page of an order shows its history, its event and everybody who was asked", async () => {
  const { riders } = backend.startSession();
  const order = backend.addOrder({
    status: "READY",
    payment_status: "SUCCEEDED",
    dispatch_status: "OFFER_PENDING",
  });
  const now = new Date().toISOString();
  backend.operations.traces.set(order.id, {
    event: {
      created_at: now,
      published_at: now,
      rejected_at: null,
      attempts: 2,
      last_error: null,
    },
    search: {
      created_at: now,
      offer_rounds: 1,
      failures: 0,
      next_step_at: now,
      finished_at: null,
      last_error: null,
    },
    offers: [
      {
        id: "a",
        rider_id: riders[0]!.id,
        status: "EXPIRED",
        offered_at: now,
        expires_at: now,
        responded_at: null,
      },
      {
        id: "b",
        rider_id: riders[1]!.id,
        status: "PENDING",
        offered_at: now,
        expires_at: new Date(Date.now() + 20_500).toISOString(),
        responded_at: null,
      },
      {
        // Its time is over, but no worker has closed it yet.
        id: "c",
        rider_id: riders[2]!.id,
        status: "PENDING",
        offered_at: now,
        expires_at: new Date(Date.now() - 5_000).toISOString(),
        responded_at: null,
      },
    ],
  });

  const router = renderApp(`/operations/orders/${order.id}`);

  const outbox = await screen.findByRole("region", { name: "Outbox" });
  expect(outbox).toHaveTextContent("Attempts to send it2");
  expect(screen.getByRole("region", { name: "Dispatch worker" })).toHaveTextContent(
    "Search finishedStill searching",
  );
  const offers = screen.getByRole("table", { name: /Offers for this order/ });
  const [, first, second, third] = within(offers).getAllByRole("row");
  expect(first).toHaveTextContent("Demo Rider 1Expired");
  expect(second).toHaveTextContent(/Demo Rider 2Waiting for an answer, 2\d s left/);
  expect(third).toHaveTextContent("Demo Rider 3Time is over");
  // The control center only looks.
  expect(screen.queryByRole("button", { name: /accept|cancel|assign/i })).toBeNull();

  await userEvent.click(screen.getByRole("link", { name: "Show in the timeline" }));
  expect(router.state.location.search).toBe(`?order=${order.id}`);
});

test("an order that does not belong to the demo cannot be opened", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  backend.startSession();
  renderApp("/operations/orders/00000000-0000-4000-8000-000000000000");
  expect(await screen.findByText("This order could not be loaded")).toBeInTheDocument();
  expect(screen.getByText("Order not found")).toBeInTheDocument();
  // It will not exist in five seconds either.
  await act(() => vi.advanceTimersByTimeAsync(20_000));
  expect(backend.received("GET", /operations\/orders\/0000/)).toHaveLength(1);
});

/* ------------------------------------------------------------------ riders */

test("presence and capacity of a rider are two different things", async () => {
  const { riders } = backend.startSession();
  // Online and full.
  backend.moveRider(riders[0]!.id, { lat: 28.601, lng: 77 });
  for (let count = 0; count < 3; count++) {
    backend.addOrder({
      status: "PICKED_UP",
      dispatch_status: "ASSIGNED",
      rider_id: riders[0]!.id,
    });
  }
  // Offline, but still carrying an order.
  backend.addOrder({
    status: "PICKED_UP",
    dispatch_status: "ASSIGNED",
    rider_id: riders[1]!.id,
  });
  renderApp("/operations/riders");

  const full = await screen.findByRole("region", { name: "Demo Rider 1" });
  expect(full).toHaveTextContent("Online");
  expect(full).toHaveTextContent("3 of 3 places taken, full");
  await waitFor(() => expect(within(full).getAllByRole("link")).toHaveLength(3));
  const offline = screen.getByRole("region", { name: "Demo Rider 2" });
  expect(offline).toHaveTextContent("Offline, no location yet");
  expect(offline).toHaveTextContent("1 of 3 places taken, 2 free");
  expect(offline).toHaveTextContent("Last locationNever sent");
});

/* ---------------------------------------------------------------- activity */

test("the timeline describes every record, and names the part of the system", async () => {
  const { riders } = backend.startSession();
  const order = backend.addOrder();
  const { operations } = backend;
  const of = { order_id: order.id };
  operations.record({ ...of, kind: "STATUS_CHANGED", order_status: "READY" });
  operations.record({ ...of, kind: "EVENT_CREATED" });
  operations.record({ ...of, kind: "EVENT_PUBLISHED", attempts: 3 });
  operations.record({ ...of, kind: "JOB_CREATED" });
  operations.record({ ...of, kind: "OFFER_CREATED", rider_id: riders[0]!.id });
  operations.record({ ...of, kind: "OFFER_EXPIRED", rider_id: riders[0]!.id });
  operations.record({ ...of, kind: "OFFER_ACCEPTED", rider_id: riders[1]!.id });
  operations.record({
    ...of,
    kind: "OFFER_CANCELLED",
    rider_id: riders[2]!.id,
    occurred_at: null,
  });
  operations.record({ ...of, kind: "JOB_FINISHED", attempts: 2 });
  operations.record({ ...of, kind: "EVENT_REJECTED", reason: "unknown event" });
  renderApp("/operations/activity");

  const list = await screen.findByRole("list", { name: "Activity, newest first" });
  // Entries of the timeline only, not the lists inside of them.
  const entries = [...list.children].map((entry) =>
    entry.textContent.replace(/^\d\d:\d\d:\d\d/, ""),
  );
  expect(entries).toEqual([
    "OutboxEvent rejectedIt cannot be sent: unknown event. A person has to look at it.Order #000001",
    "Dispatch workerSearch finishedAfter 2 rounds of offers.Order #000001",
    "No timeDispatch workerOffer to Demo Rider 3 cancelledThe order was no longer available. The time of this is not stored.Order #000001",
    "API and PostgreSQLDemo Rider 2 accepted and got the orderThe first valid acceptance wins.Order #000001",
    "Dispatch workerOffer to Demo Rider 1 expiredThere was no answer in time, so the search continues.Order #000001",
    "Dispatch workerOffer sent to Demo Rider 1Order #000001",
    "Dispatch workerA dispatch worker started the searchOrder #000001",
    "Redis StreamsEvent published to Redis StreamsIt took 3 attempts.Order #000001",
    "OutboxEvent written to the outboxIn the same transaction as the status, so neither can get lost alone.Order #000001",
    "API and PostgreSQLThe food is readyOrder #000001",
  ]);
});

test("the timeline is filtered by kind and by order, on the server", async () => {
  backend.startSession();
  const orders = [backend.addOrder(), backend.addOrder()];
  for (const { id } of orders) {
    backend.operations.record({
      kind: "STATUS_CHANGED",
      order_id: id,
      order_status: "PLACED",
    });
    backend.operations.record({ kind: "PAYMENT_RECEIVED", order_id: id });
  }
  const router = renderApp("/operations/activity");
  const count = () =>
    screen.getByRole("list", { name: "Activity, newest first" }).children.length;
  await screen.findByRole("list", { name: "Activity, newest first" });
  expect(count()).toBe(4);

  await userEvent.selectOptions(screen.getByLabelText("Show"), "Payment received");
  await waitFor(() => expect(count()).toBe(2));
  await userEvent.selectOptions(screen.getByLabelText("Order"), "#000001, placed");
  await waitFor(() => expect(count()).toBe(1));

  expect(router.state.location.search).toBe(
    `?show=payment-received&order=${orders[0]!.id}`,
  );
  const last = asked("activity").at(-1)!.params;
  expect(last.getAll("kind")).toEqual(["PAYMENT_RECEIVED"]);
  expect(last.get("order_id")).toBe(orders[0]!.id);

  await userEvent.selectOptions(
    screen.getByLabelText("Show"),
    "Expired offers, rejected events, failed refunds",
  );
  expect(await screen.findByText("Nothing matches the filter")).toBeInTheDocument();
});

test("the way of the events shows waiting events, problems and both workers", async () => {
  backend.startSession();
  backend.addOrder();
  Object.assign(backend.operations.pipeline, {
    events_waiting: 2,
    events_retrying: 1,
    events_published: 5,
    jobs_searching: 3,
    jobs_finished: 4,
  });
  backend.operations.workers["outbox-publisher"] = "SILENT";
  renderApp("/operations/activity");

  const way = await screen.findByRole("region", { name: "From the kitchen to a rider" });
  await within(way).findByText("No heartbeat");
  expect(way).toHaveTextContent("2 events waiting1 of them failed beforeNo heartbeat");
  expect(way).toHaveTextContent("5 events published");
  expect(way).toHaveTextContent(/1 order(?!s)/);
  expect(way).toHaveTextContent("3 searching now4 finishedRunning");
  // Problems that do not exist are not mentioned.
  expect(way).not.toHaveTextContent("rejected");
  expect(way).not.toHaveTextContent("with problems");
});

/* ----------------------------------------------------------------- session */

test("without a demo, nothing is asked and nothing is shown", async () => {
  renderApp("/operations");
  expect(
    await screen.findByRole("heading", { name: "Start a demo session first" }),
  ).toBeInTheDocument();
  expect(backend.received("GET", /operations/)).toHaveLength(0);
});

test("ending the demo removes its numbers and stops the questions", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  backend.startSession();
  backend.addOrder();
  renderApp("/operations/orders");
  await screen.findByRole("rowheader");

  // Ended on the server, for example because the time was over.
  backend.session = null;
  await act(() => vi.advanceTimersByTimeAsync(5_100));

  expect(
    await screen.findByRole("heading", { name: "The demo session has ended" }),
  ).toBeInTheDocument();
  expect(screen.queryByText("#000001")).not.toBeInTheDocument();
  const before = backend.received("GET", /operations/).length;
  await act(() => vi.advanceTimersByTimeAsync(30_000));
  expect(backend.received("GET", /operations/)).toHaveLength(before);
});

test("numbers of another demo never appear under the name of the old one", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  backend.startSession();
  backend.addOrder();
  renderApp("/operations/orders");
  expect(await screen.findByRole("rowheader")).toHaveTextContent("#000001");

  // Another tab has started a new demo. Both tabs have the same cookie, so the backend answers
  // for the new one from now on.
  backend.startSession();
  backend.addOrder({ id: "abcdefaa-0000-4000-8000-000000000000" });
  const release = backend.hold("GET", /api\/demo\/session$/);
  await act(() => vi.advanceTimersByTimeAsync(5_100));
  // The page does not know the new session yet, so it must not show its orders.
  expect(screen.queryByText("#ABCDEF")).not.toBeInTheDocument();
  const releaseOrders = backend.hold("GET", /operations\/orders$/);
  release();

  expect(
    await screen.findByText(/Another demo session was started in this browser/),
  ).toBeInTheDocument();
  // And the other way round: no old orders while those of the new session are being loaded.
  expect(screen.queryByText("#000001")).not.toBeInTheDocument();
  releaseOrders();
  expect(await screen.findByRole("rowheader")).toHaveTextContent("#ABCDEF");
  expect(screen.queryByText("#000001")).not.toBeInTheDocument();
});

test("a hidden tab asks nothing", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  backend.startSession();
  renderApp("/operations");
  await waitForTiles();
  const state = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
  act(
    () => void document.dispatchEvent(new Event("visibilitychange", { bubbles: true })),
  );
  const before = backend.received("GET", /operations/).length;

  await act(() => vi.advanceTimersByTimeAsync(60_000));
  expect(backend.received("GET", /operations/)).toHaveLength(before);

  state.mockReturnValue("visible");
  act(
    () => void document.dispatchEvent(new Event("visibilitychange", { bubbles: true })),
  );
  await act(() => vi.advanceTimersByTimeAsync(100));
  expect(backend.received("GET", /operations/).length).toBeGreaterThan(before);
  state.mockRestore();
});

test("the control center never sends a token or a session in its questions", async () => {
  const { id } = backend.startSession();
  renderApp("/operations");
  await waitForTiles();
  for (const { token, path, params } of backend.received("GET", /operations/)) {
    expect(token).toBeNull();
    expect(`${path}?${params}`).not.toContain(id);
  }
});
