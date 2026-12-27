import { Info } from "lucide-react";
import { Link } from "react-router";
import { SystemStatusPanel } from "@/features/health/SystemStatusPanel";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { ArchitectureOverview } from "@/pages/landing/ArchitectureOverview";
import { DemoPanel } from "@/pages/landing/DemoPanel";
import { OrderRoute } from "@/pages/landing/OrderRoute";
import { PortalBoard } from "@/pages/landing/PortalBoard";

/**
 * First page: what Tomato Live is, the start of the demonstration, whether the backend is running,
 * and the way to the four interfaces.
 */
export function LandingPage() {
  useDocumentTitle();
  return (
    <>
      <section className="mx-auto grid max-w-page items-center gap-x-16 gap-y-10 px-gutter py-12 lg:grid-cols-[minmax(0,1fr)_25rem] lg:py-20">
        <div>
          <h1 className="text-5xl leading-[1.02] font-bold sm:text-6xl">
            Every ready order finds its rider
          </h1>
          <p className="mt-5 max-w-xl text-lg text-muted-foreground">
            Tomato Live dispatches orders to nearby riders and shows customers each
            delivery in real time. Look at it from four sides: customer, restaurant, rider
            and dispatcher.
          </p>
          <p
            role="note"
            className="mt-6 flex max-w-xl items-start gap-3 rounded-md border bg-card px-4 py-3 text-sm"
          >
            <Info aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
            <span>
              Tomato Live currently uses simulated customer, restaurant and rider data.
              All requests, dispatch decisions and live tracking updates are processed by
              the actual backend. Follow the instructions provided on each page to explore
              the system.
            </span>
          </p>
          <div className="mt-6">
            <DemoPanel />
          </div>
          <Link
            to="#architecture"
            className="mt-6 inline-block rounded-sm py-2 font-medium underline decoration-border-strong underline-offset-4 hover:decoration-foreground"
          >
            See how it works
          </Link>
        </div>
        <SystemStatusPanel />
      </section>
      <PortalBoard />
      <OrderRoute />
      <ArchitectureOverview />
    </>
  );
}
