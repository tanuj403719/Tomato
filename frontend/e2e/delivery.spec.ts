import { expect, shortId, test } from "./fixtures.ts";
import { expectDelivered, readRecord } from "./records.ts";

/*
 * One order from the first click to the front door, by hand and through all four portals. Every
 * person has a tab of their own, as if they sat in different places.
 */

test("an order travels through all portals, and everybody sees it live", async ({
  demo,
  page: customer,
}) => {
  test.setTimeout(150_000);

  // The dispatch team watches from the beginning.
  const operations = await demo.openTab("/operations");
  /** Reads a tile of the overview: its value and its explanation. */
  const tile = (name: string) =>
    operations.locator("dl > div").filter({
      has: operations.locator("dt", { hasText: new RegExp(`^${name}$`) }),
    });
  await expect(tile("Riders online")).toContainText("0of 3");

  // 1. The riders start their phones.
  const rider = await demo.openTab("/rider");
  /** Finds the button of a rider. */
  const option = (number: number) =>
    rider
      .getByRole("group", { name: "Rider" })
      .getByRole("button", { name: new RegExp(`Demo Rider ${number}`) });
  for (const number of [1, 2, 3]) {
    await option(number).click();
    await rider.getByRole("button", { name: "Start sending locations" }).click();
    await expect(rider.getByText(/^Last location confirmed/)).toBeVisible();
  }
  await expect(tile("Riders online")).toContainText("3of 3");

  // 2. The customer orders, and follows the order live from the first moment on.
  await customer.getByRole("link", { name: "Open Customer Portal" }).click();
  await customer.getByRole("button", { name: "Place order" }).click();
  await expect(customer.getByRole("heading", { name: /^Order #/ })).toBeVisible();
  const orderId = new URL(customer.url()).pathname.split("/").at(-1)!;
  const short = shortId(orderId);
  const live = customer.getByRole("status", { name: "Live connection" });
  await expect(live).toContainText("Live");

  // 3. The restaurant cannot cook before the payment.
  const restaurant = await demo.openTab("/restaurant");
  await expect(restaurant.getByRole("article", { name: `Order ${short}` })).toBeVisible();
  await expect(
    restaurant.getByRole("button", { name: `Accept order ${short}` }),
  ).toHaveCount(0);
  await customer.getByRole("button", { name: /^Pay/ }).click();
  await expect(customer.getByText("Paid", { exact: true }).first()).toBeVisible();

  // 4. The restaurant works on it.
  await restaurant.getByRole("button", { name: `Accept order ${short}` }).click();
  await restaurant.getByRole("button", { name: `Mark as ready ${short}` }).click();
  await expect(
    restaurant.getByRole("region", { name: /^Ready for pickup/ }).getByText(short),
  ).toBeVisible();

  // 5. The dispatch worker has asked the riders by itself, and the second one accepts.
  await option(2).click();
  const offer = rider.getByRole("listitem", { name: `Offer for order ${short}` });
  await expect(offer.getByText(/^\d+ s left$/)).toBeVisible();
  await expect(tile("Open offers")).toContainText("3");
  await offer.getByRole("button", { name: /^Accept/ }).click();
  await expect(rider.getByText(`Order ${short} is yours`)).toBeVisible();
  await expect(tile("Places taken")).toContainText("1of 9");

  // 6. The customer sees who comes, and where they are.
  const tracking = customer.getByRole("region", { name: "Rider" });
  await expect(tracking.getByText("Rider assigned")).toBeVisible();
  const positions = tracking.getByRole("list", { name: "Positions on the map" });
  await expect(positions).toContainText("Your rider");
  const before = await positions.textContent();

  await rider.getByRole("button", { name: "Ride to the restaurant" }).click();
  await expect.poll(() => positions.textContent()).not.toBe(before);
  await expect(rider.getByText("Sending the same place")).toBeVisible({
    timeout: 45_000,
  });
  await rider.getByRole("button", { name: "Mark as picked up" }).click();
  const progress = customer.getByRole("list", { name: "Progress of the order" });
  await expect(progress.locator("[aria-current=step]")).toContainText("Picked up");

  // 7. The customer's page is told about the delivery, and then hides where the rider is.
  await rider.getByRole("button", { name: "Mark as delivered" }).click();
  await expect(live).toContainText("Delivery completed");
  await expect(positions).not.toContainText("Your rider");
  await expect(rider.getByText("0 of 3 places used, 3 free")).toBeVisible();
  await expect(tile("Delivered")).toContainText("1of 1");

  // 8. The control center has written everything down.
  await operations.goto(`/operations/orders/${orderId}`);
  const offers = operations.getByRole("table", { name: /Offers for this order/ });
  await expect(offers.locator("tbody tr")).toHaveCount(3);
  await expect(offers.locator("tbody tr", { hasText: "Accepted" })).toHaveCount(1);

  const record = await readRecord(orderId);
  if (record) {
    expectDelivered(record);
    expect(record.rider_id).toBe((await demo.session()).riders[1]!.id);
  }
});

test("pressing the button twice, or paying twice, changes nothing", async ({
  demo,
  page,
}) => {
  await page.goto("/customer");
  await page.getByRole("button", { name: "Place order" }).dblclick();
  await expect(page.getByRole("heading", { name: /^Order #/ })).toBeVisible();
  const orderId = new URL(page.url()).pathname.split("/").at(-1)!;
  await page.getByRole("button", { name: /^Pay/ }).dblclick();
  await expect(page.getByText("Paid", { exact: true }).first()).toBeVisible();
  // The same payment once more, past the website.
  const customer = (await demo.session()).customers[0]!;
  const again = await page.request.post(`/api/demo/orders/${orderId}/payment`, {
    headers: { Authorization: `Bearer ${customer.token}`, "X-Demo-Request": "1" },
  });
  expect(again.status()).toBe(200);

  await page.goto("/customer");
  await expect(page.getByRole("link", { name: shortId(orderId) })).toHaveCount(1);
  const orders = await page.request.get("/api/orders?limit=50", {
    headers: { Authorization: `Bearer ${customer.token}` },
  });
  expect(((await orders.json()) as { orders: unknown[] }).orders).toHaveLength(1);
  const record = await readRecord(orderId);
  if (record) expect(record).toMatchObject({ payments: 1, history: ["PLACED"] });
});
