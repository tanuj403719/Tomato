import { expect, send, shortId, test } from "./fixtures.ts";
import { readRecord } from "./records.ts";

/*
 * Two visitors at the same time. Neither may see or change anything of the other, whether they use
 * the website or send requests of their own.
 */

test("the pages of a visitor show nothing of another demo", async ({
  demo,
  stranger,
  consoleWatch,
}) => {
  // The refusals that this test is about. The browser reports each of them.
  consoleWatch.expect(/status of 40[34]/);
  const order = await demo.createOrder("PLACED");
  const { page } = stranger;
  await page.goto("/customer");
  await expect(page.getByText("No orders yet")).toBeVisible();
  await page.goto("/operations/orders");
  await expect(page.getByText(shortId(order.id))).toHaveCount(0);

  // Even with the exact address.
  for (const path of [`/customer/orders/${order.id}`, `/operations/orders/${order.id}`]) {
    await page.goto(path);
    await expect(page.getByRole("alert")).toContainText(
      /do not have access|not found|does not exist/i,
    );
    await expect(page.locator("main")).not.toContainText("Test Street");
  }
});

test("requests past the website cannot reach another demo either", async ({
  demo,
  stranger,
}) => {
  await demo.moveRider(0, { lat: 0.002, lng: 0 });
  const order = await demo.createOrder("READY");
  const victim = await demo.session();
  const own = await stranger.session();
  const { request } = stranger.context;
  const [rider] = victim.riders;
  // The offer that only this rider may accept.
  let offerId = "";
  await expect
    .poll(async () => {
      const answer = await send(
        demo.context.request,
        "GET",
        `/api/riders/${rider!.id}/offers`,
        rider!.token,
      );
      offerId = ((await answer.json()) as { offer_id: string }[])[0]?.offer_id ?? "";
      return offerId;
    })
    .not.toBe("");

  const place = { lat: 28.6, lng: 77 };
  /** What the stranger tries, with their own valid tokens and cookie. */
  const attempts: [string, string, string | null, unknown?][] = [
    ["GET", `/api/orders/${order.id}`, own.customers[0]!.token],
    ["GET", `/api/orders/${order.id}`, own.restaurants[0]!.token],
    ["GET", `/api/orders/${order.id}`, own.riders[0]!.token],
    ["GET", `/api/orders/${order.id}/track`, own.customers[0]!.token],
    [
      "POST",
      `/api/orders/${order.id}/status`,
      own.restaurants[0]!.token,
      { status: "ACCEPTED" },
    ],
    [
      "POST",
      `/api/orders/${order.id}/status`,
      own.riders[0]!.token,
      { status: "PICKED_UP" },
    ],
    [
      "POST",
      `/api/orders/${order.id}/reject`,
      own.restaurants[0]!.token,
      { reason: "TECHNICAL_PROBLEM" },
    ],
    // Another restaurant and another customer of the same demo.
    ["GET", `/api/orders/${order.id}`, victim.restaurants[1]!.token],
    ["GET", `/api/orders/${order.id}`, victim.customers[1]!.token],
    ["POST", `/api/demo/orders/${order.id}/payment`, own.customers[0]!.token],
    ["GET", `/api/riders/${rider!.id}`, own.riders[0]!.token],
    ["GET", `/api/riders/${rider!.id}/offers`, own.riders[0]!.token],
    ["POST", `/api/riders/${rider!.id}/location`, own.riders[0]!.token, place],
    ["POST", `/api/riders/${rider!.id}/offers/${offerId}/accept`, own.riders[0]!.token],
    [
      "POST",
      `/api/riders/${own.riders[0]!.id}/offers/${offerId}/accept`,
      own.riders[0]!.token,
    ],
    ["GET", `/api/demo/operations/orders/${order.id}`, null],
    // The right order, but nobody who is allowed to do it.
    ["GET", `/api/orders/${order.id}`, null],
    ["GET", `/api/orders/${order.id}`, "not.a.token"],
  ];
  for (const [method, path, token, data] of attempts) {
    const answer = await send(request, method, path, token, {
      data,
      headers: { "X-Demo-Request": "1" },
    });
    expect([401, 403, 404], `${method} ${path}: ${answer.status()}`).toContain(
      answer.status(),
    );
    expect(await answer.text()).not.toContain("Test Street");
  }
  const record = await readRecord(order.id);
  if (record) {
    expect(record).toMatchObject({ status: "READY", rider_id: null, payments: 1 });
    expect(record.session_id).toBe(victim.id);
  }
});

test("a stranger cannot order in another restaurant", async ({ demo, stranger }) => {
  const restaurant = (await demo.session()).restaurants[0]!;
  const customer = (await stranger.session()).customers[0]!;
  const answer = await send(
    stranger.context.request,
    "POST",
    "/api/orders",
    customer.token,
    {
      data: {
        restaurant_id: restaurant.id,
        delivery_address: "9 Test Street",
        delivery_location: { lat: 28.6, lng: 77 },
        total: 100,
      },
      headers: { "Idempotency-Key": crypto.randomUUID() },
    },
  );
  expect(answer.status()).toBe(404);
  await demo.page.goto("/restaurant");
  await expect(demo.page.getByRole("article")).toHaveCount(0);
});

test("doors that must stay closed for visitors", async ({ demo, page }) => {
  const customer = (await demo.session()).customers[0]!;
  // Creates actors and tokens without any code. It must not exist on a public server.
  const actors = await send(page.request, "POST", "/api/eval/actors", null, {
    data: { riders: 1, customers: 1, restaurants: 1 },
  });
  expect(actors.status()).toBe(404);
  // The state of the whole server is for operators. A demo is not enough.
  const system = await send(
    page.request,
    "GET",
    "/api/operations/system",
    customer.token,
  );
  expect([401, 404]).toContain(system.status());
  // A payment message without the right signature.
  const payment = await page.request.post("/api/payments/webhook", {
    data: { event_id: "forged", type: "payment.succeeded" },
    headers: { "X-Signature": "0".repeat(64) },
  });
  expect([400, 401, 422]).toContain(payment.status());
  // Another website cannot start or end a demo in the name of a visitor.
  const foreign = await page.request.delete("/api/demo/session");
  expect(foreign.status()).toBe(403);
});
