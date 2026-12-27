import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { startFakeBackend, type FakeBackend } from "@/test/fakeBackend";
import { renderApp } from "@/test/renderApp";

/*
 * Several customers, restaurants and riders in one demo, the time limit of a restaurant, and
 * refunds. The backend here is a small one in memory. The real one is tested in tests/integration
 * and in the browser tests.
 */

let backend: FakeBackend;

beforeEach(() => {
  sessionStorage.clear();
  backend = startFakeBackend();
  backend.startSession();
});

afterEach(() => {
  vi.useRealTimers();
});

/** Finds the button that chooses an actor. */
const option = (group: string, name: string) =>
  within(screen.getByRole("group", { name: group })).getByRole("button", {
    name: new RegExp(name),
  });

test("every customer sees only their own orders, and orders in their own name", async () => {
  const { customers } = backend.session!;
  backend.addOrder();
  backend.addOrder({ customer_id: customers[1]!.id });
  const router = renderApp("/customer");
  await screen.findByRole("link", { name: /#000001/ });
  expect(screen.queryByRole("link", { name: /#000002/ })).toBeNull();

  await userEvent.click(option("Customer", "Demo Customer 2"));

  await screen.findByRole("link", { name: /#000002/ });
  expect(screen.queryByRole("link", { name: /#000001/ })).toBeNull();
  expect(router.state.location.search).toBe("?customer=2");
  await userEvent.selectOptions(screen.getByLabelText("Restaurant"), [
    "Urban Pizza House, Shop 5, South East Plaza",
  ]);
  await userEvent.click(screen.getByRole("button", { name: "Place order" }));
  await screen.findByRole("heading", { name: "Order #000003" });
  expect(backend.orders[2]).toMatchObject({
    customer_id: customers[1]!.id,
    restaurant_id: backend.session!.restaurants[2]!.id,
  });
});

test("another customer cannot open an order by its address", async () => {
  const order = backend.addOrder();
  renderApp(`/customer/orders/${order.id}?customer=3`);
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "You do not have access to this order",
  );
  expect(document.body).not.toHaveTextContent("1 Test Street");
});

test("every restaurant sees only its own orders", async () => {
  backend.addPaidOrder();
  backend.addPaidOrder({ restaurant_id: backend.session!.restaurants[1]!.id });
  renderApp("/restaurant");
  await screen.findByRole("article", { name: "Order #000001" });
  expect(screen.queryByRole("article", { name: "Order #000002" })).toBeNull();

  await userEvent.click(option("Restaurant", "The Burger Junction"));

  await screen.findByRole("article", { name: "Order #000002" });
  expect(screen.queryByRole("article", { name: "Order #000001" })).toBeNull();
});

test("a rejection needs a reason, and is sent only once", async () => {
  const order = backend.addPaidOrder();
  renderApp("/restaurant");
  await userEvent.click(
    await screen.findByRole("button", { name: "Reject order #000001" }),
  );
  await userEvent.click(screen.getByRole("button", { name: "Reject and refund" }));
  expect(screen.getByLabelText("Why do you reject it?")).toBeInvalid();
  expect(backend.received("POST", /reject$/)).toHaveLength(0);

  await userEvent.selectOptions(
    screen.getByLabelText("Why do you reject it?"),
    "ITEM_UNAVAILABLE",
  );
  await userEvent.dblClick(screen.getByRole("button", { name: "Reject and refund" }));

  const cancelled = await screen.findByRole("region", {
    name: /^Cancelled and rejected/,
  });
  const ticket = await within(cancelled).findByRole("article", { name: "Order #000001" });
  expect(ticket).toHaveTextContent("Refund pending");
  expect(ticket).not.toHaveTextContent("Refunded");
  expect(within(ticket).queryByRole("button")).toBeNull();
  expect(backend.received("POST", /reject$/)).toEqual([
    expect.objectContaining({
      body: { reason: "ITEM_UNAVAILABLE" },
      token: backend.session!.restaurants[0]!.token,
    }),
  ]);
  expect(backend.orders.find(({ id }) => id === order.id)!.status).toBe("CANCELLED");
});

test("the countdown follows the deadline of the backend, and locks both buttons", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  backend.addPaidOrder({}, 90);
  renderApp("/restaurant");
  const countdown = await screen.findByTestId("acceptance-countdown");
  expect(countdown).toHaveTextContent(/^1 min (30|29) s$/);
  // Another page must show the time that is left, and not begin anew.
  await act(() => vi.advanceTimersByTimeAsync(60_000));
  expect(countdown).toHaveTextContent(/^(30|29|28) s$/);

  await act(() => vi.advanceTimersByTimeAsync(31_000));

  expect(screen.getByText("The time is over")).toBeVisible();
  expect(screen.getByRole("button", { name: /^Accept order/ })).toBeDisabled();
  expect(screen.getByRole("button", { name: /^Reject order/ })).toBeDisabled();
});

test("the customer is told live, and 'refunded' appears only after the refund", async () => {
  const order = backend.addPaidOrder();
  renderApp(`/customer/orders/${order.id}`);
  await waitFor(() => expect(backend.streams).toHaveLength(1));

  act(() => void backend.cancel(order.id, "RESTAURANT_ACCEPTANCE_TIMEOUT"));

  expect(
    await screen.findByText("The restaurant did not accept the order in time."),
  ).toBeVisible();
  expect(screen.getByText(/has been requested and is being processed/)).toBeVisible();
  expect(screen.queryByText("Refunded")).toBeNull();
  // The connection stays open, because the news about the money is still to come.
  expect(backend.streams).toHaveLength(1);

  act(() => void backend.finishRefund(order.id));

  expect(await screen.findByText("Refunded")).toBeVisible();
  await waitFor(() => expect(backend.streams).toHaveLength(0));
});

test("a rider can carry orders of several restaurants", async () => {
  const { riders, restaurants } = backend.session!;
  for (const { id } of restaurants) {
    backend.addOrder({
      restaurant_id: id,
      status: "READY",
      payment_status: "SUCCEEDED",
      dispatch_status: "ASSIGNED",
      rider_id: riders[0]!.id,
    });
  }
  renderApp("/rider");
  const deliveries = await screen.findByRole("region", { name: "Deliveries" });
  await waitFor(() => expect(deliveries).toHaveTextContent("3 of 3 places used, 0 free"));
  for (const name of [
    "Delhi Spice Kitchen",
    "The Burger Junction",
    "Urban Pizza House",
  ]) {
    expect(deliveries).toHaveTextContent(name);
  }
});

test("the control center shows deadlines, refunds and their steps", async () => {
  backend.addPaidOrder({}, 100);
  const { id } = backend.addPaidOrder();
  backend.cancel(id, "RESTAURANT_REJECTED", "KITCHEN_TOO_BUSY");
  backend.addRefundStep(id, "ATTEMPT_FAILED", "TimeoutError");
  backend.finishRefund(id);
  const router = renderApp("/operations");
  /** Returns the text of a tile. */
  const tile = async (label: string) =>
    (await screen.findByText(label)).closest("div")!.textContent;
  expect(await tile("Awaiting a restaurant")).toMatch(/^Awaiting a restaurant1/);
  expect(await tile("Refunds completed")).toMatch(/^Refunds completed1of 1/);
  expect(screen.getByText(/The first one is cancelled in/)).toBeVisible();

  await act(() => router.navigate(`/operations/orders/${id}`));

  const steps = await screen.findByRole("list", { name: /^Steps of the refund/ });
  expect(
    within(steps)
      .getAllByRole("listitem")
      .map(
        (step) =>
          /^Refund (requested|attempt failed|completed)/.exec(step.textContent)?.[1],
      ),
  ).toEqual(["requested", "attempt failed", "completed"]);
});
