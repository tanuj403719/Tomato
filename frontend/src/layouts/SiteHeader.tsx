import { MenuIcon } from "lucide-react";
import { useState } from "react";
import { Link, NavLink } from "react-router";
import { Logo } from "@/components/common/Logo";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetTrigger } from "@/components/ui/sheet";
import { portals } from "@/config/portals";
import { ApiStatusIndicator } from "@/features/health/ApiStatusIndicator";

/**
 * Header with the four interfaces and the state of the API.
 *
 * Small screens have no room for the links, so they are in a menu there.
 */
export function SiteHeader() {
  // Whether the menu of small screens is open.
  const [isMenuOpen, setIsMenuOpen] = useState(false);

  return (
    <header className="sticky top-0 z-40 border-b bg-card">
      <div className="mx-auto flex h-16 max-w-page items-center gap-8 px-gutter">
        <Link to="/" aria-label="Tomato Live, home page" className="flex rounded-sm">
          <Logo />
        </Link>

        <nav aria-label="Interfaces" className="hidden h-full lg:block">
          <ul className="flex h-full gap-6">
            {portals.map(({ path, shortName }) => (
              <li key={path}>
                {/* NavLink adds aria-current="page" on the current page by itself. */}
                <NavLink
                  to={path}
                  className="flex h-full items-center border-b-3 border-transparent pt-[3px] font-medium text-muted-foreground transition-colors hover:text-foreground aria-[current=page]:border-primary aria-[current=page]:text-foreground"
                >
                  {shortName}
                </NavLink>
              </li>
            ))}
          </ul>
        </nav>

        <ApiStatusIndicator className="ml-auto max-[22rem]:hidden" />

        <Sheet open={isMenuOpen} onOpenChange={setIsMenuOpen}>
          <SheetTrigger asChild>
            <Button
              variant="ghost"
              size="icon"
              aria-label="Open menu"
              className="-mr-2 -ml-6 lg:hidden max-[22rem]:ml-auto"
            >
              <MenuIcon />
            </Button>
          </SheetTrigger>
          <SheetContent title="Interfaces">
            <nav aria-label="Interfaces" className="grow overflow-y-auto p-3">
              <ul className="space-y-1">
                {portals.map(({ path, name, icon: Icon }) => (
                  <li key={path}>
                    <NavLink
                      to={path}
                      onClick={() => setIsMenuOpen(false)}
                      className="flex min-h-12 items-center gap-3 rounded-md px-3 font-medium hover:bg-muted aria-[current=page]:bg-muted aria-[current=page]:shadow-[inset_3px_0_0_var(--primary)]"
                    >
                      <Icon aria-hidden="true" className="size-5" strokeWidth={1.75} />
                      {name}
                    </NavLink>
                  </li>
                ))}
              </ul>
            </nav>
            <ApiStatusIndicator className="border-t px-5 py-4" />
          </SheetContent>
        </Sheet>
      </div>
    </header>
  );
}
