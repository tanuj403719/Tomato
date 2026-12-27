import { CONTROL_URL } from "./environment.ts";
import { expect, placeOrder, send, shortId, test } from "./fixtures.ts";
import { control, expectDelivered, readRecord } from "./records.ts";

/*
 * Real failures: programs and servers of the isolated copy are stopped while somebody looks at the
 * website. Nothing of this is possible for visitors of the website.
 */

test.skip(!CONTROL_URL, "This system has no control server");

/** Answers of a proxy or a server that is not there. The browser writes each one down. */
const UNREACHABLE =
  /status of (502|503|504)|ERR_CONNECTION|ERR_INCOMPLETE_CHUNKED|network error/i;

test("the live connection comes back after a restart of the API", async ({
  demo,
  page,
  consoleWatch,
}) => {
  consoleWatch.expect(UNREACHABLE);
  const order = await demo.createOrder("PLACED");
  await page.goto(`/customer/orders/${order.id}`);
  const live = page.getByRole("status", { name: "Live connection" });
  await expect(live).toContainText("Live");

  try {
    await control("api", "stop");
    await expect(live).toContainText("Reconnecting");
  } finally {
    await control("api", "start");
  }
  await expect(live).toContainText("Live", { timeout: 30_000 });
  // A fresh snapshot, and changes arrive again.
  await page.getByRole("button", { name: /^Pay/ }).click();
  await expect(page.getByText("Paid", { exact: true }).first()).toBeVisible();
});

test("a network failure on the visitor's side does the same", async ({
  demo,
  page,
  context,
  consoleWatch,
}) => {
  consoleWatch.expect(/ERR_INTERNET_DISCONNECTED/, UNREACHABLE);
  const order = await demo.createOrder("PLACED");
  await page.goto("/customer");
  const link = page.getByRole("link", { name: shortId(order.id) });
  await expect(link).toBeVisible();
  await context.setOffline(true);
  await link.click();
  await expect(page.getByRole("alert")).toContainText("The API is not reachable");
  await context.setOffline(false);
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByRole("status", { name: "Live connection" })).toContainText(
    "Live",
    { timeout: 30_000 },
  );
});

test("without the dispatch worker, the pages say so, and its work is not lost", async ({
  demo,
  page,
}) => {
  await demo.moveRider(0, { lat: 0.002, lng: 0 });
  let orderId = "";
  try {
    await control("worker-1", "stop");
    await page.goto("/operations");
    const status = page.getByRole("region", { name: "System status" });
    await expect(status).toContainText(/Dispatch worker.*Stopped/);

    // A scenario does not start, and names the reason.
    await page.goto("/operations/scenarios");
    await page.getByRole("button", { name: "Start Nearby Rider Selection" }).click();
    await expect(page.getByText("The scenario could not start.")).toBeVisible();
    await expect(page.getByText(/Dispatch worker: Stopped\./).first()).toBeVisible();

    // The kitchen can still finish its work.
    orderId = (await demo.createOrder("READY")).id;
    await page.waitForTimeout(2_000);
    expect(await readRecord(orderId)).toMatchObject({ status: "READY", jobs: 0 });
  } finally {
    await control("worker-1", "start");
  }
  await expect
    .poll(async () => (await readRecord(orderId))!.offers.length, { timeout: 30_000 })
    .toBe(1);
  expect(await readRecord(orderId)).toMatchObject({ jobs: 1, published_events: 1 });
});

test("during a failure of Redis, orders are still taken, and dispatched afterwards", async ({
  demo,
  page,
  consoleWatch,
}) => {
  test.setTimeout(120_000);
  consoleWatch.expect(UNREACHABLE);
  // The cookie of a demo is looked up in Redis. So everything that needs it happens before.
  const { request } = page;
  const { customers, restaurants } = await demo.session();
  const [customer, restaurant] = [customers[0]!, restaurants[0]!];
  const place = await demo.restaurant();
  const { id: orderId } = await demo.createOrder("ACCEPTED");
  await page.goto("/operations");
  try {
    await control("redis", "stop");
    await expect(page.getByText("Unavailable").first()).toBeVisible();
    // Customers and kitchens only need PostgreSQL.
    expect((await placeOrder(request, customer.token, place)).status()).toBe(201);
    const ready = await send(
      request,
      "POST",
      `/api/orders/${orderId}/status`,
      restaurant.token,
      { data: { status: "READY" } },
    );
    expect(ready.status()).toBe(200);
    // The message for the dispatch worker waits in PostgreSQL.
    expect(await readRecord(orderId)).toMatchObject({
      status: "READY",
      events: 1,
      published_events: 0,
    });
  } finally {
    await control("redis", "start");
  }
  await expect
    .poll(async () => (await readRecord(orderId))!.published_events, { timeout: 60_000 })
    .toBe(1);

  // The helper of the scenarios finds a rider for the order and delivers it.
  await page.goto("/operations/scenarios");
  await page.getByRole("button", { name: "Start Nearby Rider Selection" }).click();
  await expect(page.getByText("The scenario could not start.")).toBeVisible();
  await page.getByRole("button", { name: "Finish the open orders" }).click();
  await expect(page.getByText(/^Passed: /)).toBeVisible({ timeout: 60_000 });
  expectDelivered((await readRecord(orderId))!);
});
