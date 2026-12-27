import type { Actor } from "@/features/session/actor";
import type { NewOrder } from "@/types/api";

/** Start of the name of every entry. Then come the ID of the demo session and of the customer. */
const PREFIX = "tomato-live:pending-order:";

/** Name of the entry of one customer. The orders of the three customers must never be mixed up. */
function nameOf({ sessionId, id }: Actor): string {
  return `${PREFIX}${sessionId}:${id}`;
}

/** An order that was sent, but about which we have no clear answer yet. */
export interface PendingOrder {
  /** The idempotency key of the first attempt. */
  key: string;
  /** The exact request of the first attempt. */
  order: NewOrder;
}

/*
 * Imagine that the answer to an order is lost and the visitor reloads the page. Everything in
 * memory is gone, also the idempotency key. A new attempt would get a new key, and the backend
 * could not know that both mean the same order. So the key has to survive the reload.
 *
 * sessionStorage belongs to one browser tab and is deleted with it. The entry contains the order
 * and its key, but never a token. It is deleted as soon as the backend has given a clear answer,
 * and at the latest when the demo session ends.
 */

/** Whether a stored value has the right form. Anybody can change it in their own browser. */
function isPendingOrder(value: unknown): value is PendingOrder {
  if (typeof value !== "object" || value === null) return false;
  const { key, order } = value as Partial<PendingOrder>;
  return (
    typeof key === "string" &&
    /^[\x21-\x7e]{1,255}$/.test(key) &&
    typeof order === "object" &&
    order !== null &&
    typeof order.restaurant_id === "string" &&
    typeof order.delivery_address === "string" &&
    typeof order.delivery_location?.lat === "number" &&
    typeof order.delivery_location.lng === "number" &&
    typeof order.total === "number"
  );
}

/**
 * Reads the unfinished order of a customer.
 *
 * @returns The order, or null if there is none.
 */
export function readPendingOrder(customer: Actor): PendingOrder | null {
  try {
    const text = sessionStorage.getItem(nameOf(customer));
    const value: unknown = text ? JSON.parse(text) : null;
    return isPendingOrder(value) ? value : null;
  } catch {
    // The browser forbids storage, or the text is damaged.
    return null;
  }
}

/** Writes an order down BEFORE it is sent. */
export function savePendingOrder(customer: Actor, pending: PendingOrder) {
  try {
    sessionStorage.setItem(nameOf(customer), JSON.stringify(pending));
  } catch {
    // Without storage, ordering still works. Only a reload would forget the key.
  }
}

/** Deletes an order whose fate is known. */
export function forgetPendingOrder(customer: Actor) {
  try {
    sessionStorage.removeItem(nameOf(customer));
  } catch {
    // Nothing can be stored, so nothing has to be deleted.
  }
}

/**
 * Deletes what belongs to other demo sessions.
 *
 * @param currentSessionId - The running session, or null if there is none.
 */
export function forgetPendingOrders(currentSessionId: string | null) {
  try {
    for (const name of Object.keys(sessionStorage)) {
      if (name.startsWith(PREFIX) && !name.startsWith(`${PREFIX}${currentSessionId}:`)) {
        sessionStorage.removeItem(name);
      }
    }
  } catch {
    // See above.
  }
}
