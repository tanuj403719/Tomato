/** One event of a stream. */
export interface SseEvent {
  /** What happened, for example "snapshot". */
  name: string;
  /** The content, as text. Usually JSON. */
  data: string;
}

/**
 * Creates a reader for Server-Sent Events (SSE).
 *
 * SSE is an HTTP answer that never ends. The server writes small blocks of text into it, and an
 * empty line ends each block:
 *
 *     event: tracking_update
 *     data: {"status": "PICKED_UP"}
 *
 * The network does not know about blocks. It delivers pieces of any size: half an event, or three
 * and a half. So the reader keeps what is incomplete until the rest arrives.
 *
 * The browser has `EventSource` for this, but that cannot send an Authorization header. The token
 * would have to be part of the address, where it ends up in logs.
 *
 * @param onEvent - Called for every complete event. Heartbeats (lines that begin with ":") are no
 *   events.
 * @returns A function that takes the next piece of text.
 */
export function createSseParser(onEvent: (event: SseEvent) => void) {
  let rest = "";
  let name = "";
  let data: string[] = [];

  /** Handles one complete line. */
  function readLine(line: string) {
    if (line === "") {
      if (data.length) onEvent({ name: name || "message", data: data.join("\n") });
      name = "";
      data = [];
      return;
    }
    const colon = line.indexOf(":");
    if (colon === 0) return;
    const field = colon < 0 ? line : line.slice(0, colon);
    // One space after the colon belongs to the format, not to the value.
    const value = colon < 0 ? "" : line.slice(colon + 1).replace(/^ /, "");
    if (field === "event") name = value;
    if (field === "data") data.push(value);
  }

  return (text: string) => {
    rest += text;
    // A line can end with \n, \r\n or \r. A \r at the very end waits: a \n may follow.
    const lines = rest.split(/\r\n|\n|\r(?!$)/);
    rest = lines.pop()!;
    lines.forEach(readLine);
  };
}
