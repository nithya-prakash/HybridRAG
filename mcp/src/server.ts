// The MCP server: two read-only tools over the HybridRAG API.
// There is no upload or delete tool on purpose: a client can read the knowledge base, never change it.
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { z } from "zod";

import { type AnswerResult, type DocumentInfo, HybridRagClient, HybridRagError } from "./hybridrag.js";

export const MAX_QUESTION_LENGTH = 2000; // the same limit as HybridRAG's /ask

const SourceShape = z.object({
  marker: z.number().int(),
  filename: z.string(),
  page: z.number().int().nullable(),
  excerpt: z.string(),
});

export function createServer(client: Pick<HybridRagClient, "ask" | "listDocuments">): McpServer {
  const server = new McpServer({ name: "hybridrag", version: "0.1.0" });

  server.registerTool(
    "ask_documents",
    {
      title: "Ask the documents",
      description:
        "Answer a question from the documents this user may see in HybridRAG, with numbered sources. " +
        "If no passage supports an answer, HybridRAG declines instead of guessing.",
      inputSchema: {
        question: z.string().trim().min(1, "Ask a question").max(MAX_QUESTION_LENGTH).describe("The question"),
      },
      outputSchema: { answer: z.string(), declined: z.boolean(), sources: z.array(SourceShape) },
      annotations: { readOnlyHint: true, idempotentHint: true, openWorldHint: false },
    },
    async ({ question }) => {
      try {
        const result = await client.ask(question);
        return { content: [{ type: "text", text: formatAnswer(result) }], structuredContent: { ...result } };
      } catch (error) {
        return failure(error);
      }
    },
  );

  server.registerTool(
    "list_documents",
    {
      title: "List documents",
      description: "The documents in HybridRAG that this user may see, with their department.",
      outputSchema: {
        documents: z.array(
          z.object({ id: z.string(), filename: z.string(), department: z.string().nullable(), chunks: z.number().int() }),
        ),
      },
      annotations: { readOnlyHint: true, idempotentHint: true, openWorldHint: false },
    },
    async () => {
      try {
        const documents = await client.listDocuments();
        return { content: [{ type: "text", text: formatDocuments(documents) }], structuredContent: { documents } };
      } catch (error) {
        return failure(error);
      }
    },
  );

  return server;
}

export function formatAnswer({ answer, declined, sources }: AnswerResult): string {
  if (declined) return `HybridRAG declined: ${answer}`;
  if (sources.length === 0) return answer;
  const lines = sources.map(
    (s) =>
      `[${s.marker}] ${s.filename}${s.page === null ? "" : `, page ${s.page}`}: "${s.excerpt.replace(/\s+/g, " ").trim()}"`,
  );
  return `${answer}\n\nSources:\n${lines.join("\n")}`;
}

export function formatDocuments(documents: DocumentInfo[]): string {
  if (documents.length === 0) return "No documents that you may see.";
  return documents.map((d) => `${d.filename} (${d.department ?? "everyone"}, ${d.chunks} chunks)`).join("\n");
}

// Known problems become a readable tool error; anything else stays generic so no internals leak.
function failure(error: unknown) {
  const message = error instanceof HybridRagError ? error.message : "Unexpected error in the HybridRAG MCP server";
  return { content: [{ type: "text" as const, text: message }], isError: true };
}
