import { afterEach, describe, expect, it } from "vitest";

import { HybridRagClient, HybridRagError, readEvents, type StreamEvent } from "../src/hybridrag.js";
import { DONE, type Fake, json, sse, startFake, streamAnswer } from "./fake-hybridrag.js";

async function* bytes(...parts: Uint8Array[]): AsyncGenerator<Uint8Array> {
  for (const part of parts) yield part;
}

function splitEvery(data: Uint8Array, size: number): Uint8Array[] {
  const parts: Uint8Array[] = [];
  for (let i = 0; i < data.length; i += size) parts.push(data.slice(i, i + size));
  return parts;
}

async function collect(body: AsyncIterable<Uint8Array>): Promise<StreamEvent[]> {
  const events: StreamEvent[] = [];
  for await (const event of readEvents(body)) events.push(event);
  return events;
}

const encode = (text: string) => new TextEncoder().encode(text);

describe("readEvents", () => {
  it("rebuilds events split across chunks, even inside a multi-byte character", async () => {
    const text = sse({ type: "token", text: "Überstunden " }, { type: "token", text: "kosten 25 €" }, DONE);
    for (const size of [1, 3, 7, 64]) {
      const events = await collect(bytes(...splitEvery(encode(text), size)));
      expect(events.map((e) => e.type)).toEqual(["token", "token", "done"]);
      expect(events[0]).toEqual({ type: "token", text: "Überstunden " });
      expect(events[1]).toEqual({ type: "token", text: "kosten 25 €" });
      expect(events[2]).toEqual(DONE);
    }
  });

  it("reads CRLF line endings and a last event without a blank line", async () => {
    const text = `data: ${JSON.stringify({ type: "token", text: "a" })}\r\n\r\ndata: ${JSON.stringify(DONE)}`;
    const events = await collect(bytes(encode(text)));
    expect(events.map((e) => e.type)).toEqual(["token", "done"]);
  });

  it("skips comments and unknown event types, but rejects broken ones", async () => {
    const ok = `: keep-alive\n\n${sse({ type: "progress", step: 1 }, DONE)}`;
    expect((await collect(bytes(encode(ok)))).map((e) => e.type)).toEqual(["done"]);
    await expect(collect(bytes(encode("data: {not json\n\n")))).rejects.toThrow("not JSON");
    await expect(collect(bytes(encode(sse({ type: "done", text: 1 }))))).rejects.toThrow("unexpected shape");
  });
});

describe("HybridRagClient", () => {
  let fake: Fake | undefined;
  afterEach(async () => {
    await fake?.close();
    fake = undefined;
  });

  it("sends the question with the user's token and returns the answer with sources", async () => {
    fake = await startFake(streamAnswer(sse({ type: "token", text: "Full-time " }, DONE)));
    const result = await new HybridRagClient(fake.url, "token-of-hr-user").ask("How much PTO?");
    expect(fake.received).toEqual([
      { method: "POST", path: "/ask", authorization: "Bearer token-of-hr-user", body: '{"question":"How much PTO?"}' },
    ]);
    expect(result).toEqual({
      answer: DONE.text,
      declined: false,
      sources: [{ marker: 1, filename: "employee_handbook.md", page: null, excerpt: "accrue 20 days of paid time off" }],
    });
  });

  it("sends no authorization header without a token", async () => {
    fake = await startFake(streamAnswer(sse(DONE)));
    await new HybridRagClient(fake.url, undefined).ask("q");
    expect(fake.received[0]?.authorization).toBeUndefined();
  });

  it("passes a declined answer on as declined", async () => {
    fake = await startFake(
      streamAnswer(sse({ type: "done", text: "I can't answer that from the documents.", declined: true, citations: [] })),
    );
    const result = await new HybridRagClient(fake.url, "t").ask("Who wins the league?");
    expect(result).toEqual({ answer: "I can't answer that from the documents.", declined: true, sources: [] });
  });

  it("explains a rejected token without repeating it", async () => {
    fake = await startFake(json(401, { detail: "Invalid or expired token" }));
    const ask = new HybridRagClient(fake.url, "secret-token-value").ask("q");
    await expect(ask).rejects.toThrow(HybridRagError);
    await expect(ask).rejects.toThrow("HYBRIDRAG_TOKEN");
    await expect(ask).rejects.not.toThrow("secret-token-value");
  });

  it("reports other HTTP errors with HybridRAG's detail", async () => {
    fake = await startFake(json(403, { detail: "You can only add documents to your own department" }));
    await expect(new HybridRagClient(fake.url, "t").ask("q")).rejects.toThrow(
      "HybridRAG answered 403: You can only add documents to your own department",
    );
  });

  it("reports an LLM error sent inside the stream", async () => {
    fake = await startFake(streamAnswer(sse({ type: "error", message: "LLM request failed: connection refused" })));
    await expect(new HybridRagClient(fake.url, "t").ask("q")).rejects.toThrow("LLM request failed");
  });

  it("notices a stream that ends before the answer is complete", async () => {
    fake = await startFake(streamAnswer(sse({ type: "token", text: "Full-time" })));
    await expect(new HybridRagClient(fake.url, "t").ask("q")).rejects.toThrow("closed the stream");
  });

  it("gives up after the timeout", async () => {
    fake = await startFake(() => {}); // never answers
    await expect(new HybridRagClient(fake.url, "t", 200).ask("q")).rejects.toThrow("did not answer within 0.2 s");
  });

  it("says when HybridRAG cannot be reached", async () => {
    fake = await startFake(() => {});
    const { url } = fake;
    await fake.close();
    fake = undefined;
    await expect(new HybridRagClient(url, "t").ask("q")).rejects.toThrow(`Cannot reach HybridRAG at ${url}`);
  });

  it("lists documents with the user's token and checks their shape", async () => {
    const rows = [{ id: "d1", filename: "security_policy.md", department: "security", chunks: 7, created_at: "x" }];
    fake = await startFake(json(200, rows));
    const documents = await new HybridRagClient(fake.url, "token-of-security-user").listDocuments();
    expect(fake.received[0]).toMatchObject({ method: "GET", path: "/documents", authorization: "Bearer token-of-security-user" });
    expect(documents).toEqual([{ id: "d1", filename: "security_policy.md", department: "security", chunks: 7 }]);
    await fake.close();
    fake = await startFake(json(200, [{ filename: 3 }]));
    await expect(new HybridRagClient(fake.url, "t").listDocuments()).rejects.toThrow("unexpected shape");
  });
});
