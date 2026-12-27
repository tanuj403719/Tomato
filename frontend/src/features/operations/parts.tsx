import { cn } from "cn";
import { RefreshCw } from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router";
import type { ApiError } from "@/api/errors";
import { ErrorState } from "@/components/common/ErrorState";
import { LoadingState } from "@/components/common/LoadingState";
import { Notice } from "@/components/common/Notice";
import { PageHeader } from "@/components/common/PageHeader";
import { StatusShape } from "@/components/common/StatusIndicator";
import { Button } from "@/components/ui/button";
import { countOf } from "@/features/operations/operationsTexts";
import {
  POLL_MS,
  type CursorPages,
  type Freshness,
} from "@/features/operations/useOperations";
import type { GuideName } from "@/features/guide/guides";
import { HowToTest } from "@/features/guide/HowToTest";
import { DemoControls } from "@/features/session/DemoControls";
import { RequireDemo } from "@/features/session/RequireDemo";
import { formatNumber, formatTime } from "@/lib/format";

/* Building blocks that several pages of the control center use. */

interface OperationsPageProps {
  title: string;
  description: string;
  /** Which instructions belong to the page. */
  guide: GuideName;
  /** False for pages that have something to show without a demonstration. */
  needsDemo?: boolean;
  children: ReactNode;
}

/** Common frame of the pages: heading, whose data is shown, and the question for a demo. */
export function OperationsPage({
  title,
  description,
  guide,
  needsDemo = true,
  children,
}: OperationsPageProps) {
  return (
    <>
      <PageHeader
        title={title}
        description={description}
        aside={<DemoControls showsScope />}
      />
      <div className="mt-6">
        <HowToTest page={guide} />
        {needsDemo ? <RequireDemo>{children}</RequireDemo> : children}
      </div>
    </>
  );
}

/**
 * Says how old the numbers on a page are, and warns when they should not be trusted.
 *
 * The time is the one of the last answer that really arrived. It does not move when a question
 * fails.
 */
export function FreshnessBar({
  freshness: { updatedAt, error, isStale, isFetching, refresh },
  pollMs = POLL_MS.live,
}: {
  freshness: Freshness;
  pollMs?: number;
}) {
  return (
    <div className="mb-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-2 text-sm text-muted-foreground">
        <p>
          {updatedAt ? (
            <>
              Last update at{" "}
              <time
                dateTime={new Date(updatedAt).toISOString()}
                className="font-medium text-foreground tabular-nums"
              >
                {formatTime(updatedAt)}
              </time>
              . Asks again every {pollMs / 1000} seconds.
            </>
          ) : (
            "No answer yet."
          )}
        </p>
        {/* Not disabled while it works: a disabled button would lose the keyboard focus. */}
        <Button variant="outline" size="sm" onClick={refresh}>
          <RefreshCw aria-hidden="true" className={cn(isFetching && "animate-spin")} />
          Refresh
        </Button>
      </div>
      {isStale && (
        <Notice tone="warning">
          <p className="font-medium">This is out of date.</p>
          <p>You see the last known state.</p>
          <p>{error ? error.message : "The server has not answered for a while."}</p>
        </Notice>
      )}
    </div>
  );
}

interface AnswerProps<T> {
  /** Result of a hook. */
  query: { data: T | undefined; error: ApiError | null; refetch: () => unknown };
  /** What is asked for, for example "the orders". */
  what: string;
  /** Number of grey lines while it is loading. */
  lines?: number;
  /** Draws the answer. */
  children: (data: T) => ReactNode;
}

/**
 * Shows an answer of the backend, or why there is none yet.
 *
 * Without an answer, there is an explanation and never a zero. If a later question fails, the last
 * answer stays, and `FreshnessBar` says that it is old.
 */
export function Answer<T>({ query, what, lines, children }: AnswerProps<T>) {
  if (query.data !== undefined) return children(query.data);
  if (query.error) {
    return (
      <ErrorState
        title={`${what.charAt(0).toUpperCase()}${what.slice(1)} could not be loaded`}
        message={query.error.message}
        onRetry={() => void query.refetch()}
      />
    );
  }
  return <LoadingState label={`Loading ${what}`} lines={lines} />;
}

interface StatTileProps {
  label: string;
  /** Null means that nobody knows. A text is shown as it is. */
  value: number | string | null;
  /** Follows the value in a smaller size, for example "of 3". */
  unit?: string;
  /** What exactly is counted. Without it, a number means something else to everybody. */
  children: ReactNode;
  /** Page with the details. The whole tile then is a link. */
  to?: string;
}

/** One important number with its definition. Belongs into a `StatGrid`. */
export function StatTile({ label, value, unit, children, to }: StatTileProps) {
  return (
    <div
      className={cn(
        "relative flex flex-col rounded-lg border bg-card px-5 py-4",
        to && "transition-colors hover:border-border-strong",
      )}
    >
      <dt className="text-sm font-medium">
        {to ? (
          // The invisible ::after covers the whole tile, so it is easy to hit. The name of the
          // link is still only the label.
          <Link
            to={to}
            className="underline decoration-border-strong underline-offset-4 after:absolute after:inset-0"
          >
            {label}
          </Link>
        ) : (
          label
        )}
      </dt>
      <dd className="mt-1.5">
        {value === null ? (
          <span className="flex items-center gap-2 py-1.5 text-lg font-medium">
            <StatusShape tone="unknown" />
            Unavailable
          </span>
        ) : (
          <>
            <span className="font-display text-4xl leading-tight font-semibold">
              {typeof value === "number" ? formatNumber(value) : value}
            </span>
            {unit && <span className="ml-2 text-muted-foreground">{unit}</span>}
          </>
        )}
      </dd>
      <dd className="mt-1 text-sm text-muted-foreground">{children}</dd>
    </div>
  );
}

/** Tiles side by side: two on a phone, three on a desktop, six on a very wide screen. */
export function StatGrid({
  children,
  className,
}: {
  children: ReactNode;
  className?: string;
}) {
  return (
    <dl
      className={cn(
        // Very narrow phones get one column, because the texts would not fit into two.
        "grid grid-cols-[repeat(auto-fit,minmax(9.5rem,1fr))] gap-3 md:grid-cols-3 2xl:grid-cols-6",
        className,
      )}
    >
      {children}
    </dl>
  );
}

/** Up to this capacity, every place gets a block of its own. */
const MOST_BLOCKS = 12;

/**
 * How many of a rider's places are taken. One block is one place, so nobody has to estimate a
 * length. It says nothing about whether the rider is online.
 */
export function CapacityMeter({ used, capacity }: { used: number; capacity: number }) {
  const free = Math.max(0, capacity - used);
  return (
    <div>
      <div aria-hidden="true" className="flex h-3 gap-0.5">
        {capacity <= MOST_BLOCKS ? (
          Array.from({ length: capacity }, (_, index) => (
            <span
              key={index}
              className={cn(
                "grow rounded-sm",
                index < used ? "bg-chart-2" : "bg-muted inset-ring inset-ring-border",
              )}
            />
          ))
        ) : (
          <span className="grow overflow-hidden rounded-sm bg-muted">
            <span
              className="block h-full bg-chart-2"
              style={{ width: `${Math.min(100, (used / capacity) * 100)}%` }}
            />
          </span>
        )}
      </div>
      <p className="mt-1.5 text-sm">
        <span className="font-medium">
          {used} of {countOf(capacity, "place")} taken
        </span>
        <span className="text-muted-foreground">
          , {free === 0 ? "full" : `${free} free`}
        </span>
      </p>
    </div>
  );
}

interface PagerProps {
  pages: CursorPages;
  /** Bookmark of the next page from the last answer, or null on the last page. */
  nextCursor: string | null;
  /** True while another page is on its way. */
  isLoading: boolean;
}

/** Buttons to leaf through a list. Without a second page, there is nothing to press. */
export function Pager({ pages, nextCursor, isLoading }: PagerProps) {
  if (pages.pageNumber === 1 && !nextCursor) return null;
  return (
    <nav
      aria-label="Pages"
      className="flex flex-wrap items-center gap-3 border-t px-5 py-3 text-sm"
    >
      <Button
        variant="outline"
        size="sm"
        disabled={pages.pageNumber === 1 || isLoading}
        onClick={pages.goNewer}
      >
        Newer
      </Button>
      <span className="tabular-nums" role="status">
        Page {pages.pageNumber}
      </span>
      <Button
        variant="outline"
        size="sm"
        disabled={!nextCursor || isLoading}
        onClick={() => nextCursor && pages.goOlder(nextCursor)}
      >
        Older
      </Button>
    </nav>
  );
}
