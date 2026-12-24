// End to end: the built server as a real child process, spoken to over stdio by the SDK's client,
// in front of a fake HybridRAG. Run `npm run build` first (`npm test` does).
import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { afterEach, beforeAll, describe, expect, it } from "vitest";

import { DONE, type Fake, sse, startFake, streamAnswer } from "./fake-hybridrag.js";

const SERVER = fileURLToPath(new URL("../dist/index.js", import.meta.url));

describe("server over stdio", () => {
  let fake: Fake | undefined;
  beforeAll(() => {
    if (!existsSync(SERVER)) throw new Error("dist/index.js is missing: run npm run build");
  });
  afterEach(async () => {
    await fake?.close();
    fake = undefined;
  });

  it("answers a question from a real MCP client, sending the configured token", async () => {
    fake = await startFake(streamAnswer(sse({ type: "token", text: "Full-time " }, DONE)));
    const transport = new StdioClientTransport({
      command: process.execPath,
      args: [SERVER],
      env: { HYBRIDRAG_URL: fake.url, HYBRIDRAG_TOKEN: "token-of-hr-user" },
      stderr: "pipe",
    });
    const client = new Client({ name: "stdio-test", version: "0.0.0" });
    await client.connect(transport);
    try {
      const result = await client.callTool({ name: "ask_documents", arguments: { question: "How much PTO?" } });
      expect(result.isError).toBeFalsy();
      expect(result.structuredContent).toMatchObject({ declined: false, sources: [{ filename: "employee_handbook.md" }] });
      expect(fake.received[0]?.authorization).toBe("Bearer token-of-hr-user");
    } finally {
      await client.close();
    }
  });

  it("refuses to start with a bad URL, without printing the settings", () => {
    const run = spawnSync(process.execPath, [SERVER], {
      env: { PATH: process.env.PATH, HYBRIDRAG_URL: "file:///etc/passwd", HYBRIDRAG_TOKEN: "secret-token-value" },
      input: "",
      encoding: "utf8",
    });
    expect(run.status).toBe(1);
    expect(run.stderr).toContain("invalid settings: HYBRIDRAG_URL");
    expect(run.stderr).not.toContain("secret-token-value");
    expect(run.stdout).toBe("");
  });
});
