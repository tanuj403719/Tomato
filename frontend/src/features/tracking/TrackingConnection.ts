import { ApiError } from "@/api/errors";
import { createSseParser } from "@/api/sse";
import { readTrackingEvent } from "@/features/tracking/trackingEvents";
import type { TrackingState } from "@/types/api";

/**
 * State of a live connection:
 *
 * - `connecting`: the first attempt is running.
 * - `live`: changes arrive by themselves.
 * - `reconnecting`: the connection was lost, and we try again.
 * - `unavailable`: nothing has worked for a while, or the access was refused. After an outage, we
 *   still try, slowly.
 * - `completed`: the order is delivered or cancelled. There is nothing left to follow.
 */
export type TrackingStatus =
  "connecting" | "live" | "reconnecting" | "unavailable" | "completed";

/** What the page can show about a connection. */
export interface TrackingView {
  status: TrackingStatus;
  /** Last state that arrived. It is only current while the status is `live`. */
  state: TrackingState | null;
}

/** What a connection needs. */
export interface TrackingConnectionOptions {
  orderId: string;
  /** Start of every address, as for Axios. */
  baseUrl: string;
  /** Returns the customer's token. With `true`, it fetches a new one. */
  getAccessToken: (mustRenew: boolean) => Promise<string>;
  /** Called after every change. Never called again after `stop`. */
  onChange: (view: TrackingView) => void;
  /** Longest wait for the beginning of an answer, in milliseconds. */
  connectTimeoutMs: number;
}

/** The server sends a heartbeat every 15 seconds. After this silence, the connection is dead. */
const SILENCE_MS = 40_000;
/** Pause before the first new attempt. It doubles with every failure, up to the maximum. */
const RETRY_BASE_MS = 1_000;
const RETRY_MAX_MS = 30_000;
/** A connection that lasted this long was a good one, so the pauses start from the beginning. */
const STABLE_MS = 10_000;
/** After this many failures in a row, we say that tracking is unavailable. */
const FAILURES_UNTIL_UNAVAILABLE = 4;

/**
 * Calculates the pause before the next attempt.
 *
 * Exponential backoff: 1, 2, 4, 8 ... seconds, so a server that struggles is not flooded. Jitter:
 * half of it is random. When a server restarts, all visitors lose their connection in the same
 * moment, and without chance they would also all come back in the same moment.
 *
 * @param failures - How many attempts have failed in a row, at least 1.
 */
export function retryDelayMs(failures: number, random = Math.random): number {
  const full = Math.min(RETRY_MAX_MS, RETRY_BASE_MS * 2 ** (failures - 1));
  return full / 2 + (full / 2) * random();
}

/** How one attempt ended. */
type Outcome = "completed" | "refused" | "token" | "lost";

/**
 * Follows one order through Server-Sent Events, and connects again whenever necessary.
 *
 * An AbortController is a switch for ending a request. Whoever holds the `signal` learns about it:
 * `fetch` closes the connection, and our pauses end at once. `stop` uses it, so nothing continues
 * in the background after the visitor has left the page.
 */
export class TrackingConnection {
  private readonly options: TrackingConnectionOptions;
  private readonly lifetime = new AbortController();
  private view: TrackingView = { status: "connecting", state: null };

  constructor(options: TrackingConnectionOptions) {
    this.options = options;
  }

  /** Follows the order until it is delivered, the access is refused, or `stop` is called. */
  async run(): Promise<void> {
    let failures = 0;
    let mustRenew = false;
    while (!this.lifetime.signal.aborted) {
      const startedAt = Date.now();
      const outcome = await this.connect(mustRenew);
      if (this.lifetime.signal.aborted) return;
      if (outcome === "completed") return this.change({ status: "completed" });
      const wasStable = Date.now() - startedAt >= STABLE_MS;
      // A brand-new token was refused as well, so another one would not help either. If it worked
      // for a while, its time is simply over, like that of the one before.
      if (outcome === "refused" || (outcome === "token" && mustRenew && !wasStable)) {
        return this.change({ status: "unavailable" });
      }
      failures = wasStable ? 1 : failures + 1;
      mustRenew = outcome === "token";
      this.change({
        status: failures >= FAILURES_UNTIL_UNAVAILABLE ? "unavailable" : "reconnecting",
      });
      // A token that ended is normal, and a new one is waiting.
      if (outcome !== "token") await this.pause(retryDelayMs(failures));
    }
  }

  /** Ends everything at once. Nothing is reported afterwards. */
  stop() {
    this.lifetime.abort();
  }

  /** Opens one connection and reads it to its end. Never throws. */
  private async connect(mustRenew: boolean): Promise<Outcome> {
    const attempt = new AbortController();
    /** Ends only this attempt. */
    const end = () => attempt.abort();
    this.lifetime.signal.addEventListener("abort", end);
    let watchdog = setTimeout(end, this.options.connectTimeoutMs);
    /** Notes that something arrived, and starts to count the silence again. */
    const noteLife = () => {
      clearTimeout(watchdog);
      watchdog = setTimeout(end, SILENCE_MS);
    };

    try {
      const token = await this.options.getAccessToken(mustRenew);
      if (attempt.signal.aborted) return "lost";
      const { baseUrl, orderId } = this.options;
      const response = await fetch(
        `${baseUrl}/api/orders/${encodeURIComponent(orderId)}/track`,
        {
          headers: { Accept: "text/event-stream", Authorization: `Bearer ${token}` },
          signal: attempt.signal,
          cache: "no-store",
        },
      );
      if (response.status === 401) return "token";
      // Other refusals (403, 404) are final. 429 and problems of the server are not.
      if (response.status >= 400 && response.status < 500 && response.status !== 429) {
        return "refused";
      }
      const isStream = response.headers
        .get("Content-Type")
        ?.includes("text/event-stream");
      if (!response.ok || !isStream || !response.body) return "lost";
      noteLife();
      return await this.read(response.body, noteLife, attempt.signal);
    } catch (error) {
      // The session is over, so there will never be a token again.
      return error instanceof ApiError && error.status === 401 ? "refused" : "lost";
    } finally {
      clearTimeout(watchdog);
      // Closes the connection, also if we have stopped reading before its end.
      end();
      this.lifetime.signal.removeEventListener("abort", end);
    }
  }

  /** Reads the events of an open connection. */
  private async read(
    body: ReadableStream<Uint8Array>,
    noteLife: () => void,
    signal: AbortSignal,
  ): Promise<Outcome> {
    let outcome: Outcome | null = null;
    const parse = createSseParser((event) => {
      if (outcome || signal.aborted) return;
      const known = readTrackingEvent(event, this.options.orderId);
      if (known?.kind === "state") {
        this.change({ status: "live", state: known.state });
        if (known.isFinal) outcome = "completed";
      } else if (known?.kind === "problem") {
        this.change({ status: "unavailable" });
      } else if (known?.kind === "closed") {
        outcome = known.reason === "token_expired" ? "token" : "lost";
      }
    });
    const reader = body.getReader();
    // `stream: true`: a letter such as "é" has two bytes, and they can arrive separately.
    const decoder = new TextDecoder();
    while (!outcome) {
      const { done, value } = await reader.read();
      if (done || signal.aborted) return "lost";
      noteLife();
      parse(decoder.decode(value, { stream: true }));
    }
    return outcome;
  }

  /** Waits, but not longer than until `stop`. */
  private pause(milliseconds: number): Promise<void> {
    const { signal } = this.lifetime;
    return new Promise((resolve) => {
      if (signal.aborted) return resolve();
      const timer = setTimeout(finish, milliseconds);
      /** Ends the pause, for whichever reason. */
      function finish() {
        clearTimeout(timer);
        signal.removeEventListener("abort", finish);
        resolve();
      }
      signal.addEventListener("abort", finish);
    });
  }

  /** Changes the view and reports it, unless nobody wants to know any more. */
  private change(changes: Partial<TrackingView>) {
    if (this.lifetime.signal.aborted) return;
    this.view = { ...this.view, ...changes };
    this.options.onChange(this.view);
  }
}
