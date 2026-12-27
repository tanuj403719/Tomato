import { useEffect, useState } from "react";

/**
 * Returns the current time and updates it regularly, for texts such as "5 min ago".
 *
 * @param intervalMs - Pause between two updates.
 */
export function useNow(intervalMs = 15_000): number {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), intervalMs);
    return () => clearInterval(timer);
  }, [intervalMs]);
  return now;
}
