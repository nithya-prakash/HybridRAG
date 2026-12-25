import { assertEquals } from "@std/assert";
import { type Caller, type Deps, handle } from "./handler.ts";

const ADMIN: Caller = { id: "a0000000-0000-4000-8000-000000000001", appMetadata: { role: "admin" } };
const USER: Caller = { id: "b0000000-0000-4000-8000-000000000002", appMetadata: { department: "hr" } };
const TARGET = "c0000000-0000-4000-8000-000000000003";

/** Fake Supabase: tokens "admin" and "user" are valid, every other token is not. */
function fake(opts: { userExists?: boolean; failUpdate?: boolean; failAuth?: boolean } = {}) {
  const updates: Array<[string, string | null]> = [];
  const deps: Deps = {
    getCaller(token) {
      if (opts.failAuth) return Promise.reject(new Error("auth down"));
      return Promise.resolve(token === "admin" ? ADMIN : token === "user" ? USER : null);
    },
    setDepartment(userId, department) {
      if (opts.failUpdate) return Promise.reject(new Error("db down"));
      updates.push([userId, department]);
      return Promise.resolve(opts.userExists ?? true);
    },
  };
  return { deps, updates };
}

function request(body: unknown, token: string | null = "admin", method = "POST"): Request {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (token !== null) headers.Authorization = `Bearer ${token}`;
  const init: RequestInit = { method, headers };
  if (method === "POST") init.body = typeof body === "string" ? body : JSON.stringify(body);
  return new Request("http://localhost/set-department", init);
}

async function call(req: Request, deps: Deps): Promise<[number, Record<string, unknown>]> {
  const res = await handle(req, deps);
  return [res.status, await res.json()];
}

Deno.test("an admin sets a department", async () => {
  const { deps, updates } = fake();
  const [status, body] = await call(request({ user_id: TARGET, department: "security" }), deps);
  assertEquals(status, 200);
  assertEquals(body, { user_id: TARGET, department: "security" });
  assertEquals(updates, [[TARGET, "security"]]);
});

Deno.test("null removes the department", async () => {
  const { deps, updates } = fake();
  const [status] = await call(request({ user_id: TARGET, department: null }), deps);
  assertEquals(status, 200);
  assertEquals(updates, [[TARGET, null]]);
});

Deno.test("sign-in is required, and only admins may change departments", async () => {
  for (const [token, expected] of [[null, 401], ["", 401], ["expired", 401], ["user", 403]] as const) {
    const { deps, updates } = fake();
    const [status] = await call(request({ user_id: TARGET, department: "hr" }, token), deps);
    assertEquals(status, expected, `token ${token}`);
    assertEquals(updates, [], "nothing may be updated");
  }
});

Deno.test("a role in the body cannot be smuggled in", async () => {
  const { deps, updates } = fake();
  const [status, body] = await call(request({ user_id: TARGET, department: "hr", role: "admin" }), deps);
  assertEquals(status, 400);
  assertEquals(body.error, "Unknown fields: role");
  assertEquals(updates, []);
});

Deno.test("bad input is refused before anything changes", async () => {
  const cases: unknown[] = [
    "not json",
    [TARGET],
    { department: "hr" },
    { user_id: "123", department: "hr" },
    { user_id: TARGET },
    { user_id: TARGET, department: "" },
    { user_id: TARGET, department: "HR" },
    { user_id: TARGET, department: "-hr" },
    { user_id: TARGET, department: "a".repeat(65) },
    { user_id: TARGET, department: 7 },
  ];
  for (const body of cases) {
    const { deps, updates } = fake();
    const [status] = await call(request(body), deps);
    assertEquals(status, 400, JSON.stringify(body));
    assertEquals(updates, []);
  }
  const { deps } = fake();
  assertEquals((await call(request({ user_id: TARGET, department: "a".repeat(64) }), deps))[0], 200);
});

Deno.test("unknown user, other methods and failures", async () => {
  assertEquals(
    (await call(request({ user_id: TARGET, department: "hr" }), fake({ userExists: false }).deps))[0],
    404,
  );
  assertEquals((await handle(request(null, "admin", "GET"), fake().deps)).status, 405);
  assertEquals(
    (await call(request({ user_id: TARGET, department: "hr" }), fake({ failUpdate: true }).deps))[0],
    502,
  );
  assertEquals(
    (await call(request({ user_id: TARGET, department: "hr" }), fake({ failAuth: true }).deps))[0],
    502,
  );
});
