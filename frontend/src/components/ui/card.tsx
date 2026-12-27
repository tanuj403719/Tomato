import { cn } from "cn";
import type { ComponentProps } from "react";

/** Framed area for content that belongs together, based on shadcn/ui. */
export function Card({ className, ...props }: ComponentProps<"section">) {
  return (
    <section
      className={cn("rounded-lg border bg-card text-foreground", className)}
      {...props}
    />
  );
}

/** Top row of a card: the title on the left, a badge or button on the right. */
export function CardHeader({ className, ...props }: ComponentProps<"div">) {
  return (
    <div
      className={cn(
        "flex min-h-14 flex-wrap items-center justify-between gap-x-4 gap-y-2 border-b px-5 py-2.5",
        className,
      )}
      {...props}
    />
  );
}

/** Title of a card. */
export function CardTitle({ className, children, ...props }: ComponentProps<"h2">) {
  return (
    <h2 className={cn("text-xl font-semibold", className)} {...props}>
      {children}
    </h2>
  );
}

/** Content of a card. */
export function CardContent({ className, ...props }: ComponentProps<"div">) {
  return <div className={cn("p-5", className)} {...props} />;
}
