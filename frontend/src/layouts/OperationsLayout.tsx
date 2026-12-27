import { ArrowLeft, LayoutDashboard, MenuIcon } from "lucide-react";
import { useState } from "react";
import { Link, NavLink, Outlet } from "react-router";
import { Logo } from "@/components/common/Logo";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetTrigger } from "@/components/ui/sheet";
import { ApiStatusIndicator } from "@/features/health/ApiStatusIndicator";
import { operationsPath, operationsSectionList } from "@/features/operations/sections";
import { RunBanner } from "@/features/scenarios/RunBanner";
import { useFocusOnNavigation } from "@/hooks/useFocusOnNavigation";
import { MAIN_ID } from "@/layouts/SkipLink";

/** Look of a link in the sidebar. The red bar marks the current page. */
const LINK_CLASSES =
  "flex min-h-11 items-center gap-3 rounded-md px-3 text-muted-foreground -outline-offset-2 transition-colors hover:bg-muted hover:text-foreground aria-[current=page]:bg-muted aria-[current=page]:font-medium aria-[current=page]:text-foreground aria-[current=page]:shadow-[inset_3px_0_0_var(--primary)]";

interface OperationsNavProps {
  /** Called after a click on a link. The menu of small screens uses it to close itself. */
  onNavigate?: () => void;
}

/** Links of the control center and the state of the API. Used by the sidebar and the menu. */
function OperationsNav({ onNavigate }: OperationsNavProps) {
  return (
    <>
      <nav aria-label="Control center" className="grow overflow-y-auto p-3">
        <ul className="space-y-0.5">
          <li>
            {/* "end" means: only the exact address counts, not everything that starts with it. */}
            <NavLink
              to={operationsPath()}
              end
              onClick={onNavigate}
              className={LINK_CLASSES}
            >
              <LayoutDashboard aria-hidden="true" className="size-5" strokeWidth={1.75} />
              Overview
            </NavLink>
          </li>
          {operationsSectionList.map(({ slug, icon: Icon, title }) => (
            <li key={slug}>
              <NavLink
                to={`${operationsPath()}/${slug}`}
                onClick={onNavigate}
                className={LINK_CLASSES}
              >
                <Icon aria-hidden="true" className="size-5" strokeWidth={1.75} />
                {title}
              </NavLink>
            </li>
          ))}
        </ul>
      </nav>
      <div className="space-y-1 border-t p-3">
        <Link to="/" onClick={onNavigate} className={LINK_CLASSES}>
          <ArrowLeft aria-hidden="true" className="size-5" strokeWidth={1.75} />
          All interfaces
        </Link>
        <ApiStatusIndicator className="px-3 py-2" />
      </div>
    </>
  );
}

/**
 * Frame of the control center: a fixed sidebar on large screens, a top bar with a menu on small
 * ones. The content uses the whole width, because maps and tables need it.
 */
export function OperationsLayout() {
  const mainRef = useFocusOnNavigation();
  // Whether the menu of small screens is open.
  const [isMenuOpen, setIsMenuOpen] = useState(false);

  return (
    <div className="lg:grid lg:min-h-svh lg:grid-cols-[17rem_minmax(0,1fr)]">
      <aside
        aria-label="Sidebar"
        className="surface-dark sticky top-0 hidden h-svh flex-col lg:flex"
      >
        <div className="flex h-16 shrink-0 items-center border-b px-6">
          <Link to="/" aria-label="Tomato Live, home page" className="flex rounded-sm">
            <Logo />
          </Link>
        </div>
        <OperationsNav />
      </aside>

      <header className="surface-dark sticky top-0 z-40 flex h-16 items-center px-gutter lg:hidden">
        <Link to="/" aria-label="Tomato Live, home page" className="flex rounded-sm">
          <Logo />
        </Link>
        <ApiStatusIndicator className="ml-auto max-[22rem]:hidden" />
        <Sheet open={isMenuOpen} onOpenChange={setIsMenuOpen}>
          <SheetTrigger asChild>
            <Button
              variant="ghost"
              size="icon"
              aria-label="Open menu"
              className="-mr-2 ml-2 max-[22rem]:ml-auto"
            >
              <MenuIcon />
            </Button>
          </SheetTrigger>
          <SheetContent title="Control center" className="surface-dark">
            <OperationsNav onNavigate={() => setIsMenuOpen(false)} />
          </SheetContent>
        </Sheet>
      </header>

      <div className="min-w-0">
        <RunBanner />
        <main ref={mainRef} id={MAIN_ID} tabIndex={-1} className="px-gutter py-8">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
