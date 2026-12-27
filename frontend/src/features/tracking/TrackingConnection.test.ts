// @vitest-environment node
import type { ServerResponse } from "node:http";
import { afterEach, expect, onTestFinished, test, vi } from "vitest";
import { ApiError } from "@/api/errors";
import {
  retryDelayMs,
  TrackingConnection,
  type TrackingConnectionOptions,
  type TrackingView,
} from "@/features/tracking/TrackingConnection";
import { startServer } from "@/test/server";
import type { TrackingState } from "@/types/api";

/*
 * Most of these tests use a real HTTP server on this computer, because a replaced `fetch` would
 * not show how broken connections really look.
 */

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

/** Describes the order that all tests follow. */
const state = (changes: Partial<TrackingState> = {}): TrackingState => ({
  order_id: "order-1",
  status: "READY",
  payment_status: "SUCCEEDED",
  dispatch_status: "SEARCHING",
  cancellation_reason: null,
  rider_id: null,
  rider_location: null,
  rider_online: null,
  updated_at: "2026-01-01T10:00:00Z",
  ...changes,
});

/** Writes an event as the backend does. */
const event = (name: string, data: unknown) =>
  `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`;

/** What the server does with one connection. */
type Answer = (response: ServerResponse) => void;

/** Begins a stream and sends some text. */
function open(response: ServerResponse, ...pieces: string[]) {
  response.writeHead(200, { "Content-Type": "text/event-stream" });
  pieces.forEach((piece) => response.write(piece));
}

/** Refuses with a status. */
const refuse =
  (status: number): Answer =>
  (response) =>
    response.writeHead(status, { "Content-Type": "application/json" }).end("{}");

/**
 * Starts a server that gives one answer after the other, and a connection to it. The last answer
 * is repeated.
 */
async function follow(
  answers: Answer[],
  options: Partial<TrackingConnectionOptions> = {},
) {
  const views: TrackingView[] = [];
  const requests: { url?: string; token?: string }[] = [];
  let openCount = 0;
  let mostOpen = 0;
  const { url } = await startServer((request, response) => {
    requests.push({ url: request.url, token: request.headers.authorization });
    mostOpen = Math.max(mostOpen, ++openCount);
    response.on("close", () => openCount--);
    (answers[requests.length - 1] ?? answers.at(-1)!)(response);
  });
  let tokenCount = 1;
  const getAccessToken = vi.fn((mustRenew: boolean) =>
    Promise.resolve(`token-${mustRenew ? ++tokenCount : tokenCount}`),
  );
  const connection = new TrackingConnection({
    orderId: "order-1",
    baseUrl: url,
    connectTimeoutMs: 1_000,
    getAccessToken,
    onChange: (view) => views.push(view),
    ...options,
  });
  onTestFinished(() => connection.stop());
  return {
    connection,
    ended: connection.run(),
    views,
    requests,
    getAccessToken,
    getOpen: () => openCount,
    getMostOpen: () => mostOpen,
  };
}

/** Waits for a condition, longer than the first two pauses together. */
const eventually = (check: () => void) => vi.waitFor(check, { timeout: 5_000 });

test("a delivery is followed to its end, and nothing is asked afterwards", async () => {
  const { ended, views, requests, getOpen } = await follow([
    (response) =>
      open(
        response,
        event("snapshot", state()),
        event("tracking_update", state({ status: "PICKED_UP" })) +
          event("completed", state({ status: "DELIVERED" })),
      ),
  ]);
  await ended;
  expect(views.map(({ status, state }) => [status, state?.status])).toEqual([
    ["live", "READY"],
    ["live", "PICKED_UP"],
    ["live", "DELIVERED"],
    ["completed", "DELIVERED"],
  ]);
  // The token is in the header and never in the address.
  expect(requests).toEqual([
    { url: "/api/orders/order-1/track", token: "Bearer token-1" },
  ]);
  await eventually(() => expect(getOpen()).toBe(0));
});

test("an event that arrives in pieces is put together, also within a letter", async () => {
  const bytes = Buffer.from(
    `event: snapshot\ndata: ${JSON.stringify({ ...state(), note: "Café 😀" })}\n\n`,
  );
  const { views } = await follow([
    (response) => {
      open(response);
      const cut = bytes.indexOf("é") + 1;
      response.write(bytes.subarray(0, cut));
      setTimeout(() => response.write(bytes.subarray(cut)), 50);
    },
  ]);
  await eventually(() => expect(views).toHaveLength(1));
  expect(views[0]!.state).toMatchObject({ note: "Café 😀" });
});

test("heartbeats and damaged events change nothing", async () => {
  const { views, requests } = await follow([
    (response) =>
      open(
        response,
        event("snapshot", state()),
        ": heartbeat\n\n",
        "event: tracking_update\ndata: {oops\n\n",
        event("tracking_update", state({ order_id: "order-2" })),
        event("tracking_update", state({ status: "PICKED_UP" })),
      ),
  ]);
  await eventually(() => expect(views).toHaveLength(2));
  expect(views[1]).toMatchObject({ status: "live", state: { status: "PICKED_UP" } });
  expect(requests).toHaveLength(1);
});

test("after an interruption, it connects again and keeps the last state meanwhile", async () => {
  const { views, requests, getMostOpen } = await follow([
    (response) => {
      open(response, event("snapshot", state()));
      setTimeout(() => response.destroy(), 50);
    },
    (response) => open(response, event("snapshot", state({ status: "PICKED_UP" }))),
  ]);
  await eventually(() =>
    expect(views.map(({ status }) => status)).toEqual(["live", "reconnecting", "live"]),
  );
  expect(views[1]!.state?.status).toBe("READY");
  expect(views[2]!.state?.status).toBe("PICKED_UP");
  expect(requests).toHaveLength(2);
  // Never two streams for the same order.
  expect(getMostOpen()).toBe(1);
});

test("an expired token is replaced by a new one, without a pause", async () => {
  const { views, requests, getAccessToken } = await follow([
    (response) =>
      open(
        response,
        event("snapshot", state()),
        event("closed", { reason: "token_expired" }),
      ),
    (response) => open(response, event("snapshot", state())),
  ]);
  await vi.waitFor(() => expect(requests).toHaveLength(2), { timeout: 400 });
  expect(getAccessToken.mock.calls).toEqual([[false], [true]]);
  expect(requests[1]!.token).toBe("Bearer token-2");
  await eventually(() => expect(views.at(-1)!.status).toBe("live"));
});

test("a new token that is refused as well ends the attempts", async () => {
  const { ended, views, requests } = await follow([refuse(401)]);
  await ended;
  expect(views.at(-1)!.status).toBe("unavailable");
  expect(requests).toHaveLength(2);
});

test("without a session, there is no token and no request", async () => {
  const { ended, views, requests } = await follow([refuse(500)], {
    getAccessToken: () =>
      Promise.reject(new ApiError({ kind: "http", status: 401, message: "Ended" })),
  });
  await ended;
  expect(views).toEqual([{ status: "unavailable", state: null }]);
  expect(requests).toHaveLength(0);
});

test.each([403, 404])("the status %i is final", async (status) => {
  const { ended, views, requests } = await follow([refuse(status)]);
  await ended;
  expect(views.at(-1)!.status).toBe("unavailable");
  expect(requests).toHaveLength(1);
});

test("a page instead of a stream counts as a failure", async () => {
  const { views } = await follow([
    (response) => response.writeHead(200, { "Content-Type": "text/html" }).end("<html>"),
  ]);
  await eventually(() => expect(views[0]?.status).toBe("reconnecting"));
});

test("a server that never answers is given up after the time limit", async () => {
  const { views } = await follow([() => {}], { connectTimeoutMs: 100 });
  await eventually(() => expect(views[0]?.status).toBe("reconnecting"));
});

test("stopping closes the connection, and nothing is reported afterwards", async () => {
  const { connection, ended, views, requests, getOpen } = await follow([
    (response) => {
      open(response, event("snapshot", state()));
      const timer = setInterval(
        () => response.write(event("tracking_update", state())),
        20,
      );
      response.on("close", () => clearInterval(timer));
    },
  ]);
  await eventually(() => expect(views.length).toBeGreaterThan(0));

  connection.stop();
  const count = views.length;
  await ended;
  await eventually(() => expect(getOpen()).toBe(0));
  await new Promise((resolve) => setTimeout(resolve, 100));

  expect(views).toHaveLength(count);
  expect(requests).toHaveLength(1);
});

test("stopping also ends the pause between two attempts", async () => {
  const { connection, ended, views, requests } = await follow([refuse(503)]);
  await eventually(() => expect(views[0]?.status).toBe("reconnecting"));
  connection.stop();
  await ended;
  expect(requests).toHaveLength(1);
});

test("the pauses grow up to a limit, and half of each is random", () => {
  const longest = [1, 2, 3, 4, 5, 6, 20].map((n) => retryDelayMs(n, () => 1));
  expect(longest).toEqual([1_000, 2_000, 4_000, 8_000, 16_000, 30_000, 30_000]);
  expect(retryDelayMs(3, () => 0)).toBe(2_000);
});

test("after four failures, it says so but does not give up", async () => {
  vi.useFakeTimers();
  const fetchStub = vi.fn(() => Promise.reject(new TypeError("Failed to fetch")));
  vi.stubGlobal("fetch", fetchStub);
  const views: TrackingView[] = [];
  const connection = new TrackingConnection({
    orderId: "order-1",
    baseUrl: "",
    connectTimeoutMs: 1_000,
    getAccessToken: () => Promise.resolve("token"),
    onChange: (view) => views.push(view),
  });
  void connection.run();
  await vi.advanceTimersByTimeAsync(20_000);
  expect(views.slice(0, 4).map(({ status }) => status)).toEqual([
    "reconnecting",
    "reconnecting",
    "reconnecting",
    "unavailable",
  ]);
  const count = fetchStub.mock.calls.length;
  await vi.advanceTimersByTimeAsync(60_000);
  expect(fetchStub.mock.calls.length).toBeGreaterThan(count);
  connection.stop();
  expect(vi.getTimerCount()).toBe(0);
});

test("a connection that is silent for too long counts as dead", async () => {
  vi.useFakeTimers();
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const fetchStub = vi.fn((_url: string, { signal }: RequestInit) => {
    const body = new ReadableStream<Uint8Array>({
      start(own) {
        controller = own;
        signal!.addEventListener("abort", () => own.error(new Error("aborted")));
      },
    });
    const headers = { "Content-Type": "text/event-stream" };
    return Promise.resolve(new Response(body, { headers }));
  });
  vi.stubGlobal("fetch", fetchStub);
  const connection = new TrackingConnection({
    orderId: "order-1",
    baseUrl: "",
    connectTimeoutMs: 1_000,
    getAccessToken: () => Promise.resolve("token"),
    onChange: () => {},
  });
  void connection.run();
  // Heartbeats every 15 seconds keep it alive.
  for (let count = 0; count < 5; count++) {
    await vi.advanceTimersByTimeAsync(15_000);
    controller.enqueue(new TextEncoder().encode(": heartbeat\n\n"));
  }
  expect(fetchStub).toHaveBeenCalledTimes(1);

  await vi.advanceTimersByTimeAsync(42_000);
  expect(fetchStub).toHaveBeenCalledTimes(2);
  connection.stop();
});
