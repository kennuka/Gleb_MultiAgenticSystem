import { describe, expect, it } from "vitest";
import { SseParser } from "./sse";

describe("SseParser", () => {
  it("parses events split across chunks", () => {
    const parser = new SseParser();
    expect(parser.push("event: node.started\ndata: {\"node\":")).toEqual([]);
    const messages = parser.push("\"planner\"}\n\n: keep-alive\n\nevent: run.finished\r\ndata: {}\r\n\r\n");
    expect(messages).toEqual([
      { event: "node.started", data: '{"node":"planner"}' },
      { event: "run.finished", data: "{}" },
    ]);
  });

  it("joins multi-line data and defaults the event name", () => {
    expect(new SseParser().push("data: a\ndata: b\n\n")).toEqual([{ event: "message", data: "a\nb" }]);
  });
});
