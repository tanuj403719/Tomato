import { ArrowRight } from "lucide-react";
import { Link } from "react-router";
import { Button } from "@/components/ui/button";
import {
  customerPortal,
  operationsPortal,
  restaurantPortal,
  riderPortal,
} from "@/config/portals";
import { operationsPath } from "@/features/operations/sections";
import { useDemoSession } from "@/features/session/DemoSessionContext";
import { DemoTimeLeft } from "@/features/session/DemoTimeLeft";
import { EndDemoButton } from "@/features/session/EndDemoButton";
import { StartDemoButton } from "@/features/session/StartDemoButton";

/** Entrance to the demonstration: the button that starts it, and then the way to the portals. */
export function DemoPanel() {
  const { demo } = useDemoSession();
  switch (demo.status) {
    case "loading":
      // Keeps the place free. There is nothing to read yet.
      return <div aria-hidden="true" className="h-28" />;
    case "disabled":
      return (
        <p className="max-w-xl text-muted-foreground">
          The demo is switched off on this server, so the customer, restaurant and rider
          portals cannot be used at the moment.
        </p>
      );
    case "error":
      return (
        <div className="space-y-3">
          <p className="max-w-xl">The demo cannot start right now. {demo.message}</p>
          <Button variant="outline" onClick={demo.retry}>
            Try again
          </Button>
        </div>
      );
    case "none":
      return (
        <>
          {demo.hasEnded && (
            <p role="status" className="mb-4 font-medium">
              The demo session has ended. You can start a new one.
            </p>
          )}
          <StartDemoButton />
        </>
      );
    case "active":
      return (
        <div className="space-y-4">
          <div className="flex flex-wrap gap-3">
            <Button asChild>
              <Link to={operationsPath("scenarios")}>
                Watch a complete delivery
                <ArrowRight aria-hidden="true" />
              </Link>
            </Button>
            <Button asChild variant="outline">
              <Link to={customerPortal.path}>Open {customerPortal.name}</Link>
            </Button>
            <Button asChild variant="outline">
              <Link to={restaurantPortal.path}>Open {restaurantPortal.name}</Link>
            </Button>
            <Button asChild variant="outline">
              <Link to={riderPortal.path}>Open {riderPortal.name}</Link>
            </Button>
            <Button asChild variant="outline">
              <Link to={operationsPortal.path}>Open {operationsPortal.name}</Link>
            </Button>
          </div>
          <div className="flex flex-wrap items-center gap-3 text-sm text-muted-foreground">
            <span className="tabular-nums">
              <DemoTimeLeft />
            </span>
            <EndDemoButton />
          </div>
        </div>
      );
  }
}
