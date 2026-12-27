import { cn } from "cn";
import type { ComponentProps } from "react";

/** Small label, based on shadcn/ui. It informs and cannot be clicked. */
export function Badge({ className, ...props }: ComponentProps<"span">) {
  return (
    <span
      className={cn(
        "inline-flex w-fit shrink-0 items-center gap-1.5 rounded-sm border bg-muted px-2 py-0.5 text-sm font-medium whitespace-nowrap text-foreground",
        className,
      )}
      {...props}
    />
  );
}
