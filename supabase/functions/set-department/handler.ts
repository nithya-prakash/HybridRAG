// Request handling for the set-department Edge Function, kept free of Supabase calls so
// it can be tested without a network. index.ts passes in the real Supabase operations.
//
// HybridRAG reads a user's department and admin role from their app_metadata, which users
// cannot change themselves; only a service-role key can. This function lets an admin set
// it over HTTP without ever handing that key to a browser or script.

export type Caller = { id: string; appMetadata: Record<string, unknown> };

export interface Deps {
  /** The user the access token belongs to, or null if it is invalid, expired or revoked. */
  getCaller(token: string): Promise<Caller | null>;
  /** Sets app_metadata.department (null removes it); false if the user does not exist. */
  setDepartment(userId: string, department: string | null): Promise<boolean>;
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
/** 1-64 characters (HybridRAG's column is varchar(64)), lowercase so "HR" and "hr" can't both exist. */
export const DEPARTMENT = /^[a-z0-9][a-z0-9_-]{0,63}$/;

function json(status: number, body: Record<string, unknown>): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

export async function handle(req: Request, deps: Deps): Promise<Response> {
  if (req.method !== "POST") return json(405, { error: "Use POST" });

  const [scheme, token] = (req.headers.get("Authorization") ?? "").split(" ");
  if (scheme?.toLowerCase() !== "bearer" || !token) {
    return json(401, { error: "Sign in first" });
  }
  let caller: Caller | null;
  try {
    caller = await deps.getCaller(token);
  } catch (err) {
    console.error("token check failed", err);
    return json(502, { error: "Could not check the token" });
  }
  if (!caller) return json(401, { error: "Invalid or expired token" });
  if (caller.appMetadata.role !== "admin") {
    return json(403, { error: "Only admins can change departments" });
  }

  let body: unknown;
  try {
    body = await req.json();
  } catch {
    return json(400, { error: "Body must be JSON" });
  }
  if (typeof body !== "object" || body === null || Array.isArray(body)) {
    return json(400, { error: "Body must be a JSON object" });
  }
  const fields = body as Record<string, unknown>;
  const unknown = Object.keys(fields).filter((k) => k !== "user_id" && k !== "department");
  if (unknown.length) return json(400, { error: `Unknown fields: ${unknown.join(", ")}` });
  const { user_id: userId, department } = fields;
  if (typeof userId !== "string" || !UUID.test(userId)) {
    return json(400, { error: "user_id must be a UUID" });
  }
  if (!("department" in fields)) {
    return json(400, { error: "department is required (null removes it)" });
  }
  if (department !== null && (typeof department !== "string" || !DEPARTMENT.test(department))) {
    return json(400, {
      error: "department must be null or 1-64 characters a-z, 0-9, _ or -, starting with a letter or digit",
    });
  }

  let found: boolean;
  try {
    found = await deps.setDepartment(userId, department);
  } catch (err) {
    console.error("update failed", err);
    return json(502, { error: "Could not update the user" });
  }
  if (!found) return json(404, { error: "No such user" });
  console.log(`admin ${caller.id} set department of ${userId} to ${department}`);
  return json(200, { user_id: userId, department });
}
