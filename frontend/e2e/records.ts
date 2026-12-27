import { expect, test } from "@playwright/test";
import { CONTROL_URL } from "./environment.ts";

/** What PostgreSQL has stored about an order. */
export interface OrderRecord {
  status: string;
  payment_status: string;
  dispatch_status: string;
  rider_id: string | null;
  session_id: string;
  history: string[];
  payments: number;
  events: number;
  published_events: number;
  jobs: number;
  finished_jobs: number;
  /** Amounts of all refunds, or null if there is none. */
  refunds: number[] | null;
  refund_events: string[] | null;
  /** All offers, oldest first. Times are in seconds. */
  offers: {
    rider_id: string;
    status: "PENDING" | "ACCEPTED" | "EXPIRED" | "CANCELLED";
    offered_at: number;
    expires_at: number;
    responded_at: number | null;
  }[];
}

/**
 * Reads an order past the website and past the API, directly from the database.
 *
 * @returns Null if this system has no control server. Then the test can only check what a visitor
 *   sees, and the report says so.
 */
export async function readRecord(orderId: string): Promise<OrderRecord | null> {
  if (!CONTROL_URL) {
    test.info().annotations.push({ type: "not checked", description: "database" });
    return null;
  }
  const answer = await fetch(`${CONTROL_URL}/orders/${orderId}`);
  expect(answer.status, `order ${orderId} is in the database`).toBe(200);
  return (await answer.json()) as OrderRecord;
}

/** Checks everything that is true for every order that was delivered. */
export function expectDelivered(record: OrderRecord) {
  expect(record).toMatchObject({
    status: "DELIVERED",
    payment_status: "SUCCEEDED",
    dispatch_status: "COMPLETED",
    history: ["PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED"],
    payments: 1,
    events: 1,
    published_events: 1,
    jobs: 1,
    finished_jobs: 1,
  });
  const accepted = record.offers.filter(({ status }) => status === "ACCEPTED");
  expect(accepted.map(({ rider_id }) => rider_id)).toEqual([record.rider_id]);
  expect(record.offers.filter(({ status }) => status === "PENDING")).toEqual([]);
}

/** Stops or starts a program or a server of the isolated copy. */
export async function control(name: string, action: "stop" | "start") {
  const answer = await fetch(`${CONTROL_URL}/control/${name}/${action}`, {
    method: "POST",
  });
  expect(answer.status, `${action} ${name}`).toBe(204);
}
