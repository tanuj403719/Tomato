import { render } from "@testing-library/react";
import { createMemoryRouter } from "react-router";
import { RouterProvider } from "react-router/dom";
import { AppProviders } from "@/features/AppProviders";
import { createQueryClient } from "@/lib/queryClient";
import { routes } from "@/routes/routes";

/**
 * Shows the complete website at an address, with the real routes and layouts.
 *
 * A memory router keeps the address in a variable instead of the address bar. Every call has an
 * empty store, so tests cannot influence each other.
 *
 * @param path - Address of the first page, for example "/customer".
 * @returns The router, to read the current address.
 */
export function renderApp(path = "/") {
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  render(
    <AppProviders queryClient={createQueryClient()}>
      <RouterProvider router={router} />
    </AppProviders>,
  );
  return router;
}
