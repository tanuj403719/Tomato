import { useActiveDemo } from "@/features/session/DemoSessionContext";
import { useNow } from "@/hooks/useNow";
import { formatDuration } from "@/lib/format";

/** Says how long the demonstration still lasts. */
export function DemoTimeLeft() {
  const { endsAt } = useActiveDemo();
  const now = useNow();
  return <>Demo ends in {formatDuration(endsAt - now)}</>;
}
