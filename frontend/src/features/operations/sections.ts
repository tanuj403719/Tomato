import {
  Activity,
  Bike,
  ClipboardList,
  FlaskConical,
  Gauge,
  Map,
  type LucideIcon,
} from "lucide-react";

/** A page of the control center below the overview. */
export interface OperationsSection {
  /** Last part of the address: "map" belongs to /operations/map. */
  slug: string;
  icon: LucideIcon;
  title: string;
  /** What can be seen there. */
  description: string;
}

/** The pages of the control center, in the order of the sidebar. */
export const operationsSections = {
  map: {
    slug: "map",
    icon: Map,
    title: "Fleet map",
    description: "Where the riders, the restaurant and the open deliveries are.",
  },
  orders: {
    slug: "orders",
    icon: ClipboardList,
    title: "Orders",
    description: "Every order with its food status, payment and search for a rider.",
  },
  riders: {
    slug: "riders",
    icon: Bike,
    title: "Riders",
    description: "Who is online, and how many orders each rider carries.",
  },
  activity: {
    slug: "activity",
    icon: Activity,
    title: "Dispatch activity",
    description:
      "Every payment, event, offer and assignment, from the records in the database.",
  },
  performance: {
    slug: "performance",
    icon: Gauge,
    title: "Performance",
    description:
      "How fast your orders found a rider, and what earlier load tests have measured.",
  },
  scenarios: {
    slug: "scenarios",
    icon: FlaskConical,
    title: "Demo scenarios",
    description:
      "Real situations at the push of a button. Every result is checked with answers of the backend.",
  },
} as const satisfies Record<string, OperationsSection>;

/** The same pages as a list. */
export const operationsSectionList: OperationsSection[] =
  Object.values(operationsSections);

/** Address of a page of the control center, or of the overview. */
export function operationsPath(section?: keyof typeof operationsSections): string {
  return section ? `/operations/${operationsSections[section].slug}` : "/operations";
}

/** Address of the page of one order. */
export function operationsOrderPath(orderId: string): string {
  return `${operationsPath("orders")}/${orderId}`;
}
