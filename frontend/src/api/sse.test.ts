import { expect, test } from "vitest";
import { createSseParser, type SseEvent } from "@/api/sse";

/** Reads pieces of text and returns the events in them. */
function parse(...pieces: string[]): SseEvent[] {
  const events: SseEvent[] = [];
  const read = createSseParser((event) => events.push(event));
  pieces.forEach(read);
  return events;
}

const SNAPSHOT = 'event: snapshot\ndata: {"a":1}\n\n';
const UPDATE = 'event: tracking_update\ndata: {"a":2}\n\n';

test("one piece can contain several events", () => {
  expect(parse(SNAPSHOT + UPDATE)).toEqual([
    { name: "snapshot", data: '{"a":1}' },
    { name: "tracking_update", data: '{"a":2}' },
  ]);
});

test("an event can arrive in pieces of any size", () => {
  const text = SNAPSHOT + UPDATE;
  const whole = parse(text);
  for (let cut = 1; cut < text.length; cut++) {
    expect(parse(text.slice(0, cut), text.slice(cut))).toEqual(whole);
  }
  expect(parse(...text)).toEqual(whole);
});

test("every kind of line ending works, also when it is cut in two", () => {
  const windows = SNAPSHOT.replaceAll("\n", "\r\n");
  expect(parse(windows)).toHaveLength(1);
  expect(parse(...windows)).toEqual(parse(SNAPSHOT));
  expect(parse(SNAPSHOT.replaceAll("\n", "\r") + "x")).toEqual(parse(SNAPSHOT));
});

test("heartbeats and unknown fields are no events", () => {
  expect(parse(": heartbeat\n\n", "retry: 100\nid: 7\n\n", "event: empty\n\n")).toEqual(
    [],
  );
  expect(parse("event: a\n: comment in between\ndata: 1\n\n")).toEqual([
    { name: "a", data: "1" },
  ]);
});

test("several data lines belong together, and an event without a name is a message", () => {
  expect(parse("data: one\ndata:two\n\n")).toEqual([
    { name: "message", data: "one\ntwo" },
  ]);
});

test("an event without its end is not reported", () => {
  expect(parse('event: snapshot\ndata: {"a":1}\n')).toEqual([]);
});
