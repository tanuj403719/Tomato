import { cn } from "cn";
import type { ReactNode } from "react";

interface ActorOptionProps {
  name: string;
  /** A short remark beside the name. */
  note?: string;
  isSelected: boolean;
  onSelect: () => void;
  /** The most important facts, so the visitor sees where something is to be done. */
  children: ReactNode;
}

/** One customer, restaurant or rider with the most important facts, as a button. */
export function ActorOption({
  name,
  note,
  isSelected,
  onSelect,
  children,
}: ActorOptionProps) {
  return (
    <button
      type="button"
      aria-pressed={isSelected}
      onClick={onSelect}
      className={cn(
        "rounded-lg border-2 bg-card px-4 py-3 text-left transition-colors hover:bg-muted",
        isSelected ? "border-foreground" : "border-border",
      )}
    >
      <span className="flex items-baseline justify-between gap-2">
        <span className="font-display text-lg font-semibold">{name}</span>
        {note && <span className="text-sm text-muted-foreground">{note}</span>}
      </span>
      {children}
    </button>
  );
}

/**
 * Three actors of one kind side by side. The visitor chooses in whose name the page works.
 *
 * Every actor has a token of their own, and the backend checks it with every request. So choosing
 * is not a trick of the page: the page of one customer could not read the orders of another one.
 *
 * @param label - What is chosen, for screen readers.
 */
export function ActorSelector({
  label,
  children,
}: {
  label: string;
  children: ReactNode;
}) {
  return (
    <div role="group" aria-label={label} className="grid gap-3 sm:grid-cols-3">
      {children}
    </div>
  );
}
