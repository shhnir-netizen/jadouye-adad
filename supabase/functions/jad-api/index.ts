const allowedOrigins = (Deno.env.get("ALLOWED_ORIGINS") || "").split(",").map((s) => s.trim()).filter(Boolean);
const supabaseUrl = Deno.env.get("SUPABASE_URL")!;
const serviceKey = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!;
const publicKey = Deno.env.get("PUBLIC_API_KEY") || Deno.env.get("SUPABASE_ANON_KEY") || "";
async function dbRequest(path: string, body: unknown, prefer = "") {
  try {
    const headers: Record<string, string> = {
      "apikey": serviceKey,
      "Authorization": `Bearer ${serviceKey}`,
      "Content-Type": "application/json",
    };
    if (prefer) headers.Prefer = prefer;
    const result = await fetch(`${supabaseUrl}/rest/v1/${path}`, {
      method: "POST", headers, body: JSON.stringify(body),
    });
    let data: unknown = null;
    try { data = await result.json(); } catch { /* Empty responses are expected. */ }
    return { data, error: result.ok ? null : data || {} };
  } catch {
    return { data: null, error: {} };
  }
}
const uuidRe = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

function response(body: unknown, status: number, origin: string | null) {
  const headers = new Headers({ "Content-Type": "application/json", "Cache-Control": "no-store", "Vary": "Origin" });
  if (origin && allowedOrigins.includes(origin)) {
    headers.set("Access-Control-Allow-Origin", origin);
    headers.set("Access-Control-Allow-Headers", "authorization, apikey, content-type, x-client-info");
    headers.set("Access-Control-Allow-Methods", "POST, OPTIONS");
  }
  return new Response(status === 204 ? null : JSON.stringify(body), { status, headers });
}

Deno.serve(async (req) => {
  const origin = req.headers.get("origin");
  if (!origin || !allowedOrigins.includes(origin)) return response({ error: "origin_not_allowed" }, 403, origin);
  if (req.method === "OPTIONS") return response({}, 204, origin);
  if (req.method !== "POST") return response({ error: "method_not_allowed" }, 405, origin);
  if (!publicKey || req.headers.get("apikey") !== publicKey) return response({ error: "invalid_client" }, 401, origin);

  const forwarded = req.headers.get("cf-connecting-ip") || req.headers.get("x-forwarded-for")?.split(",")[0]?.trim();
  if (!forwarded) return response({ error: "client_ip_unavailable" }, 429, origin);
  const hmacSecret = Deno.env.get("RATE_LIMIT_HMAC_SECRET") || "";
  if (hmacSecret.length < 32) return response({ error: "server_not_configured" }, 503, origin);
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(hmacSecret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const digest = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(forwarded));
  const ipHash = [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
  const { data: allowed, error: rateError } = await dbRequest("rpc/jad_take_rate_limit", { p_ip_hash: ipHash, p_max_requests: 120, p_window_seconds: 60 });
  if (rateError) return response({ error: "rate_limiter_unavailable" }, 503, origin);
  if (!allowed) return response({ error: "rate_limited" }, 429, origin);

  const length = Number(req.headers.get("content-length") || "0");
  if (length > 16000) return response({ error: "payload_too_large" }, 413, origin);
  let body: Record<string, unknown>;
  try {
    const raw = await req.text();
    if (raw.length > 16000) return response({ error: "payload_too_large" }, 413, origin);
    body = JSON.parse(raw);
  } catch { return response({ error: "invalid_json" }, 400, origin); }
  if (!body || typeof body !== "object" || Array.isArray(body)) return response({ error: "invalid_payload" }, 400, origin);

  if (body.action === "profile") {
    const p = body.profile as Record<string, unknown> | null;
    if (!p || typeof p !== "object" || !uuidRe.test(String(p.id || ""))) return response({ error: "invalid_profile" }, 400, origin);
    const fields = ["full_name", "school", "class_name", "teacher"] as const;
    const limits = [160, 200, 80, 160];
    for (let i = 0; i < fields.length; i++) {
      const v = p[fields[i]];
      if (typeof v !== "string" || v.trim().length < (fields[i] === "full_name" ? 2 : 1) || v.trim().length > limits[i]) return response({ error: "invalid_profile_field", field: fields[i] }, 400, origin);
    }
    const device = p.device_info && typeof p.device_info === "object" ? p.device_info : {};
    const { error } = await dbRequest("students", {
      id: p.id, full_name: (p.full_name as string).trim(), school: (p.school as string).trim(),
      class_name: (p.class_name as string).trim(), teacher: (p.teacher as string).trim(), device_info: device
    });
    if ((error as { code?: string } | null)?.code === "23505") return response({ ok: true, existing: true }, 200, origin);
    if (error) return response({ error: "profile_write_failed" }, 500, origin);
    return response({ ok: true }, 200, origin);
  }

  if (body.action === "event") {
    const e = body.event as Record<string, unknown> | null;
    const types = ["session_start", "session_end", "heartbeat", "game_start", "game_end", "wrong_answer"];
    if (!e || typeof e !== "object" || !uuidRe.test(String(e.client_event_id || "")) || !uuidRe.test(String(e.student_id || "")) || !uuidRe.test(String(e.session_id || ""))) return response({ error: "invalid_event" }, 400, origin);
    if (!types.includes(String(e.event_type))) return response({ error: "invalid_event_type" }, 400, origin);
    if (e.game_id != null && !uuidRe.test(String(e.game_id))) return response({ error: "invalid_game_id" }, 400, origin);
    if (e.operation != null && !["multiply", "divide"].includes(String(e.operation))) return response({ error: "invalid_operation" }, 400, origin);
    // Permit queued offline events for up to 30 days, while bounding clock skew into the future.
    if (typeof e.occurred_at !== "string" || !Number.isFinite(Date.parse(e.occurred_at))) return response({ error: "invalid_timestamp" }, 400, origin);
    const age = Date.now() - Date.parse(e.occurred_at);
    if (age > 30 * 86400000 || age < -86400000) return response({ error: "invalid_timestamp" }, 400, origin);
    const details = e.details && typeof e.details === "object" ? e.details : {};
    if (JSON.stringify(details).length > 10000) return response({ error: "details_too_large" }, 413, origin);
    const row = { client_event_id: e.client_event_id, student_id: e.student_id, session_id: e.session_id, game_id: e.game_id || null, event_type: e.event_type, game_name: typeof e.game_name === "string" ? e.game_name.slice(0, 160) : null, operation: e.operation || null, occurred_at: e.occurred_at, details };
    const { error } = await dbRequest("activity_events?on_conflict=client_event_id", row, "resolution=ignore-duplicates");
    if (error) return response({ error: "event_write_failed" }, 500, origin);
    return response({ ok: true }, 200, origin);
  }
  return response({ error: "unknown_action" }, 400, origin);
});
