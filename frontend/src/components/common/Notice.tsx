import { cn } from "cn";
import type { ReactNode } from "react";
import { StatusShape, type StatusTone } from "@/components/common/StatusIndicator";

interface NoticeProps {
  tone: StatusTone;
  children: ReactNode;
  className?: string;
}

/**
 * A short message inside a page, for example the result of an action.
 *
 * Problems interrupt a screen reader (`alert`), good news waits its turn (`status`).
 */
export function Notice({ tone, children, className }: NoticeProps) {
  return (
    <div
      role={tone === "down" ? "alert" : "status"}
      className={cn(
        "flex items-start gap-2.5 rounded-md border bg-card px-4 py-3 text-sm",
        tone === "down" && "border-status-down",
        className,
      )}
    >
      <StatusShape tone={tone} className="mt-1" />
      <div className="min-w-0 space-y-1">{children}</div>
    </div>
  );
}
