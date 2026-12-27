// @vitest-environment node
import { inspect } from "node:util";
import { expect, test } from "vitest";
import { createApiClient } from "@/api/client";
import { ApiError, toApiError } from "@/api/errors";
import { answer, startServer } from "@/test/server";

/** Waits for a request that must fail, and returns its error. */
async function errorOf(request: Promise<unknown>): Promise<ApiError> {
  const error: unknown = await request.then(
    () => new Error("The request succeeded"),
    (reason: unknown) => reason,
  );
  expect(error).toBeInstanceOf(ApiError);
  return error as ApiError;
}

test("keeps the status and the sentence of the backend", async () => {
  const { url } = await startServer(answer(409, { detail: "The order is not paid" }));
  const client = createApiClient({ baseUrl: url, timeoutMs: 1000 });

  const error = await errorOf(client.post("/api/orders/1/status"));

  expect(error).toMatchObject({
    kind: "http",
    status: 409,
    message: "The order is not paid",
    fieldErrors: [],
    isTemporary: false,
  });
});

test("translates the invalid fields of a 422 answer", async () => {
  // Exactly what FastAPI sends, see handle_validation_error in the backend.
  const detail = [
    {
      type: "less_than_equal",
      loc: ["body", "delivery_location", "lat"],
      msg: "Input should be less than or equal to 90",
    },
  ];
  const { url } = await startServer(answer(422, { detail }));
  const client = createApiClient({ baseUrl: url, timeoutMs: 1000 });

  const error = await errorOf(client.post("/api/orders"));

  expect(error.status).toBe(422);
  expect(error.message).toBe("Some values are not valid.");
  expect(error.fieldErrors).toEqual([
    {
      field: "delivery_location.lat",
      message: "Input should be less than or equal to 90",
    },
  ]);
});

test("does not show the HTML page of a proxy to the user", async () => {
  const { url } = await startServer(answer(502, "<h1>Bad Gateway</h1>"));
  const client = createApiClient({ baseUrl: url, timeoutMs: 1000 });

  const error = await errorOf(client.get("/health"));

  expect(error).toMatchObject({ kind: "http", status: 502, isTemporary: true });
  expect(error.message).toBe("The API is not reachable.");
});

test("a refused connection is a network error without a status", async () => {
  const { url, stop } = await startServer(answer(200, {}));
  await stop();
  const client = createApiClient({ baseUrl: url, timeoutMs: 1000 });

  const error = await errorOf(client.get("/health"));

  expect(error).toMatchObject({ kind: "network", status: null, isTemporary: true });
});

test("stops waiting after the time limit", async () => {
  const { url } = await startServer(() => {
    // Never answers.
  });
  const client = createApiClient({ baseUrl: url, timeoutMs: 50 });

  expect(await errorOf(client.get("/health"))).toMatchObject({
    kind: "timeout",
    status: null,
  });
});

test("a cancelled request is not reported as a network problem", async () => {
  const { url } = await startServer(() => {
    // Never answers.
  });
  const client = createApiClient({ baseUrl: url, timeoutMs: 1000 });
  const controller = new AbortController();

  const request = errorOf(client.get("/health", { signal: controller.signal }));
  controller.abort();

  expect(await request).toMatchObject({ kind: "cancelled", isTemporary: false });
});

test("sends every request only once, even if it fails", async () => {
  let count = 0;
  const { url } = await startServer((request, response) => {
    count += 1;
    answer(503, { detail: "Busy" })(request, response);
  });
  const client = createApiClient({ baseUrl: url, timeoutMs: 1000 });

  await errorOf(client.post("/api/orders"));

  expect(count).toBe(1);
});

test("sends the newest token, and none if nobody is signed in", async () => {
  const received: (string | undefined)[] = [];
  const { url } = await startServer((request, response) => {
    received.push(request.headers.authorization);
    answer(200, {})(request, response);
  });
  let token: string | null = null;
  const client = createApiClient({
    baseUrl: url,
    timeoutMs: 1000,
    getAccessToken: () => token,
  });

  await client.get("/api/orders/1");
  token = "first";
  await client.get("/api/orders/1");
  token = "second";
  await client.get("/api/orders/1");

  expect(received).toEqual([undefined, "Bearer first", "Bearer second"]);
});

test("an error contains no token, so it can be logged", async () => {
  const { url } = await startServer(answer(500, "crash"));
  const client = createApiClient({
    baseUrl: url,
    timeoutMs: 1000,
    getAccessToken: () => "very-secret-token",
  });

  const error = await errorOf(client.get("/api/orders/1"));

  expect(inspect(error, { depth: 10, showHidden: true })).not.toContain("very-secret");
});

test("a token is never sent to another server", async () => {
  let strangerWasAsked = false;
  const stranger = await startServer((request, response) => {
    strangerWasAsked = true;
    answer(200, {})(request, response);
  });
  const { url } = await startServer(answer(404, { detail: "Not Found" }));
  const client = createApiClient({
    baseUrl: url,
    timeoutMs: 1000,
    getAccessToken: () => "token",
  });

  expect((await errorOf(client.get(`${stranger.url}/steal`))).status).toBe(404);
  expect(strangerWasAsked).toBe(false);
});

test("a mistake in our own code also becomes an ApiError", () => {
  expect(toApiError(new TypeError("x is undefined"))).toMatchObject({
    kind: "unexpected",
    status: null,
  });
});
