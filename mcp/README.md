# HybridRAG MCP server

A small [Model Context Protocol](https://modelcontextprotocol.io) server in TypeScript (Node 22+) that lets an MCP client ask HybridRAG questions. It runs on the user's machine, speaks MCP over stdin/stdout, and calls the HybridRAG API with the user's own token.

| Tool | What it does |
|---|---|
| `ask_documents(question)` | Calls `POST /ask`, reads the server-sent events to the end and returns the answer, whether HybridRAG declined, and the numbered sources (file, page, excerpt), as text and as structured content |
| `list_documents()` | Calls `GET /documents`: the documents this user may see, with their department |

Both tools are marked read-only. There is no upload or delete tool on purpose: a client can read the knowledge base, never change it.

## Result

Checked against the real HybridRAG API running locally with `AUTH=supabase`, through the built server and the SDK's stdio client (`npm run ask`). The 7 knowledge-base documents were uploaded by an admin: compensation for HR, the security policy and incident runbook for security, 4 for everyone. The users' tokens were signed locally with a test secret, as in HybridRAG's own tests, not by a live Supabase project. Answers came from Groq `openai/gpt-oss-120b`.

| Through MCP, as | Documents listed | PTO (everyone's document) | Password length (security) | Vesting cliff (HR) |
|---|---|---|---|---|
| HR user | 5: 4 shared + compensation | answered, source `employee_handbook.md` | **declined** | answered, source `compensation_and_benefits.md` |
| Security user | 6: 4 shared + 2 security | answered, source `employee_handbook.md` | answered, source `security_policy.md` | **declined** |
| No token | | tool error: "HybridRAG needs sign-in: set HYBRIDRAG_TOKEN …" | | |

0 sources from another department's documents. The MCP server holds no admin key and only passes the user's token on, so Postgres row-level security in HybridRAG decides what each user sees, exactly as for any other API call. This is 6 questions; the full isolation numbers (99 questions per user) come from HybridRAG's `eval/access_eval.py`.

Tests: 25 (`npm test`), in three files:

- the stream reader: events split across network chunks at 1, 3, 7 and 64 bytes, including inside a multi-byte character (`€`, `Ü`), CRLF line endings, comments and unknown event kinds;
- the API client against a fake HybridRAG: the token is passed on (and none without one), declined answers, 401 without repeating the token, other HTTP errors, LLM errors inside the stream, a stream that ends early, the timeout, an unreachable server;
- the MCP server through an in-memory MCP client, and the built server as a real child process over stdio: exactly two read-only tools, empty, blank, too long (2,001 characters) and non-text questions rejected before HybridRAG is called, unexpected errors shown without internals, and a bad `HYBRIDRAG_URL` refused at start-up without printing the settings.

## Run it

```bash
cd mcp
npm ci
npm test                                     # build, then the 25 tests
HYBRIDRAG_URL=http://localhost:8000 npm run ask -- "How many days of PTO do full-time employees accrue each year?"
HYBRIDRAG_URL=http://localhost:8000 npm run ask -- --list
```

To add it to an MCP client, use the client's usual server entry with the built file:

```json
{
  "mcpServers": {
    "hybridrag": {
      "command": "node",
      "args": ["/path/to/HybridRAG/mcp/dist/index.js"],
      "env": { "HYBRIDRAG_URL": "http://localhost:8000", "HYBRIDRAG_TOKEN": "<the user's access token>" }
    }
  }
}
```

| Setting | Default | |
|---|---|---|
| `HYBRIDRAG_URL` | `http://localhost:8000` | http or https only |
| `HYBRIDRAG_TOKEN` | none | the user's Supabase access token when HybridRAG runs with `AUTH=supabase` |
| `HYBRIDRAG_TIMEOUT_SECONDS` | 120 | per request, at most 600 |

## Design choices

- **The token decides, not the MCP server.** The server is a thin client: it forwards the user's token and never sees other users' data, so there is no second place where access rules could drift from HybridRAG's.
- **Validation at both ends.** zod checks the question (1–2,000 characters after trimming, the API's own limit) before any request, and checks every event and document list HybridRAG sends back before it reaches the client.
- **Readable errors, nothing more.** Known problems (sign-in, timeouts, HybridRAG down, LLM errors) become a tool error with a plain message; anything unexpected is reported generically, so no stack trace or token reaches the client.
- **stdout is for the protocol.** Over stdio every byte on stdout must be MCP, so status messages go to stderr.

## Limitations

- Local only (stdio). It is not a hosted MCP server, and it has no sign-in flow of its own.
- The answer arrives in one piece when HybridRAG has finished, not streamed word by word.
- Supabase access tokens expire (after an hour by default), so `HYBRIDRAG_TOKEN` has to be refreshed by hand.
- Not yet tried against a live Supabase project; the tokens in the check above were signed locally.
