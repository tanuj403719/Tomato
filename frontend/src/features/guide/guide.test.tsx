import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, test } from "vitest";
import { testGuides, type GuideName, type TestGuide } from "@/features/guide/guides";
import { startFakeBackend, type FakeBackend } from "@/test/fakeBackend";
import { renderApp } from "@/test/renderApp";

let backend: FakeBackend;

beforeEach(() => {
  backend = startFakeBackend();
});

/** The address of every page with instructions. A missing page is an error of the compiler. */
const ADDRESSES: Record<GuideName, (orderId: string) => string> = {
  customer: () => "/customer",
  customerOrder: (id) => `/customer/orders/${id}`,
  restaurant: () => "/restaurant",
  rider: () => "/rider",
  overview: () => "/operations",
  map: () => "/operations/map",
  orders: () => "/operations/orders",
  order: (id) => `/operations/orders/${id}`,
  riders: () => "/operations/riders",
  activity: () => "/operations/activity",
  performance: () => "/operations/performance",
  scenarios: () => "/operations/scenarios",
};

test.each(Object.keys(ADDRESSES) as GuideName[])(
  "the page %s explains how to test it",
  async (name) => {
    backend.startSession();
    const order = backend.addOrder();
    renderApp(ADDRESSES[name](order.id));

    const heading = await screen.findByRole("heading", { name: "How to test" });
    const guide = within(heading.closest("details")!);
    const { shows, steps, result, next }: TestGuide = testGuides[name];
    expect(guide.getByText(shows)).toBeVisible();
    expect(guide.getAllByRole("listitem").map((item) => item.textContent)).toEqual(steps);
    expect(guide.getByText(result)).toBeVisible();
    const link = guide.queryByRole("link");
    expect(link?.getAttribute("href")).toBe(next?.to);
  },
);

test("the instructions can be closed", async () => {
  backend.startSession();
  renderApp("/rider");
  const heading = await screen.findByRole("heading", { name: "How to test" });
  await userEvent.click(heading);
  expect(heading.closest("details")).not.toHaveAttribute("open");
});

test("without a demo, a page only offers to start one", async () => {
  renderApp("/rider");
  await screen.findByRole("button", { name: "Start demo" });
  expect(screen.queryByRole("heading", { name: "How to test" })).toBeNull();
});

test("the landing page says what is simulated and what is real", () => {
  renderApp();
  expect(screen.getByRole("note")).toHaveTextContent(
    "Tomato Live currently uses simulated customer, restaurant and rider data. All requests, dispatch decisions and live tracking updates are processed by the actual backend. Follow the instructions provided on each page to explore the system.",
  );
});
