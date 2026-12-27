import { QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, expect, test } from "vitest";
import { listOrders } from "@/api/orders";
import { useCreateOrder } from "@/features/orders/useOrders";
import { createActor, SESSION_KEY } from "@/features/session/actor";
import { createQueryClient } from "@/lib/queryClient";
import { startFakeBackend, type FakeBackend } from "@/test/fakeBackend";

/*
 * These tests look at one protection at a time. On the complete pages, a second one often catches
 * the same mistake, so a broken first one would stay unnoticed.
 */

let backend: FakeBackend;

beforeEach(() => {
  backend = startFakeBackend();
});

test("an actor of a replaced session sends nothing at all", async () => {
  const queryClient = createQueryClient();
  const old = backend.startSession();
  queryClient.setQueryData(SESSION_KEY, old);
  const customer = createActor(queryClient, old, "CUSTOMER", old.customers[0]!.id);

  // Another session, whose tokens would work.
  queryClient.setQueryData(SESSION_KEY, backend.startSession());
  const request = listOrders(customer.client, { statuses: [], cursor: null, limit: 1 });

  await expect(request).rejects.toMatchObject({
    status: 401,
    message: "This demo session has ended.",
  });
  expect(backend.received("GET", /orders/)).toHaveLength(0);
});

test("every confirmed order is followed by a new key, also in the same form", async () => {
  const queryClient = createQueryClient();
  const session = backend.startSession();
  queryClient.setQueryData(SESSION_KEY, session);
  const customer = createActor(
    queryClient,
    session,
    "CUSTOMER",
    session.customers[0]!.id,
  );
  const { result } = renderHook(() => useCreateOrder(customer), {
    wrapper: ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    ),
  });
  const order = {
    restaurant_id: session.restaurants[0]!.id,
    delivery_address: "1 Test Street",
    delivery_location: { lat: 1, lng: 1 },
    total: 5,
  };

  // The same content twice, on purpose: somebody may want the same meal again.
  await act(() => result.current.mutateAsync(order));
  await act(() => result.current.mutateAsync(order));

  expect(backend.orders).toHaveLength(2);
});
