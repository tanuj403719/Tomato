// @vitest-environment node
import { expect, test } from "vitest";
import { createApiClient } from "@/api/client";
import { getHealth } from "@/api/health";
import type { HealthResponse } from "@/types/api";
import { answer, startServer } from "@/test/server";

/** Asks a server that always gives the same answer for its health. */
async function getHealthFrom(status: number, body: unknown): Promise<HealthResponse> {
  const { url } = await startServer(answer(status, body));
  return getHealth({ client: createApiClient({ baseUrl: url, timeoutMs: 1000 }) });
}

test("asks /health, not /api/health", async () => {
  let path: string | undefined;
  const body = { status: "healthy", dependencies: { postgres: "up", redis: "up" } };
  const { url } = await startServer((request, response) => {
    path = request.url;
    answer(200, body)(request, response);
  });

  const health = await getHealth({
    client: createApiClient({ baseUrl: url, timeoutMs: 1000 }),
  });

  expect(path).toBe("/health");
  expect(health).toEqual(body);
});

test("a 503 with a report is an answer, not an error", async () => {
  const body = { status: "unhealthy", dependencies: { postgres: "up", redis: "down" } };
  expect(await getHealthFrom(503, body)).toEqual(body);
});

test.each([
  [
    "our own index.html with status 200",
    200,
    "<!doctype html><title>Tomato Live</title>",
  ],
  ["the 503 page of a proxy", 503, "<h1>Service Unavailable</h1>"],
  ["a report without dependencies", 200, { status: "healthy" }],
  [
    "a state that we do not know",
    200,
    { status: "healthy", dependencies: { postgres: "up", redis: "maybe" } },
  ],
])("%s is not accepted as a health report", async (_name, status, body) => {
  await expect(getHealthFrom(status, body)).rejects.toMatchObject({
    kind: "unexpected",
    status,
  });
});

test("the 502 of a proxy is an error", async () => {
  await expect(getHealthFrom(502, "Bad Gateway")).rejects.toMatchObject({
    kind: "http",
    status: 502,
  });
});
