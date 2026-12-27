import { cn } from "cn";
import { useSecondsLeft } from "@/hooks/useSecondsLeft";
import { formatCountdown } from "@/lib/format";
import type { Order } from "@/types/api";

/** From here on, the bar is drawn in the colour of a warning. */
const URGENT_SECONDS = 30;

/**
 * The time in which a restaurant can accept a paid order: words, and a bar that gets shorter.
 *
 * Beginning and end both come from the backend. If the time is over here, the backend has either
 * cancelled the order already or will do so within seconds, and it refuses every acceptance.
 *
 * @param label - What the time is for, for example "Accept within".
 */
export function AcceptanceCountdown({
  order: { paid_at, acceptance_deadline },
  label,
}: {
  order: Pick<Order, "paid_at" | "acceptance_deadline">;
  label: string;
}) {
  const secondsLeft = useSecondsLeft(acceptance_deadline);
  if (secondsLeft === null) return null;
  const total =
    paid_at && acceptance_deadline
      ? (Date.parse(acceptance_deadline) - Date.parse(paid_at)) / 1000
      : 0;
  const share = total > 0 ? Math.min(1, Math.max(0, secondsLeft / total)) : 0;
  const isUrgent = secondsLeft <= URGENT_SECONDS;
  return (
    <div className="text-sm">
      {/* No live region: a screen reader would read every second aloud. */}
      <p className="flex items-baseline justify-between gap-3">
        <span>{secondsLeft > 0 ? label : "The time is over"}</span>
        <span
          className={cn("font-medium tabular-nums", isUrgent && "text-status-down")}
          data-testid="acceptance-countdown"
        >
          {secondsLeft > 0 ? formatCountdown(secondsLeft) : "0 s"}
        </span>
      </p>
      <div aria-hidden="true" className="mt-1.5 h-1.5 rounded-full bg-muted">
        <div
          className={cn(
            "h-full rounded-full transition-[width] duration-500 ease-linear motion-reduce:transition-none",
            isUrgent ? "bg-status-down" : "bg-foreground",
          )}
          style={{ width: `${share * 100}%` }}
        />
      </div>
    </div>
  );
}
