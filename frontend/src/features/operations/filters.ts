import {
  ACTIVE_STATUSES,
  DISPATCH_STATUS,
  ORDER_STATUS,
} from "@/features/orders/orderStatus";
import { ACTIVITY_KINDS } from "@/features/operations/operationsTexts";
import type { DispatchStatus, OrderStatus } from "@/types/api";
import type { ActivityKind } from "@/types/operations";

/** One choice in a filter. */
export interface FilterOption<T extends string> {
  /** Name in the address, for example "active". */
  id: string;
  label: string;
  /** What the backend is asked for. Empty means everything. */
  values: readonly T[];
}

/** Turns a table of names into one choice for each value. */
function toOptions<T extends string>(names: Record<T, string>): FilterOption<T>[] {
  return (Object.entries(names) as [T, string][]).map(([value, label]) => ({
    id: value.toLowerCase().replaceAll("_", "-"),
    label,
    values: [value],
  }));
}

/** Takes only the words out of a table of states. */
function labelsOf<T extends string>(
  texts: Record<T, { label: string }>,
): Record<T, string> {
  return Object.fromEntries(
    Object.entries<{ label: string }>(texts).map(([value, { label }]) => [value, label]),
  ) as Record<T, string>;
}

/** Choices for the stage of the food. */
export const STATUS_FILTERS: FilterOption<OrderStatus>[] = [
  { id: "all", label: "All", values: [] },
  { id: "active", label: "Active (not finished)", values: ACTIVE_STATUSES },
  ...toOptions(labelsOf(ORDER_STATUS)),
];

/**
 * Choices for the search for a rider. "Without a rider" has the same meaning as "Awaiting a rider"
 * on the overview, if it is combined with the food status "Ready for pickup".
 */
export const DISPATCH_FILTERS: FilterOption<DispatchStatus>[] = [
  { id: "all", label: "All", values: [] },
  {
    id: "without-rider",
    label: "Without a rider yet",
    values: ["NOT_STARTED", "SEARCHING", "OFFER_PENDING"],
  },
  ...toOptions(labelsOf(DISPATCH_STATUS)),
];

/** Choices for the timeline that contain several kinds of entries. */
export const ACTIVITY_GROUPS: FilterOption<ActivityKind>[] = [
  { id: "all", label: "Everything", values: [] },
  {
    id: "orders",
    label: "Orders and payments",
    values: ["STATUS_CHANGED", "PAYMENT_RECEIVED"],
  },
  {
    id: "events",
    label: "Way of the events",
    values: ["EVENT_CREATED", "EVENT_PUBLISHED", "EVENT_REJECTED", "JOB_CREATED"],
  },
  {
    id: "offers",
    label: "Offers and answers",
    values: ["OFFER_CREATED", "OFFER_EXPIRED", "OFFER_ACCEPTED", "OFFER_CANCELLED"],
  },
  {
    id: "refunds",
    label: "Refunds",
    values: [
      "REFUND_REQUESTED",
      "REFUND_ATTEMPT_FAILED",
      "REFUND_SUCCEEDED",
      "REFUND_GAVE_UP",
      "REFUND_RETRY_REQUESTED",
    ],
  },
  {
    id: "problems",
    label: "Expired offers, rejected events, failed refunds",
    values: [
      "OFFER_EXPIRED",
      "EVENT_REJECTED",
      "REFUND_ATTEMPT_FAILED",
      "REFUND_GAVE_UP",
    ],
  },
];

/** Choices for the timeline with exactly one kind of entry. */
export const ACTIVITY_SINGLES: FilterOption<ActivityKind>[] = toOptions(
  Object.fromEntries(
    Object.entries(ACTIVITY_KINDS).map(([kind, { name }]) => [kind, name]),
  ) as Record<ActivityKind, string>,
);

/**
 * Finds the choice that is named in the address.
 *
 * Everybody can write anything into an address. An unknown name simply means "all".
 */
export function findOption<T extends string>(
  options: FilterOption<T>[],
  id: string | null,
): FilterOption<T> {
  return options.find((option) => option.id === id) ?? options[0]!;
}
