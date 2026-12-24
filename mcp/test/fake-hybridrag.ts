// A stand-in for the HybridRAG API: each test says how it answers and reads back what it was sent.
import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import type { AddressInfo } from "node:net";

export interface Received {
  method: string | undefined;
  path: string | undefined;
  authorization: string | undefined;
  body: string;
}

export type Handler = (request: IncomingMessage, response: ServerResponse) => void;

export interface Fake {
  url: string;
  received: Received[];
  close(): Promise<void>;
}

export async function startFake(handler: Handler): Promise<Fake> {
  const received: Received[] = [];
  const server: Server = createServer((request, response) => {
    let body = "";
    request.on("data", (chunk: Buffer) => (body += chunk.toString("utf8")));
    request.on("end", () => {
      received.push({
        method: request.method,
        path: request.url,
        authorization: request.headers.authorization,
        body,
      });
      handler(request, response);
    });
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address() as AddressInfo;
  return {
    url: `http://127.0.0.1:${port}`,
    received,
    close: () =>
      new Promise<void>((resolve) => {
        server.closeAllConnections();
        server.close(() => resolve());
      }),
  };
}

/** Server-sent events in the format HybridRAG's /ask sends them. */
export function sse(...payloads: object[]): string {
  return payloads.map((payload) => `data: ${JSON.stringify(payload)}\n\n`).join("");
}

export function streamAnswer(text: string): Handler {
  return (_request, response) => {
    response.writeHead(200, { "content-type": "text/event-stream" });
    response.end(text);
  };
}

export function json(status: number, body: unknown): Handler {
  return (_request, response) => {
    response.writeHead(status, { "content-type": "application/json" });
    response.end(JSON.stringify(body));
  };
}

export const DONE = {
  type: "done",
  text: "Full-time employees accrue 20 days of PTO per year [1].",
  declined: false,
  citations: [
    { marker: 1, filename: "employee_handbook.md", page_number: null, excerpt: "accrue 20 days of paid time off" },
  ],
};
