import axios, { type AxiosInstance } from "axios";
import { toApiError } from "@/api/errors";
import { shortId } from "@/lib/format";

/** What became of a request. There is deliberately no place for a token or for its content. */
export interface ApiCall {
  /** In whose name it was sent, for example "Demo Rider 2". */
  who: string;
  method: string;
  /** Address with short IDs, for example "/api/orders/#3FA85F/status". */
  path: string;
  /** HTTP status of the answer, or null if none arrived. */
  status: number | null;
  /** Why the backend refused, in its own words, or null. */
  refusal: string | null;
  /** Time until the answer arrived, in milliseconds. */
  durationMs: number;
  /** How often the same question was asked. Only reading is ever repeated. */
  count: number;
}

const UUID = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/gi;

/**
 * Lets a client write down every request, like the flight recorder of an aeroplane.
 *
 * It takes the place of the adapter, the last part of Axios before the network. That is the only
 * place that sees the real status of every answer, whether it was a success or not. Requests and
 * answers pass unchanged.
 *
 * @param client - A client that nobody else uses.
 * @param who - In whose name it sends.
 * @param signal - Ends all requests of this client.
 * @param onCall - Receives a note about every answer.
 * @returns The same client.
 */
export function recordCalls(
  client: AxiosInstance,
  who: string,
  signal: AbortSignal,
  onCall: (call: ApiCall) => void,
): AxiosInstance {
  const send = axios.getAdapter(client.defaults.adapter);
  client.defaults.signal = signal;
  client.defaults.adapter = async (request) => {
    const startedAt = performance.now();
    /** Writes the note. */
    const report = (status: number | null, refusal: string | null) =>
      onCall({
        who,
        method: (request.method ?? "get").toUpperCase(),
        path: (request.url ?? "").replace(UUID, shortId),
        status,
        refusal,
        durationMs: performance.now() - startedAt,
        count: 1,
      });
    try {
      const response = await send(request);
      report(response.status, null);
      return response;
    } catch (error) {
      const { kind, status, message } = toApiError(error);
      // We ended this one ourselves, so there is no answer to write down.
      if (kind !== "cancelled") report(status, message);
      throw error;
    }
  };
  return client;
}

/**
 * Adds a note to a list. The same question with the same answer only raises the counter: a step
 * that asks every second would otherwise fill the page.
 */
export function addCall(calls: ApiCall[], call: ApiCall): ApiCall[] {
  const index = calls.findIndex(
    (known) =>
      call.method === "GET" &&
      known.method === "GET" &&
      known.who === call.who &&
      known.path === call.path &&
      known.status === call.status,
  );
  if (index < 0) return [...calls, call];
  return calls.with(index, { ...call, count: calls[index]!.count + 1 });
}
