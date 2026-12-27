import axios, { type AxiosInstance } from "axios";
import { toApiError } from "@/api/errors";
import { serverClock } from "@/api/serverClock";
import { config } from "@/config";

/** What a client needs to know. */
export interface ApiClientOptions {
  /** Start of every address. Empty means "the same address as this website". */
  baseUrl: string;
  /** Longest time a request may take, in milliseconds. */
  timeoutMs: number;
  /**
   * Returns the token of the signed-in actor, or null. It is a function, so every request
   * uses the newest token. It may also return a promise, to fetch a new token first. Without it,
   * requests are sent without a token.
   */
  getAccessToken?: () => string | null | Promise<string | null>;
}

/**
 * Creates an HTTP client: an object that sends requests to one server, always with the same
 * address, time limit and error handling.
 *
 * It uses two interceptors. An interceptor is a function that every request or answer passes
 * on its way, like a checkpoint.
 *
 * Each portal has its own client with its own `getAccessToken`, see `createActor`. The token of
 * a restaurant can therefore never be sent by the customer portal by mistake, and requests
 * without a signed-in actor carry no token at all.
 *
 * The client never repeats a request. Repeating a POST could place an order twice.
 *
 * @param options - Address, time limit and the source of the token.
 * @returns A client whose errors are always `ApiError` objects.
 */
export function createApiClient({
  baseUrl,
  timeoutMs,
  getAccessToken,
}: ApiClientOptions): AxiosInstance {
  const client = axios.create({
    baseURL: baseUrl,
    timeout: timeoutMs,
    // Even a complete address of another server is appended to baseUrl, so a token cannot
    // be sent to a stranger. (Only possible if baseUrl is not empty.)
    allowAbsoluteUrls: false,
    headers: { Accept: "application/json" },
  });

  // Way out: adds the token. Never log the headers here, they would end up in the console.
  client.interceptors.request.use(async (request) => {
    const token = await getAccessToken?.();
    if (token) request.headers.set("Authorization", `Bearer ${token}`);
    return request;
  });

  // Way back: answers pass unchanged, and errors are translated into one format.
  client.interceptors.response.use(
    (response) => {
      // Every answer says what time it is on the server, see `serverClock`.
      serverClock.observe(response.headers.date);
      return response;
    },
    (error: unknown) => Promise.reject(toApiError(error)),
  );
  return client;
}

/**
 * Client for requests without a token, such as the health check and the demo session. The browser
 * adds the session cookie by itself.
 */
export const publicApiClient = createApiClient({
  baseUrl: config.apiBaseUrl,
  timeoutMs: config.apiTimeoutMs,
});
