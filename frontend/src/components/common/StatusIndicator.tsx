import { cn } from "cn";
import type { ReactNode } from "react";

/**
 * The states that can be shown:
 *
 * - `ok`: works.
 * - `warning`: works partly.
 * - `down`: does not work.
 * - `unknown`: nobody knows, for example because the source cannot be reached.
 * - `loading`: the answer is on its way.
 * - `planned`: has not begun yet.
 */
export type StatusTone = "ok" | "warning" | "down" | "unknown" | "loading" | "planned";

const TONE_COLORS: Record<StatusTone, string> = {
  ok: "text-status-ok",
  warning: "text-status-warning",
  down: "text-status-down",
  unknown: "text-status-unknown",
  loading: "text-status-unknown",
  planned: "text-status-unknown",
};

/**
 * Sign for a state. Each state has its own shape, not only its own colour: about one in twelve
 * men cannot tell red from green.
 *
 * It is hidden from screen readers. Always put the state in words next to it.
 */
export function StatusShape({
  tone,
  className,
}: {
  tone: StatusTone;
  className?: string;
}) {
  return (
    <svg
      viewBox="0 0 12 12"
      aria-hidden="true"
      className={cn(
        "size-3 shrink-0",
        TONE_COLORS[tone],
        tone === "loading" && "animate-pulse",
        className,
      )}
    >
      {tone === "ok" && <circle cx="6" cy="6" r="5" fill="currentColor" />}
      {tone === "warning" && <path d="M6 0.5 11.8 11H0.2Z" fill="currentColor" />}
      {tone === "down" && (
        <path d="M2 2 10 10M10 2 2 10" stroke="currentColor" strokeWidth="3" />
      )}
      {(tone === "unknown" || tone === "loading") && (
        <circle
          cx="6"
          cy="6"
          r="4.25"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.75"
        />
      )}
      {tone === "planned" && (
        <circle
          cx="6"
          cy="6"
          r="4.5"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.5"
          strokeDasharray="2.6 2.1"
        />
      )}
    </svg>
  );
}

interface StatusIndicatorProps {
  tone: StatusTone;
  /** The state in words, for example "Down". */
  children: ReactNode;
  className?: string;
}

/** A state as a shape and a word. */
export function StatusIndicator({ tone, children, className }: StatusIndicatorProps) {
  return (
    <span className={cn("inline-flex items-center gap-2 text-sm font-medium", className)}>
      <StatusShape tone={tone} />
      <span>{children}</span>
    </span>
  );
}
