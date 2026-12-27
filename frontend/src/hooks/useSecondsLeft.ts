import { serverClock } from "@/api/serverClock";
import { useNow } from "@/hooks/useNow";

/**
 * Counts down to a moment that the backend has written down, for example the end of an offer.
 *
 * It is calculated from that moment every time. Drawing the page again, or leaving and coming back,
 * can therefore never restart the countdown. A wrong clock of this computer does no harm either,
 * because `serverClock` knows the difference.
 *
 * The countdown only shows. Whether it is too late is decided by the backend alone.
 *
 * @param deadline - Time of the server, or null if there is none.
 * @returns Whole seconds, 0 or less when the time is over. Null without a deadline.
 */
export function useSecondsLeft(deadline: string | null): number | null {
  const now = useNow(500);
  if (deadline === null) return null;
  return Math.ceil((Date.parse(deadline) - serverClock.toServerTime(now)) / 1000);
}
