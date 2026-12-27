import { ACCESS_CODE } from "./environment.ts";
import { expect, send, shortId, test } from "./fixtures.ts";

/* Beginning and end of a demo, and what a visitor may see in between. */

test("a wrong code is refused by the server, and no portal opens", async ({
  page,
  consoleWatch,
}) => {
  consoleWatch.expect(/status of 403/);
  await page.goto("/");
  await page.getByLabel("Access code").fill("not-the-right-code");
  await page.getByRole("button", { name: "Start demo" }).click();
  await expect(page.getByRole("alert")).toContainText("not correct");
  for (const path of ["/customer", "/restaurant", "/rider", "/operations"]) {
    await page.goto(path);
    await expect(page.getByText("Start a demo session first")).toBeVisible();
  }
  // Without a session, the API behind these pages refuses as well.
  expect((await page.request.get("/api/demo/restaurants")).status()).toBe(401);
  expect((await page.request.get("/api/demo/operations/overview")).status()).toBe(401);
  expect((await page.request.get("/api/orders")).status()).toBe(401);
});

test("a demo survives a reload, and is the same in every tab", async ({ demo, page }) => {
  const order = await demo.createOrder("PLACED");
  await page.goto("/customer");
  await expect(page.getByRole("link", { name: shortId(order.id) })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("link", { name: shortId(order.id) })).toBeVisible();
  const other = await demo.openTab("/restaurant");
  await expect(
    other.getByRole("article", { name: `Order ${shortId(order.id)}` }),
  ).toBeVisible();
});

test("neither the code nor a token is stored, sent in an address or part of the website", async ({
  demo,
  page,
}) => {
  const addresses: string[] = [];
  const scripts: Promise<string>[] = [];
  page.on("request", (request) => addresses.push(request.url()));
  page.on("response", (response) => {
    if (/\.(js|css|html)$|\/$/.test(new URL(response.url()).pathname)) {
      scripts.push(response.text().catch(() => ""));
    }
  });
  await page.goto("/customer");
  await page.getByRole("button", { name: "Place order" }).click();
  await expect(page.getByRole("status", { name: "Live connection" })).toContainText(
    "Live",
  );

  const customer = (await demo.session()).customers[0]!;
  const signature = customer.token.split(".")[2]!;
  for (const address of addresses) {
    expect(address).not.toContain(ACCESS_CODE);
    expect(address).not.toMatch(/eyJ[\w-]+\.[\w-]+/);
  }
  const files = await Promise.all(scripts);
  expect(files.join("").length).toBeGreaterThan(100_000);
  for (const text of files) expect(text).not.toContain(ACCESS_CODE);
  // The cookie of the session is there, but no script can see it.
  const stored = await page.evaluate(() => [
    ...Object.keys(localStorage),
    ...Object.keys(sessionStorage),
    document.cookie,
  ]);
  // How far each page was scrolled, so that "back" returns to the same place.
  expect(stored).toEqual(["react-router-scroll-positions", ""]);
  expect(await page.content()).not.toContain(signature);
});

test("ending a demo closes everything that belonged to it", async ({
  demo,
  page,
  consoleWatch,
}) => {
  // The browser notes every refusal in its console, also those that the other tab needs to notice
  // the end.
  consoleWatch.expect(/status of 401/);
  const order = await demo.createOrder("READY");
  const { customers, riders } = await demo.session();
  const customer = customers[0]!;
  const other = await demo.openTab("/customer");
  await expect(other.getByText(shortId(order.id))).toBeVisible();
  await page.getByRole("button", { name: "End demo" }).click();
  await expect(page.getByLabel("Access code")).toBeVisible();
  // Nobody touches the other tab. Its next question about the order is refused, and that is how it
  // finds out.
  await expect(
    other.getByRole("heading", { name: "The demo session has ended" }),
  ).toBeVisible();
  await expect(other.getByText(shortId(order.id))).toBeHidden();

  // Tokens that somebody has copied before are useless now, although their time is not over.
  const { request } = page;
  for (const [method, path, token] of [
    ["GET", "/api/orders", customer.token],
    ["GET", `/api/orders/${order.id}`, customer.token],
    ["GET", `/api/orders/${order.id}/track`, customer.token],
    ["GET", `/api/riders/${riders[0]!.id}/offers`, riders[0]!.token],
  ] as const) {
    const answer = await send(request, method, path, token);
    expect(answer.status(), `${method} ${path}`).toBe(401);
  }
  const cookies = await page.context().cookies();
  expect(cookies.filter(({ name }) => name === "tomato_demo_session")).toEqual([]);

  // The next demo starts empty.
  await page.getByLabel("Access code").fill(ACCESS_CODE);
  await page.getByRole("button", { name: "Start demo" }).click();
  await expect(page.getByRole("button", { name: "End demo" })).toBeVisible();
  await page.goto("/customer");
  await expect(page.getByText("No orders yet")).toBeVisible();
});
