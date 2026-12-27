/** Ends of the axis in milliseconds. They never change, so tests can be compared by eye. */
const AXIS_START = 0.5;
const AXIS_END = 60_000;

/** Lines on the axis, in milliseconds. */
export const AXIS_TICKS = [1, 10, 100, 1_000, 10_000];

/**
 * Finds the place of a duration on the axis, in percent.
 *
 * The axis is logarithmic: every line stands for ten times as much as the one before it. On an
 * ordinary axis, 3 ms and 30 ms would be at the same place as soon as something takes 3 seconds.
 */
export function toAxisPercent(milliseconds: number): number {
  const position = Math.log(milliseconds / AXIS_START) / Math.log(AXIS_END / AXIS_START);
  return Math.min(1, Math.max(0, position)) * 100;
}
