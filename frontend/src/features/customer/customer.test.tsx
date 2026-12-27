import { act, cleanup, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { startFakeBackend, type FakeBackend } from "@/test/fakeBackend";
import { renderApp } from "@/test/renderApp";

let backend: FakeBackend;

beforeEach(() => {
  sessionStorage.clear();
  backend = startFakeBackend();
  backend.startSession();
});

afterEach(() => {
  vi.useRealTimers();
});

/** Waits for the form and presses its button. */
async function placeOrder() {
  await userEvent.click(await screen.findByRole("button", { name: "Place order" }));
}

/** Returns the requests that wanted to create an order. */
const createRequests = () => backend.received("POST", /^\/api\/orders$/);

/** Replaces the content of a field. */
async function fill(label: string, text: string) {
  const field = screen.getByLabelText(label);
  await userEvent.clear(field);
  if (text) await userEvent.type(field, text);
}

test("the form starts with example values that are marked as such", async () => {
  renderApp("/customer");
  expect(await screen.findByLabelText("Restaurant")).toHaveDisplayValue(
    "Delhi Spice Kitchen, Shop 12, North Market",
  );
  expect(screen.getByText("example values")).toBeInTheDocument();
  expect(screen.getByLabelText("Delivery address")).toHaveDisplayValue(
    /^Example address/,
  );
  expect(screen.getByLabelText("Latitude")).toHaveDisplayValue("28.61");
});

test("an order is sent in the format of the backend and leads to its page", async () => {
  const router = renderApp("/customer");
  await screen.findByRole("button", { name: "Place order" });
  await fill("Delivery address", "  7 Real Street ");
  await fill("Amount in ₹", "250.5");
  await placeOrder();

  expect(
    await screen.findByRole("heading", { name: "Order #000001" }),
  ).toBeInTheDocument();
  expect(router.state.location.pathname).toBe(
    `/customer/orders/${backend.orders[0]!.id}`,
  );
  const [request] = createRequests();
  expect(request).toMatchObject({
    token: backend.session!.customers[0]!.token,
    body: {
      restaurant_id: "restaurant-1-1",
      delivery_address: "7 Real Street",
      delivery_location: { lat: 28.61, lng: 77.03 },
      total: 250.5,
    },
  });
  expect(request!.idempotencyKey).toMatch(
    /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/,
  );
});

test("wrong values are explained beside their fields, and nothing is sent", async () => {
  renderApp("/customer");
  await screen.findByRole("button", { name: "Place order" });
  await fill("Delivery address", "   ");
  await fill("Latitude", "91");
  await fill("Amount in ₹", "0");
  await placeOrder();

  const address = screen.getByLabelText("Delivery address");
  expect(address).toHaveAccessibleDescription("Enter the delivery address.");
  expect(address).toBeInvalid();
  expect(address).toHaveFocus();
  expect(screen.getByLabelText("Latitude")).toHaveAccessibleDescription(
    /between -90 and 90/,
  );
  expect(screen.getByLabelText("Amount in ₹")).toHaveAccessibleDescription(
    "Enter an amount greater than 0.",
  );
  expect(createRequests()).toHaveLength(0);
});

test("two quick clicks place one order", async () => {
  renderApp("/customer");
  await screen.findByRole("button", { name: "Place order" });
  const release = backend.hold("POST", /^\/api\/orders$/);
  await userEvent.dblClick(screen.getByRole("button", { name: "Place order" }));
  expect(screen.getByRole("button", { name: "Placing order…" })).toBeDisabled();
  // The Enter key would send the form as well.
  await userEvent.type(screen.getByLabelText("Delivery address"), "{Enter}");
  release();

  await screen.findByRole("heading", { name: "Order #000001" });
  expect(createRequests()).toHaveLength(1);
});

test("after a lost answer, the second attempt finds the same order", async () => {
  renderApp("/customer");
  await screen.findByRole("button", { name: "Place order" });
  backend.disturb("POST", /^\/api\/orders$/, { kind: "lost-answer" });
  await placeOrder();
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "We do not know whether your order arrived.",
  );
  // The backend has it, only the page does not know.
  expect(backend.orders).toHaveLength(1);

  await placeOrder();

  await screen.findByRole("heading", { name: "Order #000001" });
  expect(backend.orders).toHaveLength(1);
  const [first, second] = createRequests();
  expect(second!.idempotencyKey).toBe(first!.idempotencyKey);
  expect(second!.body).toEqual(first!.body);
});

test("changing the form after a lost answer does not create a second order", async () => {
  renderApp("/customer");
  await screen.findByRole("button", { name: "Place order" });
  backend.disturb("POST", /^\/api\/orders$/, { kind: "lost-answer" });
  await placeOrder();
  await screen.findByRole("alert");

  await fill("Amount in ₹", "999");
  await placeOrder();

  await waitFor(() =>
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Your first attempt had already worked.",
    ),
  );
  expect(backend.orders).toHaveLength(1);
  // The message sends the visitor to the list, so the order must be there.
  expect(await screen.findByRole("link", { name: /#000001/ })).toBeInTheDocument();

  // Pressing it once more is a decision for a second order, with a key of its own.
  await placeOrder();
  await screen.findByRole("heading", { name: "Order #000002" });
  expect(new Set(createRequests().map((r) => r.idempotencyKey)).size).toBe(2);
});

test("a clear refusal ends the attempt, so the next one has a new key", async () => {
  renderApp("/customer");
  await screen.findByRole("button", { name: "Place order" });
  backend.disturb("POST", /^\/api\/orders$/, {
    kind: "answer",
    status: 404,
    detail: "Restaurant not found",
  });
  await placeOrder();
  expect(await screen.findByRole("alert")).toHaveTextContent("Restaurant not found");

  await placeOrder();

  await screen.findByRole("heading", { name: "Order #000001" });
  const [first, second] = createRequests();
  expect(second!.idempotencyKey).not.toBe(first!.idempotencyKey);
});

/** Closes the page and opens it again. Everything in memory is lost, as after a reload. */
function reload(path: string) {
  cleanup();
  return renderApp(path);
}

test("an order without an answer survives a reload and is finished with the same key", async () => {
  renderApp("/customer");
  await screen.findByRole("button", { name: "Place order" });
  await fill("Delivery address", "7 Real Street");
  backend.disturb("POST", /^\/api\/orders$/, { kind: "lost-answer" });
  await placeOrder();
  await screen.findByRole("alert");

  // The entry contains the order and its key, and nothing that gives access to anything.
  const stored = JSON.stringify(sessionStorage);
  expect(stored).toContain("7 Real Street");
  expect(stored).not.toContain("token");
  expect(localStorage).toHaveLength(0);

  reload("/customer");
  expect(await screen.findByText("Your last order had no answer yet.")).toBeVisible();
  expect(screen.getByLabelText("Delivery address")).toHaveDisplayValue("7 Real Street");
  await placeOrder();

  await screen.findByRole("heading", { name: "Order #000001" });
  expect(backend.orders).toHaveLength(1);
  const [first, second] = createRequests();
  expect(second!.idempotencyKey).toBe(first!.idempotencyKey);
  expect(sessionStorage).toHaveLength(0);
});

test("an unfinished order belongs to one session only", async () => {
  renderApp("/customer");
  await screen.findByRole("button", { name: "Place order" });
  backend.disturb("POST", /^\/api\/orders$/, { kind: "lost-request" });
  await placeOrder();
  await screen.findByRole("alert");
  expect(sessionStorage).toHaveLength(1);

  backend.startSession();
  reload("/customer");
  await screen.findByRole("button", { name: "Place order" });
  expect(screen.queryByText("Your last order had no answer yet.")).toBeNull();
  await waitFor(() => expect(sessionStorage).toHaveLength(0));
});

test("a damaged entry in the browser is ignored", async () => {
  sessionStorage.setItem(
    `tomato-live:pending-order:${backend.session!.id}:${backend.session!.customers[0]!.id}`,
    '{"key":"a key with spaces","order":{}}',
  );
  renderApp("/customer");
  await placeOrder();
  await screen.findByRole("heading", { name: "Order #000001" });
  expect(createRequests()[0]!.idempotencyKey).toMatch(/^[0-9a-f-]{36}$/);
});

test("a second order gets its own key", async () => {
  renderApp("/customer");
  await placeOrder();
  await userEvent.click(
    await screen.findByRole("link", {
      name: "All orders of Demo Customer 1 and new order",
    }),
  );
  await placeOrder();

  await screen.findByRole("heading", { name: "Order #000002" });
  const [first, second] = createRequests();
  expect(second!.idempotencyKey).not.toBe(first!.idempotencyKey);
});

test("a payment is shown as paid only after the backend has confirmed it", async () => {
  const order = backend.addOrder({ total: 349 });
  renderApp(`/customer/orders/${order.id}`);
  const payment = await screen.findByRole("region", { name: "Payment" });
  expect(within(payment).getByText("Simulated")).toBeInTheDocument();
  expect(within(payment).getByRole("status")).toHaveTextContent("Payment pending");
  const release = backend.hold("POST", /payment/);

  await userEvent.dblClick(within(payment).getByRole("button", { name: "Pay ₹349.00" }));

  expect(within(payment).getByRole("status")).toHaveTextContent("Processing the payment");
  expect(within(payment).queryByText("Paid")).not.toBeInTheDocument();
  release();

  expect(await within(payment).findByText("Paid")).toBeInTheDocument();
  expect(within(payment).queryByRole("button")).not.toBeInTheDocument();
  // Paid is not accepted: the food has not moved.
  const progress = screen.getByRole("list", { name: "Progress of the order" });
  expect(within(progress).getByText("Placed").closest("li")).toHaveAttribute(
    "aria-current",
    "step",
  );
  // The browser sends no amount, and only one request.
  const requests = backend.received("POST", /payment/);
  expect(requests).toHaveLength(1);
  expect(requests[0]!.body).toBeUndefined();
});

test("a failed payment can be repeated", async () => {
  const order = backend.addOrder();
  renderApp(`/customer/orders/${order.id}`);
  backend.disturb("POST", /payment/, {
    kind: "answer",
    status: 503,
    detail: "Service temporarily unavailable, please try again",
  });
  await userEvent.click(await screen.findByRole("button", { name: /^Pay/ }));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The payment was not confirmed.",
  );

  await userEvent.click(screen.getByRole("button", { name: /^Try again: pay/ }));

  expect(await screen.findByText("Paid")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("a payment whose answer was lost appears by itself", async () => {
  const order = backend.addOrder();
  renderApp(`/customer/orders/${order.id}`);
  backend.disturb("POST", /payment/, { kind: "lost-answer" });

  await userEvent.click(await screen.findByRole("button", { name: /^Pay/ }));

  expect(await screen.findByText("Paid")).toBeInTheDocument();
});

test("without a live connection, the page asks regularly until the order is delivered", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  backend.isTrackingEnabled = false;
  const paid = {
    payment_status: "SUCCEEDED",
    paid_at: new Date().toISOString(),
  } as const;
  const order = backend.addOrder(paid);
  renderApp(`/customer/orders/${order.id}`);
  const progress = await screen.findByRole("list", { name: "Progress of the order" });
  /** Name of the current stop. */
  const current = () => progress.querySelector("[aria-current=step]")?.textContent;
  const rider = screen.getByRole("region", { name: "Rider" });

  for (const { change, stop, dispatch } of [
    {
      change: { status: "ACCEPTED" },
      stop: "Accepted",
      dispatch: "when the food is ready",
    },
    { change: { status: "READY" }, stop: "Ready", dispatch: "Waiting for dispatch" },
    { change: { dispatch_status: "SEARCHING" }, stop: "Ready", dispatch: "Looking for" },
    // An assigned rider has not collected anything yet.
    {
      change: { dispatch_status: "ASSIGNED", rider_id: "rider-7" },
      stop: "Ready",
      dispatch: "Rider assigned",
    },
    { change: { status: "PICKED_UP" }, stop: "Picked up", dispatch: "Rider assigned" },
    {
      change: { status: "DELIVERED", dispatch_status: "COMPLETED" },
      stop: "Delivered",
      dispatch: "Delivery completed",
    },
  ] as const) {
    backend.change(order.id, change);
    await act(() => vi.advanceTimersByTimeAsync(4_500));
    expect(current()).toMatch(new RegExp(`^${stop}`));
    expect(rider).toHaveTextContent(dispatch);
  }

  const count = backend.received("GET", /orders\/0[^/]*$/).length;
  await act(() => vi.advanceTimersByTimeAsync(20_000));
  expect(backend.received("GET", /orders\/0[^/]*$/)).toHaveLength(count);
});

test("hidden tabs do not ask", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  backend.isTrackingEnabled = false;
  const order = backend.addOrder();
  renderApp(`/customer/orders/${order.id}`);
  await screen.findByRole("heading", { name: "Order #000001" });
  const visibility = vi.spyOn(document, "visibilityState", "get");

  visibility.mockReturnValue("hidden");
  act(
    () => void document.dispatchEvent(new Event("visibilitychange", { bubbles: true })),
  );
  const count = backend.received("GET", /orders\/0[^/]*$/).length;
  await act(() => vi.advanceTimersByTimeAsync(20_000));
  expect(backend.received("GET", /orders\/0[^/]*$/)).toHaveLength(count);

  visibility.mockRestore();
  act(
    () => void document.dispatchEvent(new Event("visibilitychange", { bubbles: true })),
  );
  await waitFor(() =>
    expect(backend.received("GET", /orders\/0[^/]*$/).length).toBeGreaterThan(count),
  );
});

test("an order that disappears from view keeps its last known state", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  backend.isTrackingEnabled = false;
  const order = backend.addOrder();
  renderApp(`/customer/orders/${order.id}`);
  await screen.findByRole("heading", { name: "Order #000001" });
  for (let attempt = 0; attempt < 3; attempt++) {
    backend.disturb("GET", /orders\/0[^/]*$/, { kind: "lost-request" });
  }

  await act(() => vi.advanceTimersByTimeAsync(9_000));

  expect(screen.getByText(/This may be out of date/)).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Order #000001" })).toBeInTheDocument();
});

test("an unknown order is explained without a useless button", async () => {
  renderApp("/customer/orders/unknown");
  expect(await screen.findByRole("alert")).toHaveTextContent("Order not found");
  expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
});

test("the history loads older orders on request, not all at once", async () => {
  for (let count = 0; count < 25; count++) backend.addOrder();
  renderApp("/customer");
  const history = await screen.findByRole("region", {
    name: "Orders of Demo Customer 1",
  });
  await within(history).findByRole("link", { name: /#000025/ });
  expect(within(history).getAllByRole("link")).toHaveLength(20);

  await userEvent.click(
    within(history).getByRole("button", { name: "Show older orders" }),
  );

  await within(history).findByRole("link", { name: /#000001/ });
  expect(within(history).getAllByRole("link")).toHaveLength(25);
  expect(
    within(history).queryByRole("button", { name: "Show older orders" }),
  ).not.toBeInTheDocument();
});

test("the full ID of an order can be read", async () => {
  const order = backend.addOrder();
  renderApp(`/customer/orders/${order.id}`);
  expect(await screen.findByText(order.id)).toBeInTheDocument();
});
