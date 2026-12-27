import { cn } from "cn";
import type { ComponentProps } from "react";

/**
 * Grey bar in the place of content that is still loading, based on shadcn/ui.
 *
 * It keeps the place free, so the page does not jump later. Screen readers skip it: whoever
 * uses it must also say in words that something is loading.
 */
export function Skeleton({ className, ...props }: ComponentProps<"div">) {
  return (
    <div
      aria-hidden="true"
      className={cn("animate-pulse rounded-sm bg-muted", className)}
      {...props}
    />
  );
}
