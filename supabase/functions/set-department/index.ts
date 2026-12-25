// POST /functions/v1/set-department  {"user_id": "<uuid>", "department": "hr" | null}
// Authorization: Bearer <an admin's access token>
import { createClient } from "@supabase/supabase-js";
import { handle } from "./handler.ts";

const url = Deno.env.get("SUPABASE_URL");
const serviceRoleKey = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
if (!url || !serviceRoleKey) throw new Error("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set");

// The service-role key may change app_metadata. Supabase gives it to the function as an
// environment variable; it is never sent to the caller.
const admin = createClient(url, serviceRoleKey, {
  auth: { persistSession: false, autoRefreshToken: false },
});

Deno.serve((req) =>
  handle(req, {
    async getCaller(token) {
      // Asks Supabase Auth, so a deleted user or a revoked session is refused too.
      const { data, error } = await admin.auth.getUser(token);
      if (error || !data.user) return null;
      return { id: data.user.id, appMetadata: data.user.app_metadata ?? {} };
    },
    async setDepartment(userId, department) {
      // Auth merges app_metadata, so the role and other keys stay; null deletes the key.
      const { data, error } = await admin.auth.admin.updateUserById(userId, {
        app_metadata: { department },
      });
      if (error?.status === 404) return false;
      if (error) throw error;
      return Boolean(data.user);
    },
  })
);
