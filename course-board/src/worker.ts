export interface Env {
  COURSE_PLANS_KV: KVNamespace;
  ASSETS: Fetcher;
  COURSE_STORE_API_TOKEN?: string;
  KAKAO_REST_API_KEY?: string;
  KAKAO_JS_KEY?: string;
}

type JsonObject = Record<string, unknown>;
type Point = { lat: number; lng: number; name?: string };

const courseCodePattern = /^[a-zA-Z0-9_-]{4,64}$/;
const noStore = "no-store, no-cache, must-revalidate";
const corsHeaders = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
  "Access-Control-Allow-Headers": "Authorization, Content-Type",
};

function json(body: unknown, status = 200, cacheControl = noStore): Response {
  return Response.json(body, {
    status,
    headers: { ...corsHeaders, "Cache-Control": cacheControl },
  });
}

function isObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function containsForbiddenPayload(value: unknown): boolean {
  if (Array.isArray(value)) return value.some(containsForbiddenPayload);
  return isObject(value) && Object.entries(value).some(([key, nested]) =>
    key === "polyline" || key === "landingUrl" || key === "route" || containsForbiddenPayload(nested),
  );
}

function boardUrl(value: unknown, request: Request, code: string): string {
  if (typeof value === "string" && value) {
    try {
      const url = new URL(value);
      if (
        ["http:", "https:"].includes(url.protocol) &&
        !["localhost", "127.0.0.1", "[::1]", "0.0.0.0"].includes(url.hostname) &&
        !url.hostname.endsWith(".localhost")
      ) return value;
    } catch {}
  }
  return `${new URL(request.url).origin}/c/${code}`;
}

async function storePlan(request: Request, env: Env): Promise<Response> {
  if (
    env.COURSE_STORE_API_TOKEN &&
    request.headers.get("Authorization") !== `Bearer ${env.COURSE_STORE_API_TOKEN}`
  ) return json({ error: "unauthorized" }, 401);

  let plan: unknown;
  try {
    plan = await request.json();
  } catch {
    return json({ error: "invalid_json" }, 400);
  }
  if (
    !isObject(plan) || typeof plan.course_code !== "string" ||
    !courseCodePattern.test(plan.course_code) || !Array.isArray(plan.courses)
  ) return json({ error: "invalid_plan" }, 400);
  if (containsForbiddenPayload(plan)) return json({ error: "forbidden_payload" }, 400);

  plan.board_url = boardUrl(plan.board_url, request, plan.course_code);
  await env.COURSE_PLANS_KV.put(`plan:${plan.course_code}`, JSON.stringify(plan), {
    expirationTtl: 2592000,
  });
  return json({ course_code: plan.course_code, board_url: plan.board_url }, 201);
}

function isPoint(value: unknown): value is Point {
  return isObject(value) &&
    typeof value.lat === "number" && Number.isFinite(value.lat) &&
    typeof value.lng === "number" && Number.isFinite(value.lng) &&
    value.lat >= 33 && value.lat <= 39 && value.lng >= 124 && value.lng <= 132 &&
    (value.name === undefined || typeof value.name === "string");
}

function nonnegativeNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0;
}

function extractRoute(payload: unknown) {
  if (!isObject(payload) || payload.status !== "OK" || !isObject(payload.route)) return null;
  const route = payload.route;
  if (
    !isObject(route.properties) ||
    !nonnegativeNumber(route.properties.totalDistance) ||
    !nonnegativeNumber(route.properties.totalTime) ||
    !Array.isArray(route.legs) || route.legs.length === 0
  ) return null;

  const polyline: [number, number][] = [];
  const legs: { distance_m: number; time_s: number }[] = [];
  for (const leg of route.legs) {
    if (!isObject(leg)) return null;
    const properties = isObject(leg.properties) ? leg.properties : leg;
    if (
      !nonnegativeNumber(properties.distance ?? properties.totalDistance) ||
      !nonnegativeNumber(properties.time ?? properties.totalTime) ||
      !Array.isArray(leg.steps)
    ) return null;
    legs.push({
      distance_m: (properties.distance ?? properties.totalDistance) as number,
      time_s: (properties.time ?? properties.totalTime) as number,
    });
    for (const step of leg.steps) {
      if (!isObject(step) || !isObject(step.path) || !Array.isArray(step.path.points)) return null;
      for (const lngLat of step.path.points) {
        if (
          !Array.isArray(lngLat) || lngLat.length !== 2 ||
          !isPoint({ lng: lngLat[0], lat: lngLat[1] })
        ) return null;
        const [lng, lat] = lngLat as [number, number];
        polyline.push([lat, lng]);
      }
    }
  }
  if (polyline.length < 2) return null;
  return {
    status: "OK",
    total_distance_m: route.properties.totalDistance,
    total_time_s: route.properties.totalTime,
    polyline,
    legs,
  };
}

async function walkRoute(request: Request, env: Env): Promise<Response> {
  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return json({ error: "invalid_json" }, 400);
  }
  if (
    !isObject(body) || !Array.isArray(body.points) ||
    body.points.length < 2 || body.points.length > 6 || !body.points.every(isPoint)
  ) return json({ error: "invalid_points" }, 400);
  if (!env.KAKAO_REST_API_KEY) return json({ status: "FALLBACK", reason: "missing_api_key" });

  const points = body.points as Point[];
  const start = points[0];
  const end = points[points.length - 1];
  const url = new URL("https://dapi.kakao.com/v2/routing/walk");
  url.searchParams.set("start_x", String(start.lng));
  url.searchParams.set("start_y", String(start.lat));
  url.searchParams.set("end_x", String(end.lng));
  url.searchParams.set("end_y", String(end.lat));
  if (start.name) url.searchParams.set("s_name", start.name);
  if (end.name) url.searchParams.set("e_name", end.name);
  if (points.length > 2) {
    const via = points.slice(1, -1);
    url.searchParams.set("via_x", via.map(point => point.lng).join(","));
    url.searchParams.set("via_y", via.map(point => point.lat).join(","));
  }

  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 6000);
  try {
    const response = await fetch(url, {
      method: "GET",
      headers: { Authorization: `KakaoAK ${env.KAKAO_REST_API_KEY}`, "Cache-Control": "no-store" },
      signal: controller.signal,
      redirect: "manual",
    });
    if (response.status !== 200) return json({ status: "FALLBACK", reason: "upstream_http_error" });
    const result = extractRoute(await response.json());
    return json(result ?? { status: "FALLBACK", reason: "route_unavailable" });
  } catch {
    return json({ status: "FALLBACK", reason: controller.signal.aborted ? "timeout" : "upstream_error" });
  } finally {
    clearTimeout(timeout);
  }
}

async function serveBoard(request: Request, env: Env, code = ""): Promise<Response> {
  const response = await env.ASSETS.fetch(new Request(new URL("/index.html", request.url)));
  if (!response.ok) return new Response(response.body, { status: response.status, headers: { "Cache-Control": noStore } });
  const safeJson = JSON.stringify({ kakaoJsKey: env.KAKAO_JS_KEY || "", courseCode: code }).replace(/</g, "\\u003c");
  const html = (await response.text()).replace(
    /<\/head>/i,
    () => `<script id="board-config" type="application/json">${safeJson}</script></head>`,
  );
  return new Response(html, {
    headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" },
  });
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const { pathname } = new URL(request.url);
    if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: { ...corsHeaders, "Cache-Control": noStore } });
    try {
      if (pathname === "/health" && request.method === "GET") return json({ ok: true });
      if (pathname === "/api/plans" && request.method === "POST") return await storePlan(request, env);
      const planMatch = pathname.match(/^\/api\/plans\/([^/]+)$/);
      if (planMatch && request.method === "GET") {
        const code = planMatch[1];
        if (!courseCodePattern.test(code)) return json({ error: "invalid_course_code" }, 400);
        const plan = await env.COURSE_PLANS_KV.get(`plan:${code}`, "json");
        return plan === null ? json({ error: "not_found" }, 404) : json(plan, 200, "public, max-age=60");
      }
      if (pathname === "/api/walk-route" && request.method === "POST") return await walkRoute(request, env);
      if (pathname.startsWith("/api/")) return json({ error: "not_found" }, 404);
      if (request.method === "GET") {
        if (pathname === "/") return await serveBoard(request, env);
        const boardMatch = pathname.match(/^\/c\/([^/]+)$/);
        if (boardMatch) {
          if (!courseCodePattern.test(boardMatch[1])) return json({ error: "invalid_course_code" }, 400);
          return await serveBoard(request, env, boardMatch[1]);
        }
      }
      return await env.ASSETS.fetch(request);
    } catch {
      return json({ error: "internal_error" }, 500);
    }
  },
};
