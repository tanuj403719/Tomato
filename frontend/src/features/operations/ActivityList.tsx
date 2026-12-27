import { Link } from "react-router";
import { StatusShape } from "@/components/common/StatusIndicator";
import {
  ACTIVITY_KINDS,
  describeActivity,
  STAGES,
} from "@/features/operations/operationsTexts";
import { operationsOrderPath } from "@/features/operations/sections";
import { useRiderName } from "@/features/operations/useRiderName";
import { formatDateTime, formatTime, shortId } from "@/lib/format";
import type { Activity } from "@/types/operations";

/** One thing that happened: when, where in the system, and what. */
function ActivityItem({
  entry,
  riderName,
  hasOrder,
}: {
  entry: Activity;
  riderName: string;
  hasOrder: boolean;
}) {
  const { tone, label, detail } = describeActivity(entry, riderName);
  return (
    <li className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-0.5 px-5 py-3 text-sm @xl:grid-cols-[5rem_9.5rem_1fr_auto]">
      {entry.occurred_at ? (
        <time
          dateTime={entry.occurred_at}
          title={formatDateTime(entry.occurred_at)}
          className="text-muted-foreground tabular-nums"
        >
          {formatTime(entry.occurred_at)}
        </time>
      ) : (
        // The backend does not know the time either. The place in the list is only an estimate.
        <span className="text-muted-foreground">No time</span>
      )}
      <span className="text-muted-foreground @max-xl:text-right">
        {STAGES[ACTIVITY_KINDS[entry.kind].stage]}
      </span>
      <span className="@max-xl:col-span-2">
        <span className="flex items-start gap-2 font-medium">
          <StatusShape tone={tone} className="mt-[0.3rem]" />
          {label}
        </span>
        {detail && <span className="block pl-5 text-muted-foreground">{detail}</span>}
      </span>
      {hasOrder && (
        <Link
          to={operationsOrderPath(entry.order_id)}
          className="w-fit rounded-sm font-medium underline decoration-border-strong underline-offset-4 hover:decoration-foreground @max-xl:col-span-2 @max-xl:ml-5"
        >
          <span className="sr-only">Order </span>
          {shortId(entry.order_id)}
        </Link>
      )}
    </li>
  );
}

interface ActivityListProps {
  /** Entries as the backend has sorted them, newest first. */
  entries: Activity[];
  /** False on the page of an order, where every entry belongs to the same one. */
  hasOrders?: boolean;
}

/**
 * The timeline: records of the database in the order in which things happened.
 *
 * The page never sorts or adds anything. Two entries can have the same second, and only the
 * backend knows which one came first.
 *
 * Its layout follows the width of the list and not the width of the window (`@container`): beside
 * a scenario, the list has only a narrow column, also on a large screen.
 */
export function ActivityList({ entries, hasOrders = true }: ActivityListProps) {
  const nameOf = useRiderName();
  return (
    <ol aria-label="Activity, newest first" className="@container divide-y">
      {entries.map((entry) => (
        <ActivityItem
          key={entry.id}
          entry={entry}
          riderName={nameOf(entry.rider_id)}
          hasOrder={hasOrders}
        />
      ))}
    </ol>
  );
}
