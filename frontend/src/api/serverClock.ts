/** How many observations are remembered. */
const MAX_SAMPLES = 20;

/**
 * Estimates the time on the server.
 *
 * An offer ends at a time that the server has written down. If the clock of this computer is two
 * minutes slow, a countdown with its own time would show two minutes too much. So we compare both
 * clocks: every HTTP answer has a `Date` header with the time of the server.
 *
 * The header has no fractions of a second and needs some time to arrive, so a single comparison
 * always sees the server up to a second too early, and never too late. The largest difference of
 * the last answers is therefore the best one.
 *
 * It is only for texts such as "12 s left". Whether an offer can still be accepted is decided by
 * the backend alone.
 */
export class ServerClock {
  private samples: number[] = [];

  /**
   * Compares the clocks once.
   *
   * @param dateHeader - Content of the `Date` header. Anything unreadable is ignored.
   */
  observe(dateHeader: unknown) {
    const serverTime = typeof dateHeader === "string" ? Date.parse(dateHeader) : NaN;
    if (Number.isNaN(serverTime)) return;
    this.samples = [...this.samples, serverTime - Date.now()].slice(-MAX_SAMPLES);
  }

  /** How many milliseconds the server is ahead of this computer. 0 if nobody knows. */
  get offsetMs(): number {
    return this.samples.length ? Math.max(...this.samples) : 0;
  }

  /**
   * Converts a time of this computer into the time of the server.
   *
   * @param localTime - Milliseconds since 1970, by default now.
   */
  toServerTime(localTime = Date.now()): number {
    return localTime + this.offsetMs;
  }
}

/** The clock of our backend, shared by all clients of the website. */
export const serverClock = new ServerClock();
