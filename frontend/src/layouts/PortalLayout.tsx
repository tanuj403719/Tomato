import type { ReactNode } from "react";
import { PageHeader } from "@/components/common/PageHeader";
import type { Portal } from "@/config/portals";
import type { GuideName } from "@/features/guide/guides";
import { HowToTest } from "@/features/guide/HowToTest";
import { DemoControls } from "@/features/session/DemoControls";
import { RequireDemo } from "@/features/session/RequireDemo";
import { cn } from "cn";

interface PortalLayoutProps {
  portal: Portal;
  /** Which instructions belong to the page. */
  guide: GuideName;
  /**
   * `narrow` for customers and riders, who hold a phone in one hand: one column that is easy to
   * read. `wide` for restaurants, which have a screen on the counter.
   */
  width: "narrow" | "wide";
  children: ReactNode;
}

/**
 * Common frame of the customer, restaurant and rider portals: heading and width.
 *
 * All of them need a demo session. Without one, `RequireDemo` asks for it instead of showing the
 * content.
 */
export function PortalLayout({ portal, guide, width, children }: PortalLayoutProps) {
  return (
    <div
      className={cn(
        "mx-auto px-gutter py-8 md:py-12",
        width === "narrow" ? "max-w-3xl" : "max-w-page",
      )}
    >
      <PageHeader
        title={portal.name}
        description={portal.summary}
        aside={<DemoControls />}
      />
      <div className="mt-8">
        <HowToTest page={guide} />
        <RequireDemo>{children}</RequireDemo>
      </div>
    </div>
  );
}
