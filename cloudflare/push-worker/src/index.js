/**
 * Radar Web Push subscription registry.
 * D1 stores endpoint, encryption keys and per-device artist preferences.
 * The VAPID private key never enters this Worker: delivery is performed by
 * the trusted GitHub Actions crawler using pywebpush.
 */
const JSON_HEADERS = { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" };
function json(data, status = 200) { return new Response(JSON.stringify(data), { status, headers: JSON_HEADERS }); }
function cors(request, env) {
  const origin = request.headers.get("Origin") || "";
  const allowed = (env.ALLOWED_ORIGINS || "https://postalgd.github.io").split(",").map(x => x.trim());
  if (!allowed.includes(origin)) return null;
  return { "access-control-allow-origin": origin, "access-control-allow-methods": "GET,POST,DELETE,OPTIONS", "access-control-allow-headers": "content-type,authorization", "access-control-max-age": "86400", "vary": "Origin" };
}
function withCors(response, headers) {
  if (!headers) return new Response("Origin not allowed", { status: 403 });
  const merged = new Headers(response.headers);
  for (const [key, value] of Object.entries(headers)) merged.set(key, value);
  return new Response(response.body, { status: response.status, headers: merged });
}
async function digest(value) {
  const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(value));
  return [...new Uint8Array(bytes)].map(x => x.toString(16).padStart(2, "0")).join("");
}
function validSubscription(value) {
  return value && typeof value.endpoint === "string" && value.endpoint.startsWith("https://")
    && value.keys && typeof value.keys.p256dh === "string" && typeof value.keys.auth === "string";
}
function authorized(request, env) {
  const token = env.RADAR_PUSH_API_TOKEN;
  return Boolean(token && request.headers.get("Authorization") === `Bearer ${token}`);
}
export default {
  async fetch(request, env) {
    const headers = cors(request, env);
    if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: headers || {} });
    const url = new URL(request.url);
    if (url.pathname === "/health" && request.method === "GET") return withCors(json({ ok: true, service: "radar-push" }), headers);
    if (url.pathname === "/api/subscribe" && request.method === "POST") {
      if (!headers) return json({ error: "Origin not allowed" }, 403);
      let body;
      try { body = await request.json(); } catch { return withCors(json({ error: "Invalid JSON" }, 400), headers); }
      const sub = body.subscription;
      if (!validSubscription(sub)) return withCors(json({ error: "Invalid Web Push subscription" }, 400), headers);
      const mode = body.mode === "all" ? "all" : "favorites";
      const bandIds = Array.isArray(body.band_ids) ? [...new Set(body.band_ids.filter(x => typeof x === "string" && x.length <= 128))].slice(0, 500) : [];
      const endpointHash = await digest(sub.endpoint);
      await env.DB.prepare("INSERT INTO subscriptions (endpoint_hash, endpoint, p256dh, auth, mode, band_ids, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, datetime('now'), datetime('now')) ON CONFLICT(endpoint_hash) DO UPDATE SET endpoint=excluded.endpoint, p256dh=excluded.p256dh, auth=excluded.auth, mode=excluded.mode, band_ids=excluded.band_ids, updated_at=datetime('now')")
        .bind(endpointHash, sub.endpoint, sub.keys.p256dh, sub.keys.auth, mode, JSON.stringify(bandIds)).run();
      return withCors(json({ ok: true }), headers);
    }
    if (url.pathname === "/api/unsubscribe" && request.method === "POST") {
      if (!headers) return json({ error: "Origin not allowed" }, 403);
      let body;
      try { body = await request.json(); } catch { return withCors(json({ error: "Invalid JSON" }, 400), headers); }
      if (typeof body.endpoint !== "string" || !body.endpoint.startsWith("https://")) return withCors(json({ error: "Invalid endpoint" }, 400), headers);
      await env.DB.prepare("DELETE FROM subscriptions WHERE endpoint_hash = ?").bind(await digest(body.endpoint)).run();
      return withCors(json({ ok: true }), headers);
    }
    if (url.pathname === "/api/subscriptions" && request.method === "GET") {
      if (!authorized(request, env)) return json({ error: "Unauthorized" }, 401);
      const result = await env.DB.prepare("SELECT endpoint_hash, endpoint, p256dh, auth, mode, band_ids FROM subscriptions").all();
      return json({ subscriptions: result.results || [] });
    }
    if (url.pathname.startsWith("/api/subscriptions/") && request.method === "DELETE") {
      if (!authorized(request, env)) return json({ error: "Unauthorized" }, 401);
      const hash = url.pathname.split("/").pop();
      if (!/^[a-f0-9]{64}$/.test(hash)) return json({ error: "Invalid subscription id" }, 400);
      await env.DB.prepare("DELETE FROM subscriptions WHERE endpoint_hash = ?").bind(hash).run();
      return json({ ok: true });
    }
    return withCors(json({ error: "Not found" }, 404), headers);
  }
};
