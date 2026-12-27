import {
  expect,
  test as base,
  type APIRequestContext,
  type APIResponse,
  type BrowserContext,
  type Page,
} from "@playwright/test";
import { ACCESS_CODE } from "./environment.ts";
import type { DemoSession, Order, Restaurant } from "../src/types/api.ts";

/** One transparent pixel, instead of an image from the map server. */
const EMPTY_TILE = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mM4c+bMfwAIQANy5kMtrgAAAABJRU5ErkJggg==",
  "base64",
);

/** Collects what the browser complains about. A test fails if there is anything unexpected. */
export class ConsoleWatch {
  readonly messages: string[] = [];
  // Firefox gives the scripts of Playwright this name. What they cause is not our fault.
  private readonly expected = [/debugger eval code/];

  /** Allows messages, for example because the test provokes a refusal on purpose. */
  expect(...patterns: RegExp[]) {
    this.expected.push(...patterns);
  }

  /** Returns the messages that nobody has expected. */
  get problems(): string[] {
    return this.messages.filter(
      (message) => !this.expected.some((pattern) => pattern.test(message)),
    );
  }
}

/** Writes an ID like the website does: "#1A2B3C". */
export const shortId = (id: string) => `#${id.slice(0, 6).toUpperCase()}`;

/** A visitor with a running demo, and direct access to the API behind the website. */
export class Demo {
  readonly page: Page;
  readonly context: BrowserContext;

  constructor(page: Page) {
    this.page = page;
    this.context = page.context();
  }

  /** Enters the code on the landing page, as a judge does. */
  async start() {
    await this.page.goto("/");
    await this.page.getByLabel("Access code").fill(ACCESS_CODE);
    await this.page.getByRole("button", { name: "Start demo" }).click();
    await expect(this.page.getByRole("button", { name: "End demo" })).toBeVisible();
  }

  /** Reads the IDs and fresh tokens of the demo, with the cookie of this browser. */
  async session(): Promise<DemoSession> {
    const answer = await this.context.request.get("/api/demo/session");
    return ((await answer.json()) as { session: DemoSession }).session;
  }

  /** Reads the first of the three restaurants. */
  async restaurant(): Promise<Restaurant> {
    const answer = await this.context.request.get("/api/demo/restaurants");
    return ((await answer.json()) as { restaurants: Restaurant[] }).restaurants[0]!;
  }

  /** Opens a page of the website in another tab of the same browser. */
  async openTab(path: string): Promise<Page> {
    const tab = await this.context.newPage();
    await tab.goto(path);
    return tab;
  }

  /**
   * Places an order through the API, and brings it as far as wanted. For tests in which this part
   * was not the question.
   */
  async createOrder(status: "PLACED" | "ACCEPTED" | "READY"): Promise<Order> {
    const { request } = this.context;
    const { customers, restaurants } = await this.session();
    const [customer, restaurant] = [customers[0]!, restaurants[0]!];
    let order = await readJson<Order>(
      await placeOrder(request, customer.token, await this.restaurant()),
    );
    if (status === "PLACED") return order;
    order = await readJson(
      await send(
        request,
        "POST",
        `/api/demo/orders/${order.id}/payment`,
        customer.token,
        {
          headers: { "X-Demo-Request": "1" },
        },
      ),
    );
    for (const next of status === "READY" ? ["ACCEPTED", "READY"] : ["ACCEPTED"]) {
      order = await readJson(
        await send(request, "POST", `/api/orders/${order.id}/status`, restaurant.token, {
          data: { status: next },
        }),
      );
    }
    return order;
  }

  /** Reports a position for a rider, as their phone would. */
  async moveRider(index: number, offset: { lat: number; lng: number }) {
    const rider = (await this.session()).riders[index]!;
    const place = await this.restaurant();
    await readJson(
      await send(
        this.context.request,
        "POST",
        `/api/riders/${rider.id}/location`,
        rider.token,
        { data: { lat: place.latitude + offset.lat, lng: place.longitude + offset.lng } },
      ),
    );
  }
}

/** Sends a request past the website, as another program or an attacker would. */
export function send(
  request: APIRequestContext,
  method: string,
  path: string,
  token: string | null,
  options: { data?: unknown; headers?: Record<string, string> } = {},
): Promise<APIResponse> {
  return request.fetch(path, {
    method,
    data: options.data,
    headers: { ...(token && { Authorization: `Bearer ${token}` }), ...options.headers },
  });
}

/** Places an order near the restaurant. It needs only the token, and no cookie. */
export function placeOrder(
  request: APIRequestContext,
  token: string,
  restaurant: Restaurant,
): Promise<APIResponse> {
  return send(request, "POST", "/api/orders", token, {
    data: {
      restaurant_id: restaurant.id,
      delivery_address: "9 Test Street",
      delivery_location: {
        lat: restaurant.latitude + 0.004,
        lng: restaurant.longitude + 0.004,
      },
      total: 100,
    },
    headers: { "Idempotency-Key": crypto.randomUUID() },
  });
}

/**
 * Ends the demo of a browser, if there is one, so that its place is free for the next visitor. After
 * a test about failures, the server may be out of reach. That must not change the result.
 */
async function endDemo(context: BrowserContext) {
  await context.request
    .delete("/api/demo/session", { headers: { "X-Demo-Request": "1" } })
    .catch(() => undefined);
}

/** Answers requests for map images itself. */
function replaceMapTiles(context: BrowserContext) {
  return context.route("https://tile.openstreetmap.org/**", (route) =>
    route.fulfill({ contentType: "image/png", body: EMPTY_TILE }),
  );
}

/** Reads an answer that must be a success. */
async function readJson<T>(answer: APIResponse): Promise<T> {
  expect(answer.ok(), `${answer.url()}: ${answer.status()}`).toBe(true);
  return (await answer.json()) as T;
}

/** Everything a test can ask for by name. */
interface Fixtures {
  /** A demo that has just begun, in the page of the test. */
  demo: Demo;
  /** Somebody else with a demo of their own, in a second browser. */
  stranger: Demo;
  /** What the browser has complained about. Checked at the end of every test. */
  consoleWatch: ConsoleWatch;
}

export const test = base.extend<Fixtures>({
  // Tests must not cost the volunteers of OpenStreetMap anything, and must work without internet.
  context: async ({ context }, use) => {
    await replaceMapTiles(context);
    await use(context);
    await endDemo(context);
  },
  consoleWatch: [
    async ({ context }, use) => {
      const watch = new ConsoleWatch();
      context.on("weberror", (error) => watch.messages.push(String(error.error())));
      context.on("console", (message) => {
        if (["error", "warning"].includes(message.type())) {
          watch.messages.push(message.text());
        }
      });
      await use(watch);
      expect(watch.problems, "messages in the console of the browser").toEqual([]);
    },
    { auto: true },
  ],
  demo: async ({ page }, use) => {
    const demo = new Demo(page);
    await demo.start();
    await use(demo);
  },
  stranger: async ({ browser }, use) => {
    const context = await browser.newContext();
    await replaceMapTiles(context);
    const stranger = new Demo(await context.newPage());
    await stranger.start();
    await use(stranger);
    await endDemo(context);
    await context.close();
  },
});

export { expect };
