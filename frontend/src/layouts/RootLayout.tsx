import { Outlet, ScrollRestoration } from "react-router";
import { SkipLink } from "@/layouts/SkipLink";

/**
 * Outermost frame of every page. It draws almost nothing itself, but it adds what every website
 * with several pages needs: the skip link and the right scroll position.
 *
 * `ScrollRestoration` starts a new page at the top, returns to the old position after "Back", and
 * jumps to the target of links such as `/#architecture`.
 */
export function RootLayout() {
  return (
    <>
      <SkipLink />
      <Outlet />
      <ScrollRestoration />
    </>
  );
}
