#!/usr/bin/env node
// Starts the MCP server on stdin/stdout. stdout carries the protocol, so nothing else may print there:
// messages for people go to stderr.
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { z } from "zod";

import { HybridRagClient } from "./hybridrag.js";
import { createServer } from "./server.js";

const Env = z.object({
  HYBRIDRAG_URL: z.url({ protocol: /^https?$/ }).default("http://localhost:8000"),
  HYBRIDRAG_TOKEN: z.string().min(1).optional(), // the user's own access token when HybridRAG runs with AUTH=supabase
  HYBRIDRAG_TIMEOUT_SECONDS: z.coerce.number().positive().max(600).default(120),
});

const env = Env.safeParse(process.env);
if (!env.success) {
  const fields = env.error.issues.map((issue) => issue.path.join(".")).join(", ");
  console.error(`hybridrag-mcp: invalid settings: ${fields}`);
  process.exit(1);
}

const { HYBRIDRAG_URL, HYBRIDRAG_TOKEN, HYBRIDRAG_TIMEOUT_SECONDS } = env.data;
const client = new HybridRagClient(HYBRIDRAG_URL, HYBRIDRAG_TOKEN, HYBRIDRAG_TIMEOUT_SECONDS * 1000);
await createServer(client).connect(new StdioServerTransport());
console.error(`hybridrag-mcp: ready, using ${HYBRIDRAG_URL}${HYBRIDRAG_TOKEN ? " with a token" : ""}`);
