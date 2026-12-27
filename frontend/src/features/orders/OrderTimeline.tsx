import { cn } from "cn";
import { CheckIcon } from "lucide-react";
import { LIFECYCLE } from "@/features/orders/orderStatus";
import { formatDateTime } from "@/lib/format";
import type { OrderStatus } from "@/types/api";

/** What each stop means, and who makes it happen. */
const STOPS: Record<(typeof LIFECYCLE)[number], { title: string; text: string }> = {
  PLACED: { title: "Placed", text: "The order was sent to the restaurant." },
  ACCEPTED: { title: "Accepted", text: "The restaurant prepares the food." },
  READY: { title: "Ready", text: "The food waits for its rider." },
  PICKED_UP: { title: "Picked up", text: "The rider is on the way." },
  DELIVERED: { title: "Delivered", text: "The food has arrived." },
};

interface OrderTimelineProps {
  status: OrderStatus;
  /** When each stop was reached, if that is known. */
  times?: Partial<Record<OrderStatus, string>>;
}

/**
 * The way of an order, drawn like the line on the landing page.
 *
 * It knows only the status of the food. Payment and the search for a rider are deliberately not
 * stops here: a paid order is not accepted yet, and an assigned rider has not collected anything.
 * They are shown separately.
 */
export function OrderTimeline({ status, times = {} }: OrderTimelineProps) {
  if (status === "CANCELLED") {
    return (
      <p className="font-medium">
        This order was cancelled
        {times.CANCELLED && ` at ${formatDateTime(times.CANCELLED)}`}.
      </p>
    );
  }
  const current = LIFECYCLE.indexOf(status);
  return (
    <ol aria-label="Progress of the order">
      {LIFECYCLE.map((stop, index) => {
        const isDone = index <= current;
        const time = times[stop];
        return (
          <li
            key={stop}
            aria-current={index === current ? "step" : undefined}
            className="relative pb-6 pl-11 last:pb-0"
          >
            {index < LIFECYCLE.length - 1 && (
              <span
                aria-hidden="true"
                className={cn(
                  "absolute top-3 bottom-[-0.75rem] left-[0.6875rem] border-l-6",
                  index < current ? "border-primary" : "border-border",
                )}
              />
            )}
            <span
              aria-hidden="true"
              className={cn(
                "absolute top-0 left-0 flex size-7 items-center justify-center rounded-full border-4 bg-card",
                isDone ? "border-foreground" : "border-border",
              )}
            >
              {isDone && <CheckIcon className="size-3.5" strokeWidth={3.5} />}
            </span>
            <p
              className={cn(
                "font-display text-xl leading-7 font-semibold",
                !isDone && "text-muted-foreground",
              )}
            >
              {STOPS[stop].title}
              <span className="sr-only">
                {index === current ? " (current)" : isDone ? " (done)" : " (not yet)"}
              </span>
            </p>
            {isDone && time && (
              <p className="text-sm tabular-nums">
                <time dateTime={time}>{formatDateTime(time)}</time>
              </p>
            )}
            {index === current && (
              <p className="text-sm text-muted-foreground">{STOPS[stop].text}</p>
            )}
          </li>
        );
      })}
    </ol>
  );
}
