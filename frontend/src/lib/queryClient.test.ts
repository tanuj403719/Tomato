import { expect, test, vi } from "vitest";
import { ApiError } from "@/api/errors";
import { createQueryClient, shouldRetry } from "@/lib/queryClient";

const unavailable = new ApiError({ kind: "http", status: 503, message: "Busy" });
const notFound = new ApiError({ kind: "http", status: 404, message: "Not found" });

test("reading is repeated twice after temporary problems only", () => {
  expect(shouldRetry(0, unavailable)).toBe(true);
  expect(shouldRetry(1, unavailable)).toBe(true);
  expect(shouldRetry(2, unavailable)).toBe(false);
  expect(shouldRetry(0, notFound)).toBe(false);
  expect(shouldRetry(0, new Error("Mistake in our code"))).toBe(false);
});

test("a change is never repeated by itself", async () => {
  const client = createQueryClient();
  const placeOrder = vi.fn().mockRejectedValue(unavailable);

  const mutation = client.getMutationCache().build(client, { mutationFn: placeOrder });

  await expect(mutation.execute(undefined)).rejects.toBe(unavailable);
  expect(placeOrder).toHaveBeenCalledOnce();
});
