import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach, vi } from "vitest";

// Runs before every test file. Some files test the API layer without a browser, so there is no
// window in them.
if (typeof window !== "undefined") {
  // jsdom has no screen and cannot scroll. The router calls this after each page change.
  window.scrollTo = vi.fn();

  // Removes the components of the last test from the page.
  afterEach(cleanup);
}
