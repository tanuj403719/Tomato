import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { startFakeBackend, type FakeBackend } from "@/test/fakeBackend";
import { renderApp } from "@/test/renderApp";

const PAID = {
  payment_status: "SUCCEEDED",
  paid_at: "2026-01-01T10:00:00Z",
} as const;

let backend: FakeBackend;

beforeEach(() => {
  backend = startFakeBackend();
  backend.startSession();
});

afterEach(() => {
  vi.useRealTimers();
});

/** Finds a part of the board by its title. */
const section = (name: string) => screen.findByRole("region", { name });

test("every order is in exactly one part of the board", async () => {
  backend.addOrder();
  backend.addOrder(PAID);
  backend.addOrder({ ...PAID, status: "ACCEPTED" });
  backend.addOrder({ ...PAID, status: "READY", dispatch_status: "SEARCHING" });
  backend.addOrder({
    ...PAID,
    status: "PICKED_UP",
    dispatch_status: "ASSIGNED",
    rider_id: "abcdef12-0000",
  });
  backend.addOrder({ ...PAID, status: "DELIVERED", dispatch_status: "COMPLETED" });
  renderApp("/restaurant");

  for (const [title, order] of [
    [/^Awaiting payment/, "Order #000001"],
    [/^Paid, waiting for you/, "Order #000002"],
    [/^Accepted, being prepared/, "Order #000003"],
    [/^Ready for pickup/, "Order #000004"],
    [/^Picked up/, "Order #000005"],
  ] as const) {
    const part = await screen.findByRole("region", { name: title });
    expect(within(part).getAllByRole("article")).toHaveLength(1);
    expect(within(part).getByRole("article", { name: order })).toBeInTheDocument();
  }
  expect(screen.getByRole("article", { name: "Order #000005" })).toHaveTextContent(
    "Rider assigned (#ABCDEF)",
  );
  expect(screen.queryByRole("article", { name: "Order #000006" })).toBeNull();
});

test("only steps that belong to the restaurant have a button", async () => {
  backend.addOrder();
  backend.addOrder(PAID);
  backend.addOrder({ ...PAID, status: "ACCEPTED" });
  backend.addOrder({ ...PAID, status: "READY" });
  backend.addOrder({ ...PAID, status: "PICKED_UP" });
  renderApp("/restaurant");
  await screen.findByRole("article", { name: "Order #000001" });

  const buttons = screen
    .getAllByRole("article")
    .flatMap((ticket) => within(ticket).queryAllByRole("button"));

  expect(buttons.map((button) => button.textContent)).toEqual([
    "Accept order #000002",
    "Reject order #000002",
    "Mark as ready #000003",
  ]);
});

test("an order moves through the kitchen", async () => {
  backend.addOrder(PAID);
  renderApp("/restaurant");
  await userEvent.click(
    await screen.findByRole("button", { name: "Accept order #000001" }),
  );

  const preparing = await screen.findByRole("region", {
    name: /^Accepted, being prepared/,
  });
  await within(preparing).findByRole("article", { name: "Order #000001" });
  expect(screen.getByText("Order #000001 is accepted.")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Mark as ready #000001" }));

  const ready = await screen.findByRole("region", { name: /^Ready for pickup/ });
  await within(ready).findByRole("article", { name: "Order #000001" });
  expect(screen.getByText(/The search for a rider begins/)).toBeInTheDocument();
  expect(backend.received("POST", /status/)).toEqual([
    expect.objectContaining({
      token: backend.session!.restaurants[0]!.token,
      body: { status: "ACCEPTED" },
    }),
    expect.objectContaining({ body: { status: "READY" } }),
  ]);
});

test("a second click cannot send the step twice", async () => {
  backend.addOrder(PAID);
  renderApp("/restaurant");
  const button = await screen.findByRole("button", { name: /^Accept order/ });
  const release = backend.hold("POST", /status/);
  await userEvent.dblClick(button);
  expect(screen.getByRole("button", { name: /^Accepting…/ })).toBeDisabled();
  release();

  await screen.findByRole("button", { name: /^Mark as ready/ });
  expect(backend.received("POST", /status/)).toHaveLength(1);
});

test("if somebody else was faster, the board explains it and shows the truth", async () => {
  const order = backend.addOrder({ ...PAID, status: "ACCEPTED" });
  renderApp("/restaurant");
  const button = await screen.findByRole("button", { name: /^Mark as ready/ });
  // The same restaurant, on another screen.
  backend.change(order.id, { status: "READY" });

  await userEvent.click(button);

  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Order #000001 was not changed: Order cannot change from READY to READY",
  );
  const ready = await screen.findByRole("region", { name: /^Ready for pickup/ });
  expect(
    await within(ready).findByRole("article", { name: "Order #000001" }),
  ).toBeInTheDocument();
});

test("a lost connection does not move the order", async () => {
  backend.addOrder(PAID);
  renderApp("/restaurant");
  const button = await screen.findByRole("button", { name: /^Accept order/ });
  backend.disturb("POST", /status/, { kind: "lost-request" });

  await userEvent.click(button);

  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Order #000001 was not changed. The API is not reachable.",
  );
  expect(await screen.findByRole("button", { name: /^Accept order/ })).toBeEnabled();
});

test("new orders appear by themselves", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  renderApp("/restaurant");
  await screen.findByText(/^Paid orders appear here\./);

  backend.addOrder(PAID);
  await act(() => vi.advanceTimersByTimeAsync(4_500));

  expect(screen.getByRole("article", { name: "Order #000001" })).toBeInTheDocument();
});

test("the oldest order comes first", async () => {
  for (let count = 0; count < 3; count++) backend.addOrder(PAID);
  renderApp("/restaurant");
  await screen.findByRole("article", { name: "Order #000001" });
  expect(
    screen.getAllByRole("article").map((ticket) => ticket.getAttribute("aria-label")),
  ).toEqual(["Order #000001", "Order #000002", "Order #000003"]);
});

test("a filter shows one part, and stays after a reload", async () => {
  backend.addOrder();
  backend.addOrder(PAID);
  const router = renderApp("/restaurant");
  await screen.findByRole("article", { name: "Order #000001" });

  await userEvent.click(screen.getByRole("button", { name: "Awaiting payment" }));

  expect(screen.getByRole("button", { name: "Awaiting payment" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(screen.getAllByRole("article")).toHaveLength(1);
  expect(router.state.location.search).toBe("?show=awaiting-payment");
});

test("delivered orders are read only when somebody wants to see them", async () => {
  backend.addOrder({ ...PAID, status: "DELIVERED", dispatch_status: "COMPLETED" });
  renderApp("/restaurant?show=nonsense");
  await section("Paid, waiting for you 0");
  expect(screen.queryByRole("article")).toBeNull();

  await userEvent.click(screen.getByRole("button", { name: "Delivered" }));

  const ticket = await screen.findByRole("article", { name: "Order #000001" });
  expect(ticket).toHaveTextContent("Delivery completed");
  expect(within(ticket).queryByRole("button")).toBeNull();
});

test("the number of orders is marked as a minimum until all are loaded", async () => {
  for (let count = 0; count < 25; count++) backend.addOrder(PAID);
  renderApp("/restaurant");
  await section("Paid, waiting for you 20+");

  await userEvent.click(screen.getByRole("button", { name: "Load older orders" }));

  await section("Paid, waiting for you 25");
  await waitFor(() =>
    expect(screen.queryByRole("button", { name: "Load older orders" })).toBeNull(),
  );
});

test("an error while loading can be tried again", async () => {
  backend.disturb("GET", /^\/api\/orders$/, {
    kind: "answer",
    status: 500,
    detail: "Oops",
  });
  renderApp("/restaurant");
  expect(await screen.findByRole("alert")).toHaveTextContent("Oops");
  await userEvent.click(screen.getByRole("button", { name: "Try again" }));
  await section("Paid, waiting for you 0");
});
