import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";

const source = await readFile(new URL("./worker.ts", import.meta.url), "utf8");
const indexHtml = await readFile(new URL("../public/index.html", import.meta.url), "utf8");
const appSource = await readFile(new URL("../public/app.js", import.meta.url), "utf8");
const compiled = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext },
}).outputText;
const { default: worker } = await import(`data:text/javascript;base64,${Buffer.from(compiled).toString("base64")}`);

function frontendFunction(name) {
  const file = ts.createSourceFile("app.js", appSource, ts.ScriptTarget.Latest, true, ts.ScriptKind.JS);
  let found;
  function visit(node) {
    if (ts.isFunctionDeclaration(node) && node.name?.text === name) found = node.getText(file);
    ts.forEachChild(node, visit);
  }
  visit(file);
  assert.ok(found, `Missing frontend function: ${name}`);
  return found;
}

function fixture(overrides = {}) {
  const records = new Map();
  const writes = [];
  const assets = [];
  const env = {
    COURSE_PLANS_KV: {
      async put(key, value, options) {
        writes.push({ key, value, options });
        records.set(key, JSON.parse(value));
      },
      async get(key) {
        return records.get(key) ?? null;
      },
    },
    ASSETS: {
      async fetch(request) {
        assets.push(new URL(request.url).pathname);
        return new Response(indexHtml);
      },
    },
    ...overrides,
  };
  const call = (path, body, headers = {}) => worker.fetch(new Request(`https://board.example${path}`, {
    method: body === undefined ? "GET" : "POST",
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    headers,
  }), env);
  return { env, records, writes, assets, call };
}

const points = [{ lat: 37.54, lng: 127.05, name: "출발" }, { lat: 37.55, lng: 127.06, name: "도착" }];
const routePayload = {
  status: "OK",
  route: {
    properties: { totalDistance: 820, totalTime: 760 },
    legs: [{
      distance: 820,
      time: 760,
      steps: [{ path: { points: [[127.05, 37.54], [127.06, 37.55]] } }],
    }],
  },
};

test("health, CORS, and static assets", async () => {
  const { env, call, assets } = fixture();
  assert.deepEqual(await (await call("/health")).json(), { ok: true });
  const preflight = await worker.fetch(new Request("https://board.example/api/walk-route", { method: "OPTIONS" }), env);
  assert.equal(preflight.status, 204);
  assert.equal(preflight.headers.get("Access-Control-Allow-Origin"), "*");
  for (const path of ["/styles.css", "/app.js", "/image.png"]) assert.equal((await call(path)).status, 200);
  assert.deepEqual(assets, ["/styles.css", "/app.js", "/image.png"]);
});

test("plan auth, URL normalization, TTL, and retrieval", async () => {
  const { call, writes } = fixture({ COURSE_STORE_API_TOKEN: "secret" });
  const plan = { course_code: "test_123", courses: [], board_url: "http://localhost:8787/c/test_123" };
  assert.equal((await call("/api/plans", plan)).status, 401);
  assert.equal((await call("/api/plans", plan, { Authorization: "Bearer wrong" })).status, 401);
  assert.equal(writes.length, 0);
  const response = await call("/api/plans", plan, { Authorization: "Bearer secret" });
  assert.equal(response.status, 201);
  assert.deepEqual(await response.json(), { course_code: "test_123", board_url: "https://board.example/c/test_123" });
  assert.equal(writes[0].key, "plan:test_123");
  assert.deepEqual(writes[0].options, { expirationTtl: 2592000 });
  const stored = await call("/api/plans/test_123");
  assert.equal(stored.headers.get("Cache-Control"), "public, max-age=60");
  assert.equal((await stored.json()).course_code, "test_123");
  const missing = await call("/api/plans/missing");
  assert.equal(missing.status, 404);
  assert.deepEqual(await missing.json(), { error: "not_found" });
  const invalid = await call("/api/plans/a");
  assert.equal(invalid.status, 400);
  assert.deepEqual(await invalid.json(), { error: "invalid_course_code" });
});

test("invalid JSON, plan validation, and nested Kakao payload rejection", async () => {
  const { call, env, writes } = fixture();
  for (const plan of [null, {}, { course_code: "abc", courses: [] }, { course_code: "valid", courses: {} }]) {
    assert.equal((await call("/api/plans", plan)).status, 400);
  }
  for (const key of ["polyline", "landingUrl", "route"]) {
    assert.equal((await call("/api/plans", { course_code: "valid", courses: [{ nested: { [key]: [] } }] })).status, 400);
  }
  const rawRoute = await call("/api/plans", { course_code: "valid", courses: [{ nested: routePayload }] });
  assert.equal(rawRoute.status, 400);
  assert.deepEqual(await rawRoute.json(), { error: "forbidden_payload" });
  const response = await worker.fetch(new Request("https://board.example/api/plans", { method: "POST", body: "{" }), env);
  assert.equal(response.status, 400);
  assert.equal(writes.length, 0);
});

test("board URL defaults and public URL preservation", async () => {
  const { call } = fixture();
  for (const board_url of [undefined, "", "http://127.0.0.1/c/valid", "http://[::1]/c/valid", "invalid"]) {
    const response = await call("/api/plans", { course_code: "valid", courses: [], board_url });
    assert.equal((await response.json()).board_url, "https://board.example/c/valid");
  }
  const response = await call("/api/plans", { course_code: "valid", courses: [], board_url: "https://public.example/c/valid" });
  assert.equal((await response.json()).board_url, "https://public.example/c/valid");
});

test("HTML config injection escapes script termination and replacement tokens", async () => {
  const key = "</script><script>alert(1)</script>$&";
  const { call, assets } = fixture({ KAKAO_JS_KEY: key });
  for (const [path, code] of [["/", ""], ["/c/test_123", "test_123"]]) {
    const response = await call(path);
    assert.equal(response.headers.get("Cache-Control"), "no-store");
    assert.equal(response.headers.get("Content-Type"), "text/html; charset=utf-8");
    const html = await response.text();
    assert.ok(html.includes('href="/styles.css"'));
    assert.ok(html.includes('src="/app.js" defer'));
    const config = html.match(/<script id="board-config" type="application\/json">(.*?)<\/script><\/head>/)[1];
    assert.equal(config.includes("<"), false);
    assert.deepEqual(JSON.parse(config), { kakaoJsKey: key, courseCode: code });
  }
  assert.deepEqual(assets, ["/index.html", "/index.html"]);
});

test("actual frontend reads injected board config", async () => {
  const { call } = fixture({ KAKAO_JS_KEY: "browser-key" });
  for (const [path, code] of [["/", ""], ["/c/test_123", "test_123"]]) {
    const html = await (await call(path)).text();
    const config = html.match(/<script id="board-config" type="application\/json">(.*?)<\/script>/)[1];
    const context = vm.createContext({
      document: { getElementById: id => id === "board-config" ? { textContent: config } : null },
      location: { pathname: path, search: "" },
      URLSearchParams,
    });
    const result = vm.runInContext(`${frontendFunction("isNum")}\n${frontendFunction("text")}\n${frontendFunction("readConfig")}\nreadConfig()`, context);
    assert.deepEqual(JSON.parse(JSON.stringify(result)), { kakaoJsKey: "browser-key", courseCode: code });
  }
});

test("actual frontend walk request consumes worker response and fallback", async t => {
  t.mock.method(globalThis, "fetch", async () => Response.json(routePayload));
  const { call, writes } = fixture({ KAKAO_REST_API_KEY: "test-key" });
  let badge;
  let liveLegs;
  let drawnPath;
  let requests = 0;
  const state = { walkToken: 0, activeCourseId: "A", map: {}, walkController: null };
  const context = vm.createContext({
    state,
    mapCourse: () => context.course,
    AbortController,
    isNum: Number.isFinite,
    text: value => String(value || ""),
    formatMeters: value => `${value}m`,
    setMapBadge: (tone, message) => { badge = { tone, message }; },
    showLiveLegs: legs => { liveLegs = legs; },
    fetch: async (path, init) => {
      requests += 1;
      assert.equal(path, "/api/walk-route");
      assert.equal(init.method, "POST");
      assert.equal(init.cache, "no-store");
      assert.equal(init.credentials, "omit");
      assert.deepEqual(JSON.parse(init.body), { points });
      return call(path, JSON.parse(init.body));
    },
    course: { course_id: "A" },
    stops: points,
  });
  state.kakao = { maps: {
    LatLng: class { constructor(lat, lng) { this.lat = lat; this.lng = lng; } },
    Polyline: class {
      constructor(options) { drawnPath = options.path.map(pair => [pair.lat, pair.lng]); }
      setMap(map) { assert.equal(map, state.map); }
    },
  } };
  vm.runInContext(frontendFunction("requestWalkRoute"), context);
  await vm.runInContext("requestWalkRoute(course, stops)", context);
  assert.deepEqual(drawnPath, [[37.54, 127.05], [37.55, 127.06]]);
  assert.equal(badge.tone, "live");
  assert.ok(badge.message.includes("13분"));
  assert.ok(badge.message.includes("820m"));
  assert.deepEqual(liveLegs, [{ distance_m: 820, time_s: 760 }]);
  context.fetch = async () => Response.json({ status: "FALLBACK", reason: "route_unavailable" });
  await vm.runInContext("requestWalkRoute(course, stops)", context);
  assert.equal(badge.tone, "muted");
  assert.equal(requests, 1);
  assert.equal(writes.length, 0);
  assert.equal(state.walkController, null);
});

test("walk request validation and missing key never fetch or persist", async t => {
  t.mock.method(globalThis, "fetch", () => { throw new Error("unexpected fetch"); });
  const { call, writes } = fixture();
  for (const invalid of [[], [points[0]], Array(7).fill(points[0]), [{ lat: 0, lng: 0 }, points[1]], [{ lat: "37", lng: 127 }, points[1]]]) {
    const response = await call("/api/walk-route", { points: invalid });
    assert.equal(response.status, 400);
    assert.equal(response.headers.get("Cache-Control"), "no-store, no-cache, must-revalidate");
  }
  assert.deepEqual(await (await call("/api/walk-route", { points })).json(), { status: "FALLBACK", reason: "missing_api_key" });
  assert.equal(writes.length, 0);
});

test("walk routing fetches once, maps via and coordinates, and never persists", async t => {
  const fetchMock = t.mock.method(globalThis, "fetch", async (url, init) => {
    assert.equal(url.origin + url.pathname, "https://dapi.kakao.com/v2/routing/walk");
    assert.equal(url.searchParams.get("start_x"), "127.05");
    assert.equal(url.searchParams.get("start_y"), "37.54");
    assert.equal(url.searchParams.get("end_x"), "127.06");
    assert.equal(url.searchParams.get("end_y"), "37.55");
    assert.equal(url.searchParams.get("via_x"), "127.055,127.057");
    assert.equal(url.searchParams.get("via_y"), "37.545,37.547");
    assert.equal(url.searchParams.get("s_name"), "출발");
    assert.equal(url.searchParams.get("e_name"), "도착");
    assert.equal(init.headers.Authorization, "KakaoAK test-key");
    assert.equal(init.redirect, "manual");
    return Response.json(routePayload);
  });
  const { call, writes } = fixture({ KAKAO_REST_API_KEY: "test-key" });
  const response = await call("/api/walk-route", { points: [points[0], { lat: 37.545, lng: 127.055 }, { lat: 37.547, lng: 127.057 }, points[1]] });
  assert.equal(response.headers.get("Cache-Control"), "no-store, no-cache, must-revalidate");
  assert.deepEqual(await response.json(), {
    status: "OK", total_distance_m: 820, total_time_s: 760,
    polyline: [[37.54, 127.05], [37.55, 127.06]], legs: [{ distance_m: 820, time_s: 760 }],
  });
  assert.equal(fetchMock.mock.callCount(), 1);
  assert.equal(writes.length, 0);
});

test("walk upstream failures return uncached fallback without retries", async t => {
  const { call, writes } = fixture({ KAKAO_REST_API_KEY: "test-key" });
  for (const reply of [() => new Response(null, { status: 302, headers: { Location: "https://untrusted.example" } }), () => new Response("unavailable", { status: 503 }), () => Response.json({ status: "ERROR" }), () => Response.json({ status: "OK", route: {} }), () => new Response("{"), () => { throw new Error("network"); }]) {
    const fetchMock = t.mock.method(globalThis, "fetch", async () => reply());
    const response = await call("/api/walk-route", { points });
    assert.equal(response.status, 200);
    assert.equal((await response.json()).status, "FALLBACK");
    assert.equal(response.headers.get("Cache-Control"), "no-store, no-cache, must-revalidate");
    assert.equal(fetchMock.mock.callCount(), 1);
    fetchMock.mock.restore();
  }
  assert.equal(writes.length, 0);
});

test("walk timeout aborts at 6000ms and returns fallback", async t => {
  let abort;
  t.mock.method(globalThis, "setTimeout", (callback, delay) => {
    assert.equal(delay, 6000);
    abort = callback;
    return 1;
  });
  t.mock.method(globalThis, "clearTimeout", () => {});
  const fetchMock = t.mock.method(globalThis, "fetch", async (_url, init) => {
    abort();
    assert.equal(init.signal.aborted, true);
    throw new Error("aborted");
  });
  const { call, writes } = fixture({ KAKAO_REST_API_KEY: "test-key" });
  assert.deepEqual(await (await call("/api/walk-route", { points })).json(), { status: "FALLBACK", reason: "timeout" });
  assert.equal(fetchMock.mock.callCount(), 1);
  assert.equal(writes.length, 0);
});
