import { cn } from "cn";

/**
 * Sign and name of the product. The sign is a place on a map with the leaves of a tomato.
 *
 * The drawing is hidden from screen readers, because the name stands next to it.
 */
export function Logo({ className }: { className?: string }) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-2 font-display text-2xl leading-none font-bold",
        className,
      )}
    >
      <svg viewBox="0 0 28 32" aria-hidden="true" className="h-8 w-7 shrink-0">
        <path d="M14 31 7.8 24.6A12.5 11.5 0 1 1 20.2 24.6Z" className="fill-primary" />
        <path
          d="M14 7.2 7.4 6.4l2.8 3-2.6 4.4L14 11.2l6.4 2.6-2.6-4.4 2.8-3Z"
          className="fill-primary-foreground stroke-primary-foreground"
          strokeWidth="1.2"
          strokeLinejoin="round"
          strokeLinecap="round"
        />
      </svg>
      Tomato Live
    </span>
  );
}
