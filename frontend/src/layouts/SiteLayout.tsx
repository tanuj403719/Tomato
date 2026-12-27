import { Link, Outlet } from "react-router";
import { RunBanner } from "@/features/scenarios/RunBanner";
import { useFocusOnNavigation } from "@/hooks/useFocusOnNavigation";
import { SiteHeader } from "@/layouts/SiteHeader";
import { MAIN_ID } from "@/layouts/SkipLink";

/**
 * Frame of the landing page, the customer, restaurant and rider portals and the 404 page.
 *
 * `<Outlet />` is the place where the router puts the current page. The frame itself stays when
 * the page changes, so it does not flicker.
 */
export function SiteLayout() {
  const mainRef = useFocusOnNavigation();
  return (
    <div className="flex min-h-svh flex-col">
      <SiteHeader />
      <RunBanner />
      <main ref={mainRef} id={MAIN_ID} tabIndex={-1} className="grow">
        <Outlet />
      </main>
      <footer className="border-t">
        <div className="mx-auto flex max-w-page flex-wrap justify-between gap-x-8 gap-y-2 px-gutter py-6 text-sm text-muted-foreground">
          <p>Tomato Live is a hackathon project. No real orders and no real payments.</p>
          <div className="flex flex-wrap gap-x-6 gap-y-2">
            <Link
              to="/#architecture"
              className="underline underline-offset-4 hover:text-foreground"
            >
              How it works
            </Link>
            {/* An ordinary link: this page comes from the backend and is not part of React. */}
            <a
              href="/docs"
              className="underline underline-offset-4 hover:text-foreground"
            >
              API documentation
            </a>
          </div>
        </div>
      </footer>
    </div>
  );
}
