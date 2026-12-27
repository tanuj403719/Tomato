import { cn } from "cn";
import { Cell, ColumnHeader, RowHeader, Table } from "@/components/ui/table";
import type { Percentiles } from "@/features/operations/benchmarks";
import { AXIS_TICKS, toAxisPercent } from "@/features/operations/durationAxis";
import { formatMilliseconds, formatNumber } from "@/lib/format";

/** One line: what was measured, and the results. */
export interface PercentileRow {
  name: string;
  /** Second line in small letters, for example the address of an endpoint. */
  note: string;
  values: Percentiles;
}

/** The three percentiles, from usual to extreme. The colour gets darker with it. */
const SERIES = [
  { key: "p50", color: "bg-chart-1", meaning: "half of them" },
  { key: "p95", color: "bg-chart-2", meaning: "95 of 100" },
  { key: "p99", color: "bg-chart-3", meaning: "99 of 100" },
] as const;

/** Vertical lines behind the markers, at the same places in every row. */
function GridLines() {
  return AXIS_TICKS.map((tick) => (
    <span
      key={tick}
      className="absolute inset-y-0 border-l border-border"
      style={{ left: `${toAxisPercent(tick)}%` }}
    />
  ));
}

/** The three percentiles of one row as markers on a line. The numbers stand beside it. */
function RangePlot({ values }: { values: Percentiles }) {
  const start = toAxisPercent(values.p50);
  return (
    <div aria-hidden="true" className="relative h-full min-h-12">
      <GridLines />
      <span
        className="absolute top-1/2 h-0.5 -translate-y-1/2 bg-border-strong"
        style={{ left: `${start}%`, width: `${toAxisPercent(values.p99) - start}%` }}
      />
      {SERIES.map(({ key, color }) => (
        <span
          key={key}
          title={`${key}: ${formatMilliseconds(values[key])}`}
          className={cn(
            "absolute top-1/2 size-3 -translate-1/2 rounded-full ring-2 ring-card",
            color,
          )}
          style={{ left: `${toAxisPercent(values[key])}%` }}
        />
      ))}
    </div>
  );
}

/** Explains the markers, in words and with an example of each. */
export function PercentileLegend() {
  return (
    <ul className="flex flex-wrap gap-x-6 gap-y-1 text-sm">
      {SERIES.map(({ key, color, meaning }) => (
        <li key={key} className="flex items-center gap-2">
          <span aria-hidden="true" className={cn("size-3 rounded-full", color)} />
          <span>
            <strong className="font-medium">{key}</strong>
            <span className="text-muted-foreground">: {meaning} were this fast</span>
          </span>
        </li>
      ))}
    </ul>
  );
}

/**
 * Durations as numbers and as a picture.
 *
 * An average would hide the slow requests. Percentiles show them: if p95 is 20 ms, then 95 of 100
 * requests took at most 20 ms, and 5 took longer. On small screens, the numbers have to be enough.
 */
export function PercentileTable({
  label,
  rows,
}: {
  label: string;
  rows: PercentileRow[];
}) {
  return (
    <Table label={label} className="h-px">
      <thead>
        <tr>
          <ColumnHeader>What</ColumnHeader>
          <ColumnHeader className="text-right max-sm:hidden">Count</ColumnHeader>
          {SERIES.map(({ key }) => (
            <ColumnHeader key={key} className="text-right last:pr-5">
              {key}
            </ColumnHeader>
          ))}
          <ColumnHeader className="w-2/5 max-lg:hidden">
            <span className="sr-only">Picture of the three values</span>
            <span aria-hidden="true" className="relative block h-5">
              {AXIS_TICKS.map((tick) => (
                <span
                  key={tick}
                  className="absolute -translate-x-1/2 text-xs font-normal"
                  style={{ left: `${toAxisPercent(tick)}%` }}
                >
                  {formatMilliseconds(tick)}
                </span>
              ))}
            </span>
          </ColumnHeader>
        </tr>
      </thead>
      <tbody className="divide-y">
        {rows.map(({ name, note, values }) => (
          <tr key={name}>
            <RowHeader>
              {name}
              <span className="block text-[0.8125rem] font-normal break-words text-muted-foreground">
                {note}
              </span>
            </RowHeader>
            <Cell className="text-right tabular-nums max-sm:hidden">
              {formatNumber(values.count)}
            </Cell>
            {SERIES.map(({ key }) => (
              <Cell key={key} className="text-right whitespace-nowrap tabular-nums">
                {formatMilliseconds(values[key])}
              </Cell>
            ))}
            <Cell className="h-full py-0 max-lg:hidden">
              <RangePlot values={values} />
            </Cell>
          </tr>
        ))}
      </tbody>
    </Table>
  );
}
