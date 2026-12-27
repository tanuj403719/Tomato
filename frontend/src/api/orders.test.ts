import { expect, test } from "vitest";
import { createOrder, placeOrder } from "@/api/orders";
import { createActor, SESSION_KEY } from "@/features/session/actor";
import { createQueryClient } from "@/lib/queryClient";
import { startFakeBackend } from "@/test/fakeBackend";
import type { NewOrder } from "@/types/api";

test("the status tells whether an order is new or was known already", async () => {
  const backend = startFakeBackend();
  const session = backend.startSession();
  const queryClient = createQueryClient();
  queryClient.setQueryData(SESSION_KEY, session);
  const { client } = createActor(
    queryClient,
    session,
    "CUSTOMER",
    session.customers[0]!.id,
  );
  const order: NewOrder = {
    restaurant_id: session.restaurants[0]!.id,
    delivery_address: "1 Test Street",
    delivery_location: { lat: 28.61, lng: 77.03 },
    total: 100,
  };

  const first = await placeOrder(client, order, "key");
  const second = await placeOrder(client, order, "key");
  expect([first.status, second.status]).toEqual([201, 200]);
  expect(second.order.id).toBe(first.order.id);
  // For the pages of the customer, only the order matters.
  expect(await createOrder(client, order, "key")).toEqual(second.order);
  expect(backend.orders).toHaveLength(1);
  expect(backend.requests.map(({ idempotencyKey }) => idempotencyKey)).toEqual([
    "key",
    "key",
    "key",
  ]);
});
