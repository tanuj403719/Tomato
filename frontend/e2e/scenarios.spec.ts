import type { Page, Request } from "@playwright/test";
import { type Demo, expect, test } from "./fixtures.ts";
import { findTextOutsideItsBox } from "./layout.ts";
import { expectDelivered, type OrderRecord, readRecord } from "./records.ts";

/*
 * All twelve demo scenarios, started with a click like a judge does it. The website says "Passed" by
 * itself, so afterwards the database is asked whether that is true.
 */

/** What a finished run has shown. */
interface Run {
  orderIds: string[];
  /** Records of these orders. Empty if this system has no control server. */
  records: OrderRecord[];
}

/** Presses the start button and waits until the scenario is over. */
async function play(page: Page, name: string, maximumSeconds: number): Promise<Run> {
  await page.goto("/operations/scenarios");
  await page.getByRole("button", { name: `Start ${name}` }).click();
  const run = page.getByRole("region", { name, exact: true }).first();
  await expect(run.getByText(/Keep this browser tab open/)).toBeVisible();
  const startedAt = Date.now();
  const outcome = run.getByText(
    /^(Passed: \d+ checks, all of them true\.|The scenario (failed|could not start)\.)$/,
  );
  await expect(outcome).toBeVisible({ timeout: maximumSeconds * 1000 });
  const text = (await outcome.textContent())!;
  const seconds = ((Date.now() - startedAt) / 1000).toFixed(1);
  test.info().annotations.push({ type: "result", description: `${text} ${seconds} s` });
  // On failure, the message shows what the page says about it.
  expect(text.startsWith("Passed") ? text : await run.textContent()).toMatch(/^Passed/);
  await expect(run.getByRole("list", { name: "Steps" }).getByText("Not run")).toHaveCount(
    0,
  );
  // On a wide screen, the results stand in a narrow column beside the steps.
  expect(await findTextOutsideItsBox(page)).toEqual([]);

  const links = run.getByRole("link", { name: /^Whole history/ });
  const orderIds = await links.evaluateAll((list) =>
    list.map((link) => link.getAttribute("href")!.split("/").at(-1)!),
  );
  const records = await Promise.all(orderIds.map(readRecord));
  return { orderIds, records: records.filter((record) => record !== null) };
}

/** Returns the IDs of the three riders of a demo. */
async function readRiders(demo: Demo): Promise<string[]> {
  return (await demo.session()).riders.map(({ id }) => id);
}

/** Returns who was asked for an order. */
const asked = ({ offers }: OrderRecord) => offers.map(({ rider_id }) => rider_id);

/** The refusals that belong to a scenario. Chromium writes every one of them into its console. */
const CONFLICT = /status of 409/;

test("Complete Delivery Journey", async ({ demo, page }) => {
  test.setTimeout(200_000);
  const { records } = await play(page, "Complete Delivery Journey", 150);
  expect(records.length).toBeLessThanOrEqual(1);
  for (const record of records) {
    expectDelivered(record);
    // Three riders were asked, one has accepted, and the others were told that it is over.
    expect(record.offers.map(({ status }) => status).sort()).toEqual([
      "ACCEPTED",
      "CANCELLED",
      "CANCELLED",
    ]);
  }

  // The visitor can check the result on the other pages.
  await page.getByRole("link", { name: /^Whole history/ }).click();
  await expect(page.getByText("The food has arrived.")).toBeVisible();
  await page.goBack();
  await expect(page.getByRole("list", { name: "Steps" })).toBeVisible();
  await page.getByRole("link", { name: /^Page of the customer/ }).click();
  await expect(page.getByRole("heading", { name: /^Order #/ })).toBeVisible();
  expect((await demo.session()).riders).toHaveLength(3);
});

test("Three Riders, One Order", async ({ page, demo, consoleWatch }) => {
  consoleWatch.expect(CONFLICT);
  // The browser itself is asked whether the requests really overlapped.
  const accepts: Request[] = [];
  page.on("request", (request) => {
    if (request.url().endsWith("/accept")) accepts.push(request);
  });
  const { records } = await play(page, "Three Riders, One Order", 60);
  // The run was faster than the usual question of the page, but its end is there at once.
  await expect(
    page.getByRole("region", { name: "Records of the backend" }),
  ).toContainText("Order delivered", { timeout: 2_000 });

  const tokens = accepts.slice(0, 3).map((request) => request.headers().authorization);
  expect(new Set(tokens).size, "three different riders").toBe(3);
  const timings = accepts.slice(0, 3).map((request) => request.timing());
  const lastStart = Math.max(...timings.map(({ startTime }) => startTime));
  const firstEnd = Math.min(
    ...timings.map(({ startTime, responseEnd }) => startTime + responseEnd),
  );
  expect(lastStart, "all were sent before the first answer").toBeLessThan(firstEnd);

  const riders = await readRiders(demo);
  for (const record of records) {
    expectDelivered(record);
    expect(asked(record).sort()).toEqual([...riders].sort());
    expect(record.offers.filter(({ status }) => status === "CANCELLED")).toHaveLength(2);
  }
});

test("Offer Expiration and Retry", async ({ page, demo, consoleWatch }) => {
  consoleWatch.expect(CONFLICT);
  test.setTimeout(150_000);
  const { records } = await play(page, "Offer Expiration and Retry", 120);
  const riders = await readRiders(demo);
  for (const record of records) {
    expectDelivered(record);
    const [first, second] = record.offers;
    expect(first).toMatchObject({ rider_id: riders[0], status: "EXPIRED" });
    expect(first!.expires_at - first!.offered_at, "lifetime of an offer").toBeCloseTo(30);
    expect(second).toMatchObject({ rider_id: riders[1], status: "ACCEPTED" });
    expect(second!.offered_at).toBeGreaterThanOrEqual(first!.expires_at);
  }
});

test("Offline Rider Detection", async ({ page, demo }) => {
  test.setTimeout(200_000);
  const { records } = await play(page, "Offline Rider Detection", 170);
  const riders = await readRiders(demo);
  for (const record of records) {
    expectDelivered(record);
    expect(asked(record), "the silent rider was not asked").not.toContain(riders[0]);
    expect(record.offers).toHaveLength(2);
  }
});

test("Rider Capacity Enforcement", async ({ page, demo }) => {
  test.setTimeout(120_000);
  const { records } = await play(page, "Rider Capacity Enforcement", 100);
  const [busy] = await readRiders(demo);
  records.forEach(expectDelivered);
  if (records.length) {
    expect(records.map((record) => record.rider_id === busy)).toEqual([
      true,
      true,
      true,
      false,
      true,
    ]);
    expect(records.map((record) => asked(record).includes(busy!))).toEqual([
      true,
      true,
      true,
      false,
      true,
    ]);
  }
});

test("Duplicate Order Protection", async ({ page, demo, consoleWatch }) => {
  consoleWatch.expect(CONFLICT);
  let requests = 0;
  page.on("request", (request) => {
    if (request.method() === "POST" && request.url().endsWith("/api/orders"))
      requests += 1;
  });
  const { orderIds, records } = await play(page, "Duplicate Order Protection", 30);
  expect(requests).toBe(8);
  expect(orderIds).toHaveLength(2);
  for (const record of records) {
    expect(record).toMatchObject({ status: "PLACED", history: ["PLACED"], events: 0 });
  }
  // The customer has not more orders than the two.
  await page.goto("/customer");
  await expect(page.getByRole("link", { name: /^Order #|^#/ })).toHaveCount(2);
  expect((await demo.session()).customers[0]!.id).toBeTruthy();
});

test("Nearby Rider Selection", async ({ page, demo }) => {
  const { records } = await play(page, "Nearby Rider Selection", 50);
  const riders = await readRiders(demo);
  for (const record of records) {
    expectDelivered(record);
    expect(asked(record).sort()).toEqual([riders[0], riders[1]].sort());
    expect(record.rider_id).toBe(riders[0]);
  }
});

/** Checks that an order was cancelled, refunded exactly once, and never sent to dispatch. */
function expectRefunded(record: OrderRecord) {
  expect(record).toMatchObject({
    status: "CANCELLED",
    payment_status: "REFUNDED",
    history: ["PLACED", "CANCELLED"],
    payments: 1,
    events: 0,
    jobs: 0,
    offers: [],
    rider_id: null,
    refund_events: ["REQUESTED", "SUCCEEDED"],
  });
  expect(record.refunds).toHaveLength(1);
}

test("Restaurant Acceptance Timeout", async ({ page, demo, consoleWatch }) => {
  consoleWatch.expect(CONFLICT);
  test.setTimeout(320_000);
  const { records } = await play(page, "Restaurant Acceptance Timeout", 280);
  records.forEach(expectRefunded);
  expect((await demo.session()).restaurants).toHaveLength(3);
});

test("Restaurant Rejection and Refund", async ({ page, demo, consoleWatch }) => {
  consoleWatch.expect(CONFLICT, /status of 403/);
  test.setTimeout(120_000);
  const { records } = await play(page, "Restaurant Rejection and Refund", 100);
  records.forEach(expectRefunded);
  expect((await demo.session()).restaurants).toHaveLength(3);
});

test("Multiple Customers and Restaurants", async ({ page, demo, consoleWatch }) => {
  consoleWatch.expect(/status of 40[349]/);
  test.setTimeout(240_000);
  const { orderIds, records } = await play(
    page,
    "Multiple Customers and Restaurants",
    220,
  );
  expect(orderIds).toHaveLength(4);
  records.forEach(expectDelivered);
  expect((await demo.session()).customers).toHaveLength(3);
});

test("Restaurant Acceptance Near Timeout", async ({ page, demo, consoleWatch }) => {
  consoleWatch.expect(CONFLICT);
  test.setTimeout(320_000);
  const { orderIds, records } = await play(
    page,
    "Restaurant Acceptance Near Timeout",
    280,
  );
  expect(orderIds).toHaveLength(3);
  for (const record of records) {
    if (record.status === "CANCELLED") expectRefunded(record);
    else {
      expect(record).toMatchObject({
        status: "ACCEPTED",
        payment_status: "SUCCEEDED",
        refunds: null,
      });
    }
  }
  expect((await demo.session()).customers).toHaveLength(3);
});

test("Duplicate Refund Protection", async ({ page, demo, consoleWatch }) => {
  consoleWatch.expect(CONFLICT);
  test.setTimeout(120_000);
  const { records } = await play(page, "Duplicate Refund Protection", 100);
  records.forEach(expectRefunded);
  expect((await demo.session()).customers).toHaveLength(3);
});

test("a cancelled scenario stops, and its order can be finished", async ({
  page,
  demo,
}) => {
  test.setTimeout(90_000);
  await page.goto("/operations/scenarios");
  await page.getByRole("button", { name: "Start Offer Expiration and Retry" }).click();
  await expect(page.getByText(/^The rider does not answer/)).toBeVisible({
    timeout: 30_000,
  });
  // Another page, where the banner offers the same button.
  await page.getByRole("link", { name: "Fleet map", exact: true }).first().click();
  const banner = page.getByRole("complementary", { name: "Demo scenario" });
  await expect(banner).toContainText("Offer Expiration and Retry: running");
  await banner.getByRole("button", { name: "Cancel" }).click();
  await expect(banner).toContainText("cancelled");
  await banner.getByRole("link", { name: "Show the result" }).click();
  await expect(page.getByText("The scenario was cancelled.")).toBeVisible();
  const link = page.getByRole("link", { name: /^Whole history/ });
  const orderId = (await link.getAttribute("href"))!.split("/").at(-1)!;
  const left = await readRecord(orderId);
  if (left) expect(left).toMatchObject({ status: "READY", rider_id: null });

  // Nothing is deleted. The order is delivered through the normal API.
  await page.getByRole("button", { name: "Finish the open orders" }).click();
  await expect(page.getByText(/^Passed: /)).toBeVisible({ timeout: 60_000 });
  const finished = await readRecord(orderId);
  if (finished) expect(finished.status).toBe("DELIVERED");
  expect((await demo.session()).riders).toHaveLength(3);
});

test("two tabs cannot play scenarios at the same time", async ({ page, demo }) => {
  await page.goto("/operations/scenarios");
  const other = await demo.openTab("/operations/scenarios");
  // This one waits for an offer to expire, so the other tab has enough time to notice it.
  await page.getByRole("button", { name: "Start Offer Expiration and Retry" }).click();
  await expect(other.getByText("A scenario is running in another tab.")).toBeVisible();
  const start = other.getByRole("button", { name: "Start Duplicate Order Protection" });
  await expect(start).toBeDisabled();

  await page.getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByText("The scenario was cancelled.")).toBeVisible();
  await expect(start).toBeEnabled();
});

test("a reload ends a scenario, and the page says what is left", async ({
  page,
  demo,
}) => {
  await page.goto("/operations/scenarios");
  await page.getByRole("button", { name: "Start Offer Expiration and Retry" }).click();
  await expect(page.getByText(/^The rider does not answer/)).toBeVisible({
    timeout: 30_000,
  });
  // The browser asks whether we really want to leave.
  const question = page.waitForEvent("dialog").then((dialog) => {
    expect(dialog.type()).toBe("beforeunload");
    return dialog.accept();
  });
  await page.reload();
  await question;

  await expect(page.getByText(/was interrupted, because this page/)).toBeVisible();
  await expect(page.getByText(/It was at the step “Nobody answers/)).toContainText(
    "order #",
  );
  await expect(page.getByRole("button", { name: /^Start Three Riders/ })).toBeEnabled();
  expect((await demo.session()).riders).toHaveLength(3);
});
