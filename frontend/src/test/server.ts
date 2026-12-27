import { createServer, type RequestListener } from "node:http";
import type { AddressInfo } from "node:net";
import { onTestFinished } from "vitest";

/**
 * Starts a real HTTP server for one test and stops it afterwards.
 *
 * Real connections show what really happens with status codes, time limits and refused
 * connections. A replaced Axios would only show what we believe about it.
 *
 * @param listener - Answers the requests.
 * @returns Address of the server, and a function that stops it early.
 */
export async function startServer(listener: RequestListener) {
  const server = createServer(listener);
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  // Closing alone would wait for clients that keep their connection open.
  const stop = () =>
    new Promise<void>((resolve) => {
      server.close(() => resolve());
      server.closeAllConnections();
    });
  onTestFinished(stop);
  const { port } = server.address() as AddressInfo;
  return { url: `http://127.0.0.1:${port}`, stop };
}

/** Creates a listener that gives the same answer to every request. */
export function answer(status: number, body: unknown): RequestListener {
  const isText = typeof body === "string";
  return (_request, response) => {
    response.writeHead(status, {
      "Content-Type": isText ? "text/html" : "application/json",
    });
    response.end(isText ? body : JSON.stringify(body));
  };
}
