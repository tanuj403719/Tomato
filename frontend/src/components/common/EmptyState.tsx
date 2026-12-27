import type { LucideIcon } from "lucide-react";
import { cn } from "cn";
import type { ReactNode } from "react";

interface EmptyStateProps {
  icon: LucideIcon;
  /** What is missing, for example "No orders yet". */
  title: string;
  /** Why it is empty, or what to do now. */
  children: ReactNode;
  className?: string;
}

/** Placeholder for an area without content. A blank area would look like a mistake. */
export function EmptyState({ icon: Icon, title, children, className }: EmptyStateProps) {
  return (
    <div className={cn("flex flex-col items-start gap-1 px-5 py-8", className)}>
      <Icon
        aria-hidden="true"
        className="mb-2 size-6 text-muted-foreground"
        strokeWidth={1.75}
      />
      <p className="font-medium">{title}</p>
      <div className="max-w-prose text-sm text-muted-foreground">{children}</div>
    </div>
  );
}
