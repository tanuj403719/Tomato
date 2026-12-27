import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, test } from "vitest";
import { portals } from "@/config/portals";
import { operationsSectionList } from "@/features/operations/sections";
import { startFakeBackend } from "@/test/fakeBackend";
import { renderApp } from "@/test/renderApp";

beforeEach(() => {
  // These tests are about pages. Nobody has started a demo.
  startFakeBackend();
});

/** Finds the heading of the current page. */
const pageTitle = () => screen.getByRole("heading", { level: 1 }).textContent;

test("the landing page leads to all four interfaces", () => {
  renderApp();

  const board = screen.getByRole("region", { name: "Choose an interface" });
  const targets = within(board)
    .getAllByRole("link")
    .map((link) => link.getAttribute("href"));

  expect(targets).toEqual(["/operations", "/customer", "/restaurant", "/rider"]);
  expect(document.title).toBe("Tomato Live");
});

test("a line of the board opens its interface", async () => {
  const router = renderApp();
  await userEvent.click(screen.getByRole("link", { name: /^Dispatch Control Center/ }));
  expect(router.state.location.pathname).toBe("/operations");
  expect(pageTitle()).toBe("Dispatch Control Center");
});

test("the landing page shows the real order of the lifecycle", () => {
  renderApp();
  const route = screen.getByRole("region", { name: "From placed to delivered" });
  expect(
    within(route)
      .getAllByRole("heading", { level: 3 })
      .map((stop) => stop.textContent),
  ).toEqual([
    "Placed",
    "Paid",
    "Accepted",
    "Ready",
    "Assigned",
    "Picked up",
    "Delivered",
  ]);
});

test("the header leads from one interface to the next", async () => {
  renderApp();
  for (const { shortName, name } of portals.filter(
    ({ path }) => path !== "/operations",
  )) {
    const header = screen.getByRole("navigation", { name: "Interfaces" });
    await userEvent.click(within(header).getByRole("link", { name: shortName }));

    expect(pageTitle()).toBe(name);
    expect(document.title).toBe(`${name} | Tomato Live`);
    expect(within(header).getByRole("link", { name: shortName })).toHaveAttribute(
      "aria-current",
      "page",
    );
  }
});

test("the control center has a page for every entry of its sidebar", async () => {
  renderApp("/operations");
  const sidebar = screen.getByRole("navigation", { name: "Control center" });
  for (const { title } of operationsSectionList) {
    const link = within(sidebar).getByRole("link", { name: new RegExp(title) });
    await userEvent.click(link);
    expect(pageTitle()).toBe(title);
    expect(link).toHaveAttribute("aria-current", "page");
  }
  // Only the exact address counts as the overview.
  expect(within(sidebar).getByRole("link", { name: "Overview" })).not.toHaveAttribute(
    "aria-current",
  );
});

test.each(["/nope", "/customer/nope", "/operations/nope"])(
  "%s shows the 404 page with a way back",
  async (path) => {
    const router = renderApp(path);
    expect(pageTitle()).toBe("Page not found");
    expect(screen.getByText(path)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("link", { name: "Go to the home page" }));
    expect(router.state.location.pathname).toBe("/");
  },
);

test("the menu of small screens closes after choosing a page", async () => {
  renderApp("/customer");
  await userEvent.click(screen.getByRole("button", { name: "Open menu" }));
  const menu = screen.getByRole("dialog", { name: "Interfaces" });

  await userEvent.click(within(menu).getByRole("link", { name: "Rider Portal" }));

  expect(pageTitle()).toBe("Rider Portal");
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
});

test("the focus moves to the content after a page change, but not on the first visit", async () => {
  renderApp("/customer");
  expect(document.body).toHaveFocus();

  await userEvent.click(screen.getByRole("link", { name: "Rider" }));

  await waitFor(() => expect(screen.getByRole("main")).toHaveFocus());
});
