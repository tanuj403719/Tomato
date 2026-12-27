import { useState } from "react";
import { createBrowserRouter } from "react-router";
import { RouterProvider } from "react-router/dom";
import { AppProviders } from "@/features/AppProviders";
import { createQueryClient } from "@/lib/queryClient";
import { routes } from "@/routes/routes";

/**
 * Root of the website: what all pages share (see `AppProviders`), and the router.
 */
export function App() {
  // useState with a function creates each object once and keeps it. A plain variable would be
  // created again whenever React draws this component, and the store would lose its content.
  const [queryClient] = useState(createQueryClient);
  const [router] = useState(() => createBrowserRouter(routes));
  return (
    <AppProviders queryClient={queryClient}>
      <RouterProvider router={router} />
    </AppProviders>
  );
}
