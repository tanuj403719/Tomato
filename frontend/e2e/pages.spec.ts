import { readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import type { Page } from "@playwright/test";
import type { AxeResults } from "axe-core";
import { type Demo, expect, shortId, test } from "./fixtures.ts";
import { findTextOutsideItsBox } from "./layout.ts";

/*
 * Every page of the website, opened directly by its address, as after a reload or from a bookmark.
 * The checks are the same for all: does it work, can everybody use it, is the console quiet?
 */

/** The same address with the same data, as every test needs it. */
interface PageCase {
  name: string;
  /** The address, if a demo is running. */
  path: (orderId: string) => string;
  /** Main heading. */
  heading: RegExp;
  /** Something that only appears once the data has arrived. */
  content: (orderId: string) => RegExp;
}

const CASES: PageCase[] = [
  {
    name: "landing page",
    path: () => "/",
    heading: /./,
    content: () => /End demo/,
  },
  {
    name: "customer portal",
    path: () => "/customer",
    heading: /Customer/,
    content: (id) => new RegExp(shortId(id)),
  },
  {
    name: "order of the customer",
    path: (id) => `/customer/orders/${id}`,
    heading: /Customer Portal/,
    content: (id) => new RegExp(`Order ${shortId(id)}`),
  },
  {
    name: "restaurant portal",
    path: () => "/restaurant",
    heading: /Restaurant/,
    content: (id) => new RegExp(shortId(id)),
  },
  {
    name: "rider portal",
    path: () => "/rider?rider=1",
    heading: /Rider/,
    content: (id) => new RegExp(shortId(id)),
  },
  {
    name: "operations overview",
    path: () => "/operations",
    heading: /Dispatch Control Center/,
    content: () => /Riders online/,
  },
  {
    name: "fleet map",
    path: () => "/operations/map",
    heading: /Fleet map/,
    content: () => /Demo Rider 1/,
  },
  {
    name: "orders",
    path: () => "/operations/orders",
    heading: /Orders/,
    content: (id) => new RegExp(shortId(id)),
  },
  {
    name: "one order",
    path: (id) => `/operations/orders/${id}`,
    heading: /Order details/,
    content: (id) => new RegExp(`Order ${shortId(id)}`),
  },
  {
    name: "riders",
    path: () => "/operations/riders",
    heading: /Riders/,
    content: () => /Demo Rider 3/,
  },
  {
    name: "dispatch activity",
    path: () => "/operations/activity",
    heading: /Dispatch activity/,
    content: (id) => new RegExp(shortId(id)),
  },
  {
    name: "performance",
    path: () => "/operations/performance",
    heading: /Performance/,
    content: () => /Speed of your orders/,
  },
  {
    name: "scenarios",
    path: () => "/operations/scenarios",
    heading: /Demo scenarios/,
    content: () => /Complete Delivery Journey/,
  },
  {
    name: "unknown address",
    path: () => "/operations/does-not-exist",
    heading: /not found|does not exist/i,
    content: () => /./,
  },
];

/** Widths of a small phone, a phone, a tablet and a computer. */
const WIDTHS = [320, 375, 768, 1280];

const AXE = createRequire(import.meta.url).resolve("axe-core/axe.min.js");

/** Lists violations of the accessibility rules that a program can find. */
async function findViolations(page: Page): Promise<string[]> {
  await page.evaluate(await readFile(AXE, "utf8"));
  const { violations } = await page.evaluate(() =>
    (
      window as unknown as { axe: { run: (options: object) => Promise<AxeResults> } }
    ).axe.run({ resultTypes: ["violations"] }),
  );
  return violations.map(
    ({ id, nodes }) => `${id}: ${nodes.map(({ target }) => target.join(" ")).join(", ")}`,
  );
}

/** Checks a page that is open. */
async function inspect(page: Page) {
  // Nothing on a finished page announces something for later.
  await expect(page.locator("main")).not.toContainText(
    /under development|coming soon|\(planned\)|not implemented/i,
  );
  for (const width of WIDTHS) {
    await page.setViewportSize({ width, height: 900 });
    const widest = await page.evaluate(() => document.documentElement.scrollWidth);
    expect(widest, `no sideways scrolling at ${width} px`).toBe(width);
    expect(await findTextOutsideItsBox(page), `everything fits at ${width} px`).toEqual(
      [],
    );
  }
  expect(await findViolations(page)).toEqual([]);

  // Without a mouse, the first stop is a link that jumps over the navigation.
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
  await page.reload();
  await page.locator("h1").waitFor();
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Skip to content" })).toBeFocused();
}

/** Fills a demo, so that no page is empty. */
async function prepare(demo: Demo): Promise<string> {
  await demo.moveRider(0, { lat: 0.002, lng: 0.001 });
  const { id } = await demo.createOrder("READY");
  return id;
}

for (const { name, path, heading, content } of CASES) {
  test(`${name}: direct address, all widths, accessibility, console`, async ({
    demo,
    page,
  }) => {
    const orderId = await prepare(demo);
    await page.goto(path(orderId));
    await expect(page.locator("h1")).toHaveText(heading);
    await expect(page.locator("main")).toContainText(content(orderId));
    await inspect(page);
  });
}

test("without a demo, every page explains how to start one", async ({ page }) => {
  for (const path of [
    "/customer",
    "/customer/orders/00000000-0000-4000-8000-000000000000",
    "/restaurant",
    "/rider",
    "/operations",
    "/operations/map",
    "/operations/orders",
    "/operations/orders/00000000-0000-4000-8000-000000000000",
    "/operations/riders",
    "/operations/activity",
    "/operations/performance",
    "/operations/scenarios",
  ]) {
    await page.goto(path);
    await expect(page.getByLabel("Access code"), path).toBeVisible();
  }
  await page.goto("/");
  await expect(page.getByLabel("Access code")).toBeVisible();
  await inspect(page);
});

test("the main way through the website works with the keyboard alone", async ({
  page,
}) => {
  const { ACCESS_CODE } = await import("./environment.ts");
  await page.goto("/");
  await page.getByLabel("Access code").focus();
  await page.keyboard.type(ACCESS_CODE);
  await page.keyboard.press("Enter");
  await expect(page.getByRole("button", { name: "End demo" })).toBeVisible();
  const link = page.getByRole("link", { name: "Open Customer Portal" });
  for (let presses = 0; presses < 40; presses += 1) {
    if (await link.evaluate((element) => element === document.activeElement)) break;
    await page.keyboard.press("Tab");
  }
  await expect(link).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("button", { name: "Place order" })).toBeVisible();
  // Enter in any field sends the form.
  await page.getByLabel("Amount in ₹").focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: /^Order #/ })).toBeVisible();
});
