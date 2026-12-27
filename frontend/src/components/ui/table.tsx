import { cn } from "cn";
import type { ComponentProps } from "react";

/*
 * Parts of a table, based on shadcn/ui. A real <table> lets screen readers say the name of the
 * column with every value.
 */

interface TableProps extends ComponentProps<"table"> {
  /** What the table contains. Screen readers say it first. */
  label: string;
}

/**
 * A table that scrolls sideways on small screens, instead of making the whole page wider.
 *
 * The frame can receive the keyboard focus. Without that, nobody could scroll it without a mouse.
 */
export function Table({ label, className, ...props }: TableProps) {
  return (
    <div role="region" aria-label={label} tabIndex={0} className="overflow-x-auto">
      <table
        aria-label={label}
        className={cn("w-full border-collapse text-left text-sm", className)}
        {...props}
      />
    </div>
  );
}

/** Name of a column. */
export function ColumnHeader({ className, ...props }: ComponentProps<"th">) {
  return (
    <th
      scope="col"
      className={cn(
        "border-b px-3 py-2.5 align-bottom font-medium text-muted-foreground first:pl-5 last:pr-5",
        className,
      )}
      {...props}
    />
  );
}

/** Name of a row. It is the cell that says what the others are about. */
export function RowHeader({ className, ...props }: ComponentProps<"th">) {
  return (
    <th
      scope="row"
      className={cn("px-3 py-3 font-medium first:pl-5 last:pr-5", className)}
      {...props}
    />
  );
}

/** One value. */
export function Cell({ className, ...props }: ComponentProps<"td">) {
  return <td className={cn("px-3 py-3 first:pl-5 last:pr-5", className)} {...props} />;
}
