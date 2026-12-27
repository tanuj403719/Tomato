import { Bike, RadioTower, ShoppingBag, Store, type LucideIcon } from "lucide-react";
import type { ActorRole } from "@/types/actor";

/** One of the four interfaces. */
export interface Portal {
  /** Address inside the website. */
  path: string;
  /** Full name, used in headings. */
  name: string;
  /** Short name for the navigation. */
  shortName: string;
  /** What a person does there. */
  summary: string;
  icon: LucideIcon;
  /**
   * Role whose token the interface needs. Null for the control center: it acts for nobody and only
   * looks at the visitor's own demonstration, which the backend finds through the cookie.
   */
  actorRole: ActorRole | null;
}

/** Interface for dispatchers, who watch everything and change nothing. */
export const operationsPortal: Portal = {
  path: "/operations",
  name: "Dispatch Control Center",
  shortName: "Dispatch Control",
  summary: "Watch the fleet, the orders and every dispatch decision in one place.",
  icon: RadioTower,
  actorRole: null,
};

/** Interface for customers. */
export const customerPortal: Portal = {
  path: "/customer",
  name: "Customer Portal",
  shortName: "Customer",
  summary: "Place an order, pay for it and follow it until it reaches your door.",
  icon: ShoppingBag,
  actorRole: "CUSTOMER",
};

/**
 * Address of the page of an order. Only its own customer can read it, so the address says which of
 * the three demo customers is meant. The number is no secret and grants nothing.
 */
export function customerOrderPath(orderId: string, customerNumber: number): string {
  return `${customerPortal.path}/orders/${orderId}?customer=${customerNumber}`;
}

/** Interface for restaurants. */
export const restaurantPortal: Portal = {
  path: "/restaurant",
  name: "Restaurant Portal",
  shortName: "Restaurant",
  summary: "Accept or reject paid orders in time, and mark them as ready for a rider.",
  icon: Store,
  actorRole: "RESTAURANT",
};

/** Interface for riders. */
export const riderPortal: Portal = {
  path: "/rider",
  name: "Rider Portal",
  shortName: "Rider",
  summary:
    "Share a location, accept delivery offers and bring the orders to the customers.",
  icon: Bike,
  actorRole: "RIDER",
};

/** All interfaces, in the order in which they are shown. */
export const portals: Portal[] = [
  operationsPortal,
  customerPortal,
  restaurantPortal,
  riderPortal,
];
