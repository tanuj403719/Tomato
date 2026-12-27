import type { AxiosInstance } from "axios";
import { publicApiClient } from "@/api/client";
import type { DemoSession, Order, Restaurant } from "@/types/api";

/**
 * Header for every request that changes something. It protects against CSRF: another website could
 * make the browser send our cookie, but it cannot add a header of its own.
 */
export const DEMO_HEADER = { "X-Demo-Request": "1" };

/**
 * Starts a demonstration, or returns the one that is already running in this browser.
 *
 * The answer also sets a cookie with the secret of the session. It is HttpOnly, so no JavaScript
 * can read it, including ours.
 *
 * @param accessCode - Code the visitor received. It is sent in the body, never in the address,
 *   because addresses end up in logs and in the history of the browser.
 */
export async function startDemoSession(accessCode: string): Promise<DemoSession> {
  const { data } = await publicApiClient.post<DemoSession>(
    "/api/demo/session",
    { access_code: accessCode },
    { headers: DEMO_HEADER },
  );
  return data;
}

/**
 * Reads the visitor's session, with new tokens.
 *
 * @returns The session, or null if there is none.
 */
export async function getDemoSession(signal?: AbortSignal): Promise<DemoSession | null> {
  const { data } = await publicApiClient.get<{ session: DemoSession | null }>(
    "/api/demo/session",
    { signal },
  );
  return data.session;
}

/** Ends the visitor's session and deletes the cookie. Repeating it does no harm. */
export async function endDemoSession(): Promise<void> {
  await publicApiClient.delete("/api/demo/session", { headers: DEMO_HEADER });
}

/** Lists the restaurants where the visitor can order. */
export async function getRestaurants(signal?: AbortSignal): Promise<Restaurant[]> {
  const { data } = await publicApiClient.get<{ restaurants: Restaurant[] }>(
    "/api/demo/restaurants",
    { signal },
  );
  return data.restaurants;
}

/**
 * Pays for an order with simulated money.
 *
 * There is no amount in the request. The server reads the price from its database, signs the
 * payment event and passes it to the ordinary payment code.
 *
 * @param client - Client of the customer.
 * @returns The order after the payment.
 */
export async function simulatePayment(
  client: AxiosInstance,
  orderId: string,
): Promise<Order> {
  const { data } = await client.post<Order>(
    `/api/demo/orders/${orderId}/payment`,
    undefined,
    { headers: DEMO_HEADER },
  );
  return data;
}
