import { cn } from "cn";
import type { ReactNode } from "react";

/** A list of facts: name on the left, value on the right. */
export function FactList({
  children,
  className,
}: {
  children: ReactNode;
  className?: string;
}) {
  return <dl className={cn("divide-y text-sm", className)}>{children}</dl>;
}

/** One line of a `FactList`. */
export function Fact({ name, children }: { name: string; children: ReactNode }) {
  return (
    <div className="flex flex-wrap justify-between gap-x-6 gap-y-0.5 py-2.5">
      <dt className="text-muted-foreground">{name}</dt>
      <dd className="min-w-0 font-medium break-words">{children}</dd>
    </div>
  );
}

/** A full ID. It can be selected with one click, and breaks on small screens. */
export function FullId({ children }: { children: string }) {
  return (
    <span className="font-mono text-[0.8125rem] font-normal break-all select-all">
      {children}
    </span>
  );
}
