import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { InMemoryTransport } from "@modelcontextprotocol/sdk/inMemory.js";
import { describe, expect, it, vi } from "vitest";

import { type AnswerResult, type DocumentInfo, HybridRagError } from "../src/hybridrag.js";
import { createServer, MAX_QUESTION_LENGTH } from "../src/server.js";

const ANSWER: AnswerResult = {
  answer: "Full-time employees accrue 20 days of PTO per year [1].",
  declined: false,
  sources: [{ marker: 1, filename: "employee_handbook.md", page: 3, excerpt: "accrue 20\n  days" }],
};

function fakeClient(overrides: Partial<{ ask: (q: string) => Promise<AnswerResult>; listDocuments: () => Promise<DocumentInfo[]> }> = {}) {
  return {
    ask: vi.fn(overrides.ask ?? (async () => ANSWER)),
    listDocuments: vi.fn(overrides.listDocuments ?? (async () => [])),
  };
}

async function connect(client: ReturnType<typeof fakeClient>): Promise<Client> {
  const [serverSide, clientSide] = InMemoryTransport.createLinkedPair();
  const mcp = new Client({ name: "test", version: "0.0.0" });
  await Promise.all([createServer(client).connect(serverSide), mcp.connect(clientSide)]);
  return mcp;
}

function text(result: Awaited<ReturnType<Client["callTool"]>>): string {
  return (result.content as { type: string; text: string }[]).map((part) => part.text).join("\n");
}

describe("MCP server", () => {
  it("offers exactly two read-only tools and nothing that changes documents", async () => {
    const mcp = await connect(fakeClient());
    const { tools } = await mcp.listTools();
    expect(tools.map((tool) => tool.name).sort()).toEqual(["ask_documents", "list_documents"]);
    for (const tool of tools) expect(tool.annotations?.readOnlyHint).toBe(true);
    const ask = tools.find((tool) => tool.name === "ask_documents");
    expect(ask?.inputSchema.required).toEqual(["question"]);
  });

  it("answers with numbered sources, as text and as structured content", async () => {
    const client = fakeClient();
    const result = await (await connect(client)).callTool({ name: "ask_documents", arguments: { question: "  How much PTO?  " } });
    expect(client.ask).toHaveBeenCalledWith("How much PTO?");
    expect(result.isError).toBeFalsy();
    expect(text(result)).toBe(`${ANSWER.answer}\n\nSources:\n[1] employee_handbook.md, page 3: "accrue 20 days"`);
    expect(result.structuredContent).toEqual(ANSWER);
  });

  it("says plainly when HybridRAG declined", async () => {
    const client = fakeClient({ ask: async () => ({ answer: "Not in the documents.", declined: true, sources: [] }) });
    const result = await (await connect(client)).callTool({ name: "ask_documents", arguments: { question: "q" } });
    expect(text(result)).toBe("HybridRAG declined: Not in the documents.");
  });

  it.each([
    ["an empty question", ""],
    ["only spaces", "   "],
    ["a question over the limit", "x".repeat(MAX_QUESTION_LENGTH + 1)],
    ["a number", 42],
  ])("rejects %s before calling HybridRAG", async (_case, question) => {
    const client = fakeClient();
    const result = await (await connect(client)).callTool({ name: "ask_documents", arguments: { question } });
    expect(result.isError).toBe(true);
    expect(text(result)).toContain("Input validation error");
    expect(client.ask).not.toHaveBeenCalled();
  });

  it("accepts a question exactly at the limit", async () => {
    const client = fakeClient();
    const question = "x".repeat(MAX_QUESTION_LENGTH);
    const result = await (await connect(client)).callTool({ name: "ask_documents", arguments: { question } });
    expect(result.isError).toBeFalsy();
    expect(client.ask).toHaveBeenCalledWith(question);
  });

  it("turns HybridRAG problems into a readable tool error, and hides anything else", async () => {
    const known = fakeClient({ ask: async () => Promise.reject(new HybridRagError("HybridRAG needs sign-in")) });
    const first = await (await connect(known)).callTool({ name: "ask_documents", arguments: { question: "q" } });
    expect(first.isError).toBe(true);
    expect(text(first)).toBe("HybridRAG needs sign-in");

    const unknown = fakeClient({ ask: async () => Promise.reject(new Error("at /srv/app/internal.ts:12 password=x")) });
    const second = await (await connect(unknown)).callTool({ name: "ask_documents", arguments: { question: "q" } });
    expect(second.isError).toBe(true);
    expect(text(second)).toBe("Unexpected error in the HybridRAG MCP server");
  });

  it("lists the documents this user may see", async () => {
    const documents = [
      { id: "1", filename: "compensation_and_benefits.md", department: "hr", chunks: 9 },
      { id: "2", filename: "employee_handbook.md", department: null, chunks: 12 },
    ];
    const result = await (await connect(fakeClient({ listDocuments: async () => documents }))).callTool({
      name: "list_documents",
      arguments: {},
    });
    expect(text(result)).toBe("compensation_and_benefits.md (hr, 9 chunks)\nemployee_handbook.md (everyone, 12 chunks)");
    expect(result.structuredContent).toEqual({ documents });
  });
});
