#!/usr/bin/env node
// A minimal MCP client for trying the server from a terminal: it starts dist/index.js over stdio,
// lists the tools and asks one question (or, with --list, lists the documents).
// Only the HYBRIDRAG_* settings are passed to the server.
import { fileURLToPath } from "node:url";

import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";

const args = process.argv.slice(2);
const list = args[0] === "--list";
const question = args.join(" ").trim();
if (!list && !question) {
  console.error('usage: npm run ask -- "your question"   or   npm run ask -- --list');
  process.exit(2);
}

const env: Record<string, string> = {};
for (const [key, value] of Object.entries(process.env)) {
  if (key.startsWith("HYBRIDRAG_") && value !== undefined) env[key] = value;
}

const transport = new StdioClientTransport({
  command: process.execPath,
  args: [fileURLToPath(new URL("./index.js", import.meta.url))],
  env,
  stderr: "inherit",
});
const client = new Client({ name: "hybridrag-ask", version: "0.1.0" });
await client.connect(transport);

const { tools } = await client.listTools();
console.error(`tools: ${tools.map((tool) => tool.name).join(", ")}`);
const result = list
  ? await client.callTool({ name: "list_documents", arguments: {} })
  : await client.callTool({ name: "ask_documents", arguments: { question } });
for (const part of result.content as { type: string; text?: string }[]) {
  if (part.type === "text") console.log(part.text);
}
await client.close();
process.exitCode = result.isError ? 1 : 0;
