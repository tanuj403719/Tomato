import { serverClock } from "@/api/serverClock";
import { useNow } from "@/hooks/useNow";
import { formatDateTime, formatDuration } from "@/lib/format";

/**
 * Says how long ago something happened, and counts on by itself.
 *
 * It compares with the time of the server. If the clock of this computer is wrong, a position from
 * just now would otherwise look two minutes old.
 */
export function TimeAgo({ at }: { at: string }) {
  const now = useNow(1000);
  const age = serverClock.toServerTime(now) - Date.parse(at);
  return (
    <time dateTime={at} title={formatDateTime(at)} className="tabular-nums">
      {age < 1000 ? "just now" : `${formatDuration(age)} ago`}
    </time>
  );
}
