// A small client for the HybridRAG API: POST /ask (an event stream) and GET /documents.
// It sends the user's own token and nothing else, so HybridRAG's row-level security
// decides what this user may see, exactly as for any other API call.
import { z } from "zod";

const Citation = z.object({
  marker: z.number().int(),
  filename: z.string(),
  page_number: z.number().int().nullable(),
  excerpt: z.string(),
});

const StreamEvent = z.discriminatedUnion("type", [
  z.object({ type: z.literal("token"), text: z.string() }),
  z.object({ type: z.literal("done"), text: z.string(), declined: z.boolean(), citations: z.array(Citation) }),
  z.object({ type: z.literal("error"), message: z.string() }),
]);
export type StreamEvent = z.infer<typeof StreamEvent>;

const DocumentRow = z.object({
  id: z.string(),
  filename: z.string(),
  department: z.string().nullable(),
  chunks: z.number().int(),
});

export interface Source {
  marker: number;
  filename: string;
  page: number | null;
  excerpt: string;
}

export interface AnswerResult {
  answer: string;
  declined: boolean;
  sources: Source[];
}

export type DocumentInfo = z.infer<typeof DocumentRow>;

/** A problem the MCP client should see as a plain message (no stack trace, no token). */
export class HybridRagError extends Error {}

/** Server-sent events from a response body, one parsed JSON payload per event.
 * Copes with events split across network chunks and several events in one chunk. */
export async function* readEvents(body: AsyncIterable<Uint8Array>): AsyncGenerator<StreamEvent> {
  const decoder = new TextDecoder();
  let buffer = "";
  for await (const chunk of body) {
    buffer = (buffer + decoder.decode(chunk, { stream: true })).replace(/\r\n/g, "\n");
    let end: number;
    while ((end = buffer.indexOf("\n\n")) >= 0) {
      const event = parseEvent(buffer.slice(0, end));
      buffer = buffer.slice(end + 2);
      if (event) yield event;
    }
  }
  const last = parseEvent(buffer + decoder.decode());
  if (last) yield last;
}

function parseEvent(block: string): StreamEvent | undefined {
  const data = block
    .split("\n")
    .filter((line) => line.startsWith("data:"))
    .map((line) => line.slice(5).replace(/^ /, ""))
    .join("\n");
  if (!data) return undefined;
  let payload: unknown;
  try {
    payload = JSON.parse(data);
  } catch {
    throw new HybridRagError("HybridRAG sent an event that is not JSON");
  }
  const parsed = StreamEvent.safeParse(payload);
  if (parsed.success) return parsed.data;
  if (typeof payload === "object" && payload !== null && "type" in payload) {
    const type = (payload as { type: unknown }).type;
    if (type !== "token" && type !== "done" && type !== "error") return undefined; // newer event kinds: skip
  }
  throw new HybridRagError("HybridRAG sent an event in an unexpected shape");
}

export class HybridRagClient {
  constructor(
    private readonly baseUrl: string,
    private readonly token: string | undefined,
    private readonly timeoutMs = 120_000,
  ) {}

  async ask(question: string): Promise<AnswerResult> {
    const response = await this.request("/ask", {
      method: "POST",
      headers: { "content-type": "application/json", accept: "text/event-stream" },
      body: JSON.stringify({ question }),
    });
    if (!response.body) throw new HybridRagError("HybridRAG sent an empty answer");
    try {
      for await (const event of readEvents(response.body)) {
        if (event.type === "error") throw new HybridRagError(event.message);
        if (event.type === "done") {
          return {
            answer: event.text,
            declined: event.declined,
            sources: event.citations.map((c) => ({
              marker: c.marker,
              filename: c.filename,
              page: c.page_number,
              excerpt: c.excerpt,
            })),
          };
        }
      }
    } catch (error) {
      if (error instanceof HybridRagError) throw error;
      throw this.networkError(error);
    }
    throw new HybridRagError("HybridRAG closed the stream before the answer was complete");
  }

  async listDocuments(): Promise<DocumentInfo[]> {
    const response = await this.request("/documents", { headers: { accept: "application/json" } });
    const parsed = z.array(DocumentRow).safeParse(await response.json());
    if (!parsed.success) throw new HybridRagError("HybridRAG sent a document list in an unexpected shape");
    return parsed.data;
  }

  private async request(path: string, init: RequestInit): Promise<Response> {
    const headers = new Headers(init.headers);
    if (this.token) headers.set("authorization", `Bearer ${this.token}`);
    let response: Response;
    try {
      response = await fetch(new URL(path, this.baseUrl), {
        ...init,
        headers,
        signal: AbortSignal.timeout(this.timeoutMs),
      });
    } catch (error) {
      throw this.networkError(error);
    }
    if (response.status === 401) {
      throw new HybridRagError("HybridRAG needs sign-in: set HYBRIDRAG_TOKEN to a valid, unexpired access token");
    }
    if (!response.ok) {
      throw new HybridRagError(`HybridRAG answered ${response.status}: ${await errorDetail(response)}`);
    }
    return response;
  }

  private networkError(error: unknown): HybridRagError {
    if (error instanceof DOMException && error.name === "TimeoutError") {
      return new HybridRagError(`HybridRAG did not answer within ${this.timeoutMs / 1000} s`);
    }
    return new HybridRagError(`Cannot reach HybridRAG at ${this.baseUrl}`);
  }
}

async function errorDetail(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown };
    if (typeof body.detail === "string") return body.detail;
  } catch {
    // not JSON: fall through to the status text
  }
  return response.statusText || "request failed";
}
