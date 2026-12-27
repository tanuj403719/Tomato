import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { serverClock } from "@/api/serverClock";
import { RiderSimulator } from "@/features/rider/simulation/RiderSimulator";
import { startFakeBackend, type FakeBackend } from "@/test/fakeBackend";
import { renderApp } from "@/test/renderApp";
import type { DemoRider, Order } from "@/types/api";

const NEAR = { lat: 28.601, lng: 77.001 };

let backend: FakeBackend;

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  backend = startFakeBackend();
  backend.startSession();
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

/** Clicks move the fake clock as well. */
const user = userEvent.setup({ advanceTimers: (ms) => vi.advanceTimersByTime(ms) });

/** Lets time pass for the page and the backend. */
const wait = (milliseconds: number) =>
  act(() => vi.advanceTimersByTimeAsync(milliseconds));

/** Returns a rider of the session, counted from 1. */
const rider = (number: number): DemoRider => backend.session!.riders[number - 1]!;

/** Creates an order that waits for a rider. */
const readyOrder = (changes: Partial<Order> = {}) =>
  backend.addOrder({
    status: "READY",
    payment_status: "SUCCEEDED",
    paid_at: new Date().toISOString(),
    dispatch_status: "OFFER_PENDING",
    ...changes,
  });

/** Finds the button that chooses a rider. */
const option = (number: number) =>
  within(screen.getByRole("group", { name: "Rider" })).getByRole("button", {
    name: new RegExp(`Demo Rider ${number}`),
  });

/** Finds a part of the visible phone. */
const panel = (name: string) => screen.findByRole("region", { name });

/** Returns the sent positions of a rider. */
const sent = (number: number) =>
  backend.received("POST", new RegExp(`/riders/${rider(number).id}/location$`));

test("the three riders are shown as offline until a location is sent", async () => {
  renderApp("/rider");
  await waitFor(() => expect(option(1)).toHaveTextContent("Offline"));
  expect(option(1)).toHaveAttribute("aria-pressed", "true");
  expect(option(3)).toHaveTextContent("0 of 3 orders");
  expect(screen.getByText("The server has not received a location yet.")).toBeVisible();

  await user.click(
    await screen.findByRole("button", { name: "Start sending locations" }),
  );

  await wait(6_000);
  expect(option(1)).toHaveTextContent("Online");
  expect(option(2)).toHaveTextContent("Offline");
  expect(screen.getByText(/^Last location confirmed by the server/)).toBeVisible();
});

test("every rider sends with a token of their own, also while another one is visible", async () => {
  const router = renderApp("/rider");
  for (const number of [1, 2, 3]) {
    await screen.findByRole("group", { name: "Rider" });
    await user.click(option(number));
    await user.click(
      await screen.findByRole("button", { name: "Start sending locations" }),
    );
  }
  await wait(20_000);
  // Another page of the website does not stop them either.
  await act(() => router.navigate("/"));
  await wait(20_000);

  const starts = new Set<string>();
  for (const number of [1, 2, 3]) {
    const requests = sent(number);
    expect(requests.length).toBeGreaterThanOrEqual(8);
    expect(requests.length).toBeLessThanOrEqual(10);
    for (const { token } of requests) expect(token).toMatch(`${rider(number).id}-token-`);
    starts.add(JSON.stringify(requests[0]!.body));
  }
  expect(starts.size).toBe(3);
  // Back again: the page shows the riders that have been riding all the time.
  await act(() => router.navigate("/rider?rider=2"));
  expect(await screen.findByRole("button", { name: "Pause" })).toBeInTheDocument();
  expect(option(2)).toHaveAttribute("aria-pressed", "true");
});

test("a paused rider is still online for the backend, and the page says so", async () => {
  renderApp("/rider");
  await user.click(
    await screen.findByRole("button", { name: "Start sending locations" }),
  );
  await wait(5_000);
  await user.click(screen.getByRole("button", { name: "Pause" }));
  const count = sent(1).length;
  await wait(10_000);
  expect(option(1)).toHaveTextContent("Online");
  expect(screen.getByText(/Dispatch still sees this rider as online/)).toBeVisible();

  await wait(60_000);
  expect(option(1)).toHaveTextContent("Offline");
  expect(sent(1)).toHaveLength(count);
});

test("the simulation ends together with the demo session", async () => {
  const stop = vi.spyOn(RiderSimulator.prototype, "stop");
  const router = renderApp("/rider");
  await user.click(
    await screen.findByRole("button", { name: "Start sending locations" }),
  );
  await wait(5_000);
  const { id } = rider(1);
  expect(stop).not.toHaveBeenCalled();

  await act(() => router.navigate("/"));
  await user.click(await screen.findByRole("button", { name: "End demo" }));
  await screen.findByRole("button", { name: "Start demo" });
  // Not only the messages end, but also the timers behind them.
  expect(stop).toHaveBeenCalledTimes(3);
  const count = backend.received("POST", new RegExp(id)).length;
  await wait(30_000);

  expect(backend.received("POST", new RegExp(id))).toHaveLength(count);
});

test("an offer shows the restaurant and counts down to the end that the backend has set", async () => {
  backend.moveRider(rider(1).id, NEAR);
  backend.addOffer(rider(1), readyOrder(), 30);
  renderApp("/rider");

  const offer = await screen.findByRole("listitem", { name: "Offer for order #000001" });
  expect(offer).toHaveTextContent("Delhi Spice Kitchen");
  expect(offer).toHaveTextContent("28.60000, 77.00000");
  expect(offer).toHaveTextContent(/(30|29) s left/);

  await wait(10_000);
  expect(offer).toHaveTextContent(/(20|19|18) s left/);
  // Leaving and coming back does not start the countdown again.
  await user.click(option(2));
  await user.click(option(1));
  expect(
    await screen.findByRole("listitem", { name: "Offer for order #000001" }),
  ).toHaveTextContent(/(20|19|18|17) s left/);

  await wait(22_000);
  expect(await screen.findByText("No offers right now")).toBeInTheDocument();
});

test("the countdown uses the clock of the server, not the one of this computer", async () => {
  vi.spyOn(serverClock, "offsetMs", "get").mockReturnValue(20_000);
  backend.moveRider(rider(1).id, NEAR);
  backend.addOffer(rider(1), readyOrder(), 30);
  renderApp("/rider");
  expect(
    await screen.findByRole("listitem", { name: "Offer for order #000001" }),
  ).toHaveTextContent(/(10|9) s left/);
});

test("new offers appear by themselves, and never two questions run at once", async () => {
  renderApp("/rider");
  await screen.findByText("No offers right now");
  const path = new RegExp(`${rider(1).id}/offers$`);
  const release = backend.hold("GET", path);
  await wait(2_100);
  const count = backend.received("GET", path).length;
  await wait(8_000);
  // The slow question is still running.
  expect(backend.received("GET", path)).toHaveLength(count);
  release();

  backend.addOffer(rider(1), readyOrder());
  await wait(2_500);
  expect(screen.getByRole("listitem", { name: /Offer for order/ })).toBeInTheDocument();
  expect(option(1)).toHaveTextContent("1 offer waiting");
});

test("an accepted order is shown only after the backend has confirmed it", async () => {
  backend.moveRider(rider(1).id, NEAR);
  const order = readyOrder();
  backend.addOffer(rider(1), order);
  renderApp("/rider");
  const button = await screen.findByRole("button", { name: "Accept order #000001" });
  const release = backend.hold("POST", /accept$/);

  await user.dblClick(button);

  expect(screen.getByRole("button", { name: /^Accepting…/ })).toBeDisabled();
  expect(screen.queryByText(/is yours/)).not.toBeInTheDocument();
  expect(screen.getByText("Nothing to deliver")).toBeInTheDocument();
  release();

  expect(await screen.findByText(/Order #000001 is yours/)).toBeInTheDocument();
  expect(
    await screen.findByRole("listitem", { name: "Delivery #000001" }),
  ).toBeInTheDocument();
  expect(await panel("Deliveries")).toHaveTextContent("1 of 3 places used, 2 free");
  const requests = backend.received("POST", /accept$/);
  expect(requests).toHaveLength(1);
  expect(requests[0]!.token).toMatch(rider(1).id);
});

test.each([
  ["another rider was faster", "Order was already assigned to a rider"],
  ["the offer has expired", "Offer has expired"],
  ["the rider is offline", "You are offline. Send your location, then try again"],
  ["there is no free place", "You already have the maximum number of active orders"],
])("the reason is shown if %s", async (_name, detail) => {
  backend.moveRider(rider(1).id, NEAR);
  backend.addOffer(rider(1), readyOrder());
  renderApp("/rider");
  backend.disturb("POST", /accept$/, { kind: "answer", status: 409, detail });

  await user.click(await screen.findByRole("button", { name: "Accept order #000001" }));

  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("You did not get order #000001.");
  expect(alert).toHaveTextContent(detail);
  // A clear refusal is not repeated.
  expect(backend.received("POST", /accept$/)).toHaveLength(1);
  expect(screen.getByText("Nothing to deliver")).toBeInTheDocument();
});

test("two riders accept the same order, and one of them gets it", async () => {
  const order = readyOrder();
  for (const number of [1, 2]) {
    backend.moveRider(rider(number).id, NEAR);
    backend.addOffer(rider(number), order);
  }
  renderApp("/rider?rider=2");
  const button = await screen.findByRole("button", { name: "Accept order #000001" });
  // Somebody else is faster, in the time between two questions.
  backend.change(order.id, { rider_id: rider(1).id, dispatch_status: "ASSIGNED" });
  await user.click(button);

  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Order was already assigned to a rider",
  );
  await waitFor(() =>
    expect(screen.queryByRole("listitem", { name: /Offer/ })).not.toBeInTheDocument(),
  );
  await user.click(option(1));
  expect(
    await screen.findByRole("listitem", { name: "Delivery #000001" }),
  ).toBeInTheDocument();
});

test("after a lost answer, the same acceptance is sent again and succeeds", async () => {
  backend.moveRider(rider(1).id, NEAR);
  backend.addOffer(rider(1), readyOrder());
  renderApp("/rider");
  backend.disturb("POST", /accept$/, { kind: "lost-answer" });

  await user.click(await screen.findByRole("button", { name: "Accept order #000001" }));
  await wait(3_000);

  expect(await screen.findByText(/Order #000001 is yours/)).toBeInTheDocument();
  expect(backend.received("POST", /accept$/)).toHaveLength(2);
});

test("a rider picks up and delivers, and gets the place back", async () => {
  backend.moveRider(rider(1).id, NEAR);
  const assigned = { rider_id: rider(1).id, dispatch_status: "ASSIGNED" } as const;
  for (let count = 0; count < 3; count++) readyOrder(assigned);
  renderApp("/rider");
  const deliveries = await panel("Deliveries");
  await waitFor(() => expect(deliveries).toHaveTextContent("3 of 3 places used, 0 free"));
  const item = within(deliveries).getByRole("listitem", { name: "Delivery #000001" });
  expect(item).toHaveTextContent("1 Test Street");
  expect(item).toHaveTextContent("Delhi Spice Kitchen");

  await user.click(within(item).getByRole("button", { name: "Mark as picked up" }));
  await user.click(
    await within(item).findByRole("button", { name: "Mark as delivered" }),
  );

  await waitFor(() => expect(deliveries).toHaveTextContent("2 of 3 places used, 1 free"));
  expect(
    within(deliveries).queryByRole("listitem", { name: "Delivery #000001" }),
  ).not.toBeInTheDocument();
  expect(
    backend.received("POST", /status$/).map(({ body, token }) => [body, token]),
  ).toEqual([
    [{ status: "PICKED_UP" }, rider(1).token],
    [{ status: "DELIVERED" }, rider(1).token],
  ]);
});

test("riding to the customer starts the simulation", async () => {
  backend.moveRider(rider(1).id, NEAR);
  readyOrder({
    status: "PICKED_UP",
    rider_id: rider(1).id,
    dispatch_status: "ASSIGNED",
    delivery_location: { lat: 28.602, lng: 77.001 },
  });
  renderApp("/rider");
  await user.click(await screen.findByRole("button", { name: "Ride to the customer" }));
  expect(await screen.findByText("Riding to Customer of #000001")).toBeInTheDocument();
  await wait(12_000);
  // It begins where the backend has seen the rider last, and ends at the customer.
  expect(sent(1)[0]!.body).toEqual(NEAR);
  expect(sent(1).at(-1)!.body).toEqual({ lat: 28.602, lng: 77.001 });
});

test("a new session gets new riders, and the old ones stop", async () => {
  renderApp("/rider");
  await user.click(
    await screen.findByRole("button", { name: "Start sending locations" }),
  );
  const old = rider(1);
  await wait(1_000);

  // Another tab has started a new session. The page notices it with the next question.
  backend.startSession();
  await wait(15 * 60_000);

  const count = backend.received("POST", new RegExp(old.id)).length;
  expect(rider(1).id).not.toBe(old.id);
  await waitFor(() => expect(option(1)).toHaveTextContent("Offline"));
  await wait(20_000);
  expect(backend.received("POST", new RegExp(old.id))).toHaveLength(count);
  expect(sent(1)).toHaveLength(0);
});
