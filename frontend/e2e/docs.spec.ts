import { expect, test } from "./fixtures.ts";

/** From here, the browser loads Swagger UI. See app/routes/docs.py. */
const SOURCE = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.36.0/swagger-ui.css";

/** Whether the server with Swagger UI can be reached. */
const isOnline = () =>
  fetch(SOURCE, { method: "HEAD" }).then(
    ({ ok }) => ok,
    () => false,
  );

/*
 * Only a real browser can show that this page works. It compares the files with their checksums and
 * enforces the Content Security Policy. Whatever it refuses appears in its console, and every message
 * there lets the test fail.
 */
test("the API documentation can be read and tried out", async ({ page }) => {
  test.skip(!(await isOnline()), "Swagger UI comes from the internet");
  await page.goto("/");
  await page.getByRole("link", { name: "API documentation" }).click();
  await expect(page).toHaveURL("/docs");
  await expect(page.getByRole("heading", { name: /Tomato Live/ })).toBeVisible();
  await expect(page.locator("[data-path='/api/orders']").first()).toBeVisible();

  const health = page.locator(".opblock", { has: page.locator("[data-path='/health']") });
  await health.getByRole("button").first().click();
  await health.getByRole("button", { name: "Try it out" }).click();
  await health.getByRole("button", { name: "Execute" }).click();
  await expect(health.locator(".live-responses-table")).toContainText("healthy");
});
