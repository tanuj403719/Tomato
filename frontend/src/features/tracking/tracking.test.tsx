import { QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { orderKeys } from "@/features/orders/useOrders";
import { createActor } from "@/features/session/actor";
import { useLiveOrder } from "@/features/tracking/useOrderTracking";
import { createQueryClient } from "@/lib/queryClient";
import { startFakeBackend, type FakeBackend } from "@/test/fakeBackend";
import { renderApp } from "@/test/renderApp";
import type { Order, TrackingState } from "@/types/api";

let backend: FakeBackend;
let order: Order;

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  backend = startFakeBackend();
  backend.startSession();
  order = backend.addOrder({
    status: "READY",
    payment_status: "SUCCEEDED",
    paid_at: new Date().toISOString(),
    dispatch_status: "SEARCHING",
  });
});

afterEach(() => {
  vi.useRealTimers();
});

/** Lets time pass for the page and the backend. */
const wait = (milliseconds: number) =>
  act(() => vi.advanceTimersByTimeAsync(milliseconds));

/** Finds the part of the page about the rider. */
const panel = () => screen.findByRole("region", { name: "Rider" });

/** Finds the state of the connection. */
const connection = () => screen.findByRole("status", { name: "Live connection" });

/** Returns the ordinary questions about the order. */
const questions = () => backend.received("GET", /orders\/0[^/]*$/);

/** Gives the order to the first rider. */
const assign = () =>
  act(() => {
    const riderId = backend.session!.riders[0]!.id;
    backend.moveRider(riderId, { lat: 28.601, lng: 77.001 });
    backend.change(order.id, { rider_id: riderId, dispatch_status: "ASSIGNED" });
  });

test("a delivery is shown live, without regular questions", async () => {
  renderApp(`/customer/orders/${order.id}`);
  await waitFor(async () => expect(await connection()).toHaveTextContent("Live"));
  const rider = await panel();
  expect(rider).toHaveTextContent("Looking for a rider");
  expect(rider).toHaveTextContent("The rider appears on the map as soon as");
  const count = questions().length;
  await wait(20_000);
  expect(questions()).toHaveLength(count);

  assign();
  await waitFor(() => expect(rider).toHaveTextContent("Rider assigned"));
  const positions = within(rider).getByRole("list", { name: "Positions on the map" });
  expect(positions).toHaveTextContent("Your rider 28.60100, 77.00100");
  expect(rider).toHaveTextContent(/Position from/);

  const riderId = backend.session!.riders[0]!.id;
  act(() => void backend.moveRider(riderId, { lat: 28.603, lng: 77.004 }));
  await waitFor(() =>
    expect(positions).toHaveTextContent("Your rider 28.60300, 77.00400"),
  );

  act(() => void backend.change(order.id, { status: "PICKED_UP" }));
  const progress = screen.getByRole("list", { name: "Progress of the order" });
  await waitFor(() =>
    expect(progress.querySelector("[aria-current=step]")).toHaveTextContent("Picked up"),
  );

  act(
    () =>
      void backend.change(order.id, {
        status: "DELIVERED",
        dispatch_status: "COMPLETED",
      }),
  );
  await waitFor(async () =>
    expect(await connection()).toHaveTextContent("Delivery completed"),
  );
  // Where the rider goes afterwards is nobody's business.
  expect(positions).not.toHaveTextContent("Your rider");
  await wait(60_000);
  expect(backend.received("GET", /track$/)).toHaveLength(1);
});

test("the customer's token is in the header, and there is one stream at most", async () => {
  const router = renderApp(`/customer/orders/${order.id}`);
  await waitFor(() => expect(backend.streams).toHaveLength(1));
  const [request] = backend.received("GET", /track$/);
  expect(request!.token).toBe(backend.session!.customers[0]!.token);
  expect(request!.path).not.toContain("token");

  // Leaving the page ends the connection at once.
  await act(() => router.navigate("/customer"));
  expect(backend.streams).toHaveLength(0);
  await wait(60_000);
  expect(backend.received("GET", /track$/)).toHaveLength(1);
});

test("another order gets another stream, and nothing of the first one is shown", async () => {
  const second = backend.addOrder();
  const router = renderApp(`/customer/orders/${order.id}`);
  await waitFor(async () => expect(await connection()).toHaveTextContent("Live"));
  assign();
  await waitFor(async () => expect(await panel()).toHaveTextContent("Your rider"));

  await act(() => router.navigate(`/customer/orders/${second.id}`));
  await screen.findByRole("heading", { name: "Order #000002" });

  await waitFor(() =>
    expect(backend.streams.map(({ orderId }) => orderId)).toEqual([second.id]),
  );
  expect(await panel()).not.toHaveTextContent("Your rider");
});

test("an interruption is shown, bridged with questions, and repaired", async () => {
  renderApp(`/customer/orders/${order.id}`);
  assign();
  await waitFor(async () => expect(await panel()).toHaveTextContent(/Position from/));
  backend.isTrackingEnabled = false;
  act(() => backend.dropStreams());

  await waitFor(async () => expect(await connection()).toHaveTextContent("Reconnecting"));
  expect(await panel()).toHaveTextContent("Last known position from");
  expect(await panel()).toHaveTextContent("Your rider 28.60100, 77.00100");

  // Meanwhile, the ordinary questions show what happens.
  backend.change(order.id, { status: "PICKED_UP" });
  await wait(20_000);
  expect(await connection()).toHaveTextContent("Tracking unavailable");
  const progress = screen.getByRole("list", { name: "Progress of the order" });
  expect(progress.querySelector("[aria-current=step]")).toHaveTextContent("Picked up");

  backend.isTrackingEnabled = true;
  await wait(35_000);
  expect(await connection()).toHaveTextContent("Live");
  expect(backend.streams).toHaveLength(1);
});

test("the position of a silent rider is not shown as current", async () => {
  renderApp(`/customer/orders/${order.id}`);
  assign();
  await waitFor(async () => expect(await panel()).toHaveTextContent(/Position from/));
  await wait(61_000);
  // The backend reports it with the next message.
  act(() => void backend.change(order.id, {}));

  await waitFor(async () =>
    expect(await panel()).toHaveTextContent("Your rider has not sent a position"),
  );
  expect(await panel()).toHaveTextContent("Last known position from");
  expect(await connection()).toHaveTextContent("Live");
});

test("a late answer to a question does not undo a newer live message", () => {
  const queryClient = createQueryClient();
  const session = backend.session!;
  const customer = createActor(
    queryClient,
    session,
    "CUSTOMER",
    session.customers[0]!.id,
  );
  const key = orderKeys.detail(customer, order.id);
  const old = { ...order, updated_at: "2026-01-01T10:00:00Z" };
  const state: TrackingState = {
    order_id: order.id,
    status: "PICKED_UP",
    payment_status: "SUCCEEDED",
    dispatch_status: "ASSIGNED",
    cancellation_reason: null,
    rider_id: "rider-1",
    rider_location: null,
    rider_online: null,
    updated_at: "2026-01-01T10:00:05Z",
  };
  /** Shows the order as a page would, and reports what is in the store afterwards. */
  const show = (shown: Order) => {
    queryClient.setQueryData(key, shown);
    renderHook(() => useLiveOrder(customer, shown, state), {
      wrapper: ({ children }: { children: ReactNode }) => (
        <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
      ),
    });
    return queryClient.getQueryData<Order>(key)!.status;
  };

  expect(show(old)).toBe("PICKED_UP");
  // The answer from before the pickup arrives only now.
  expect(show({ ...old })).toBe("PICKED_UP");
  // The other way round, a newer answer wins against an old live message.
  expect(show({ ...old, status: "DELIVERED", updated_at: "2026-01-01T10:00:09Z" })).toBe(
    "DELIVERED",
  );
});

test("ending the session closes the stream", async () => {
  renderApp(`/customer/orders/${order.id}`);
  await waitFor(() => expect(backend.streams).toHaveLength(1));
  backend.session = null;
  // The page learns it when it renews its tokens.
  await wait(13 * 60_000);
  expect(backend.streams).toHaveLength(0);
  expect(await screen.findByText(/demo session has ended|Start a demo/i)).toBeVisible();
});
