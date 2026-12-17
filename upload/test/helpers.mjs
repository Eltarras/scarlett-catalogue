// Shared set-up for the Worker's tests: an in-memory KV, a fake web that plays Discord, GitHub and the catalogue's
// index, RSA keys for the GitHub App and for GitHub's OIDC tokens, and a clock the tests move.
import { DatabaseSync } from "node:sqlite";
import { generateKeyPairSync, createPrivateKey, sign as nodeSign, createPublicKey, verify as nodeVerify } from "node:crypto";
import worker from "../worker.js";

const __test = worker.__test;

export { worker, __test };

export const ORIGIN = "https://upload.example";
export const SITE = "https://eltarras.github.io";
export const PAGE = "https://eltarras.github.io/scarlett/themes/upload.html";
export const REPO = "Eltarras/scarlett-catalogue";
export const REPO_ID = "1495052656";
export const WEBHOOK = "https://discord.com/api/webhooks/1/abc";
export const USER = "123456789012345678";
export const OTHER_USER = "876543210987654321";
export const RUN_URL = `https://github.com/${REPO}/actions/runs/42`;
export const PULL_URL = `https://github.com/${REPO}/pull/7`;
export const START = Date.UTC(2026, 11, 13, 12, 0, 0);
// The Creator role: a bot token, the server and the role, as the tests set them.
export const BOT_TOKEN = "bot-token-for-tests-0123456789abcdef";
export const GUILD = "333333333333333333";
export const ROLE = "444444444444444444";
export const CREATOR_ENV = { DISCORD_BOT_TOKEN: BOT_TOKEN, DISCORD_GUILD_ID: GUILD, CREATOR_ROLE_ID: ROLE };

// --- Keys, made once.

function rsa() {
  return generateKeyPairSync("rsa", { modulusLength: 2048 });
}
const app = rsa();
export const APP_PKCS1 = app.privateKey.export({ type: "pkcs1", format: "pem" });
export const APP_PKCS8 = app.privateKey.export({ type: "pkcs8", format: "pem" });
export const APP_PUBLIC = app.publicKey;

const oidc = rsa();
const stranger = rsa();
export const OIDC_KID = "kid-good";
export const JWKS = { keys: [{ ...oidc.publicKey.export({ format: "jwk" }), kid: OIDC_KID, alg: "RS256", use: "sig" }] };

const b64url = (value) => Buffer.from(typeof value === "string" ? value : JSON.stringify(value)).toString("base64url");

export function oidcClaims(overrides = {}, now = START) {
  const s = Math.floor(now / 1000);
  return {
    iss: "https://token.actions.githubusercontent.com",
    aud: ORIGIN,
    iat: s - 5,
    nbf: s - 5,
    exp: s + 300,
    repository: REPO,
    repository_id: REPO_ID,
    ref: "refs/heads/main",
    workflow_ref: `${REPO}/.github/workflows/upload.yml@refs/heads/main`,
    run_id: "42",
    ...overrides,
  };
}

export function oidcToken(claims, { kid = OIDC_KID, alg = "RS256", key = oidc.privateKey, signature } = {}) {
  const head = b64url({ alg, typ: "JWT", kid });
  const body = b64url(claims);
  const sig = signature !== undefined ? signature : nodeSign("sha256", Buffer.from(head + "." + body), key).toString("base64url");
  return `${head}.${body}.${sig}`;
}

export const STRANGER_KEY = stranger.privateKey;

export function verifyAppJwt(jwt) {
  const [head, body, sig] = jwt.split(".");
  const ok = nodeVerify("sha256", Buffer.from(head + "." + body), APP_PUBLIC, Buffer.from(sig, "base64url"));
  return { ok, header: JSON.parse(Buffer.from(head, "base64url")), claims: JSON.parse(Buffer.from(body, "base64url")) };
}

export { createPrivateKey, createPublicKey };

// --- D1 with the parts of its API the Worker uses, on Node's own SQLite. Like D1 it runs one statement at a time
// and a batch as one transaction.

class FakeStatement {
  constructor(db, text, values) {
    this.db = db;
    this.text = text;
    this.values = values;
  }

  bind(...values) {
    return new FakeStatement(this.db, this.text, values);
  }

  execute() {
    const statement = this.db.sql.prepare(this.text);
    if (/^\s*select|\breturning\b/i.test(this.text)) {
      return { success: true, meta: { changes: 0 }, results: statement.all(...this.values).map((row) => ({ ...row })) };
    }
    const info = statement.run(...this.values);
    return { success: true, meta: { changes: Number(info.changes) }, results: [] };
  }

  async run() {
    this.db.called();
    return this.execute();
  }

  async all() {
    return this.run();
  }
}

export class FakeD1 {
  constructor(clock) {
    this.clock = clock;
    this.sql = new DatabaseSync(":memory:");
    this.queries = 0;
    this.fail = false;
    this.failOnce = 0; // fail the call with this number (counted from the next one), once
  }

  called() {
    this.queries++;
    if (this.failOnce && --this.failOnce === 0) throw new Error("D1_ERROR: the test failed this one call");
    if (this.fail) throw new Error("D1_ERROR: the test turned the database off");
  }

  prepare(text) {
    return new FakeStatement(this, text, []);
  }

  async batch(statements) {
    this.called();
    this.sql.exec("BEGIN");
    try {
      const results = statements.map((statement) => statement.execute());
      this.sql.exec("COMMIT");
      return results;
    } catch (error) {
      this.sql.exec("ROLLBACK");
      throw error;
    }
  }

  // A submission's stored record, null when there is none.
  record(id) {
    try {
      const row = this.sql.prepare("SELECT body FROM submissions WHERE id = ?").get(id);
      return row ? JSON.parse(row.body) : null;
    } catch {
      return null;
    }
  }

  // One column of a submission's row.
  column(id, name) {
    const row = this.sql.prepare("SELECT * FROM submissions WHERE id = ?").get(id);
    return row ? row[name] : undefined;
  }

  // Today's count under a name, 0 when there is none.
  count(name) {
    const day = new Date(this.clock.now).toISOString().slice(0, 10);
    try {
      const row = this.sql.prepare("SELECT n FROM counters WHERE day = ? AND name = ?").get(day, name);
      return row ? row.n : 0;
    } catch {
      return 0;
    }
  }
}

// --- In-memory KV with the parts of the Workers KV API the Worker uses.

export class FakeKV {
  constructor(clock) {
    this.clock = clock;
    this.map = new Map();
    this.writes = 0;
    this.deletes = 0;
    this.failPuts = 0; // this many writes fail, after their value was read
  }

  live(key) {
    const item = this.map.get(key);
    if (!item) return null;
    if (item.expiration !== null && item.expiration * 1000 <= this.clock.now) {
      this.map.delete(key);
      return null;
    }
    return item;
  }

  async put(key, value, options = {}) {
    let bytes;
    if (typeof value === "string") bytes = new TextEncoder().encode(value);
    else if (value instanceof ArrayBuffer) bytes = new Uint8Array(value.slice(0));
    else if (ArrayBuffer.isView(value)) bytes = new Uint8Array(value.buffer.slice(value.byteOffset, value.byteOffset + value.byteLength));
    else if (value && typeof value.getReader === "function") bytes = new Uint8Array(await new Response(value).arrayBuffer());
    else throw new TypeError("unsupported KV value");
    let expiration = null;
    if (options.expirationTtl !== undefined) {
      if (options.expirationTtl < 60) throw new Error("expirationTtl below 60");
      expiration = Math.floor(this.clock.now / 1000) + options.expirationTtl;
    } else if (options.expiration !== undefined) {
      expiration = options.expiration;
    }
    if (this.failPuts > 0) {
      this.failPuts--;
      throw new Error("KV PUT failed: the test failed this write");
    }
    this.writes++;
    this.map.set(key, { bytes, metadata: options.metadata ?? null, expiration, options });
  }

  decode(item, type) {
    const kind = typeof type === "string" ? type : (type && type.type) || "text";
    if (kind === "text") return new TextDecoder().decode(item.bytes);
    if (kind === "json") return JSON.parse(new TextDecoder().decode(item.bytes));
    if (kind === "arrayBuffer") return item.bytes.slice().buffer;
    if (kind === "stream") return new Response(item.bytes.slice()).body;
    throw new Error("unknown type " + kind);
  }

  async get(key, type) {
    const item = this.live(key);
    return item ? this.decode(item, type) : null;
  }

  async getWithMetadata(key, type) {
    const item = this.live(key);
    return item ? { value: this.decode(item, type), metadata: item.metadata } : { value: null, metadata: null };
  }

  async delete(key) {
    this.deletes++;
    this.map.delete(key);
  }

  async list({ prefix = "", limit = 1000, cursor } = {}) {
    const names = [...this.map.keys()].filter((k) => k.startsWith(prefix) && this.live(k)).sort();
    const start = cursor ? Number(cursor) : 0;
    const page = names.slice(start, start + limit);
    const end = start + page.length;
    return {
      keys: page.map((name) => {
        const item = this.map.get(name);
        const key = { name };
        if (item.expiration !== null) key.expiration = item.expiration;
        if (item.metadata !== null) key.metadata = item.metadata;
        return key;
      }),
      list_complete: end >= names.length,
      ...(end < names.length ? { cursor: String(end) } : {}),
    };
  }

  text(key) {
    const item = this.live(key);
    return item ? new TextDecoder().decode(item.bytes) : null;
  }

  json(key) {
    const text = this.text(key);
    return text === null ? null : JSON.parse(text);
  }

  has(key) {
    return this.live(key) !== null;
  }
}

// --- A fake web. Routes are matched by method and URL prefix; the newest route wins.

export class FakeWeb {
  constructor() {
    this.routes = [];
    this.calls = [];
    this.fetch = this.fetch.bind(this);
  }

  on(method, prefix, handler) {
    this.routes.unshift({ method, prefix, handler });
  }

  async fetch(input, init = {}) {
    const url = String(input);
    const method = (init.method || "GET").toUpperCase();
    const headers = new Headers(init.headers || {});
    const body = typeof init.body === "string" ? init.body : init.body === undefined ? undefined : String(init.body);
    // raw: the body as sent, for one that isn't text (the report's form with its file).
    const call = { url, method, headers, body, raw: init.body };
    this.calls.push(call);
    const route = this.routes.find((r) => r.method === method && url.startsWith(r.prefix));
    if (!route) throw new Error(`unexpected fetch ${method} ${url}`);
    return route.handler(call);
  }

  to(method, prefix) {
    return this.calls.filter((call) => call.method === method && call.url.startsWith(prefix));
  }
}

export function jsonResponse(status, value) {
  return new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
}

export function indexWith(entries) {
  return { schema: 1, sequence: 1, entries, featured: [], blocked: [] };
}

// --- One world per test.

export function setup({ env: extra = {}, index = indexWith([]) } = {}) {
  __test.reset();
  const clock = { now: START };
  const kv = new FakeKV(clock);
  const db = new FakeD1(clock);
  const web = new FakeWeb();
  const env = {
    STORE: kv,
    DB: db,
    DISCORD_CLIENT_ID: "111111111111111111",
    DISCORD_CLIENT_SECRET: "discord-client-secret-value",
    GITHUB_APP_CLIENT_ID: "Iv23liTESTCLIENT",
    GITHUB_APP_PRIVATE_KEY: APP_PKCS1,
    SESSION_KEY: "session-key-for-tests-0123456789",
    OWNER_KEY: "owner-key-for-tests-0123456789ab",
    DISCORD_WEBHOOK_URL: WEBHOOK,
    OPEN: "true",
    __fetch: web.fetch,
    __now: () => clock.now,
    ...extra,
  };

  // Discord.
  web.on("POST", "https://discord.com/api/v10/oauth2/token/revoke", () => new Response(null, { status: 200 }));
  web.on("POST", "https://discord.com/api/v10/oauth2/token", () => jsonResponse(200, { access_token: "discord-access", token_type: "Bearer" }));
  web.on("GET", "https://discord.com/api/v10/users/@me", () => jsonResponse(200, { id: USER, username: "maker", global_name: "Maker One" }));
  web.on("POST", WEBHOOK, () => new Response(null, { status: 204 }));
  // GitHub.
  web.on("GET", `https://api.github.com/repos/${REPO}/installation`, () => jsonResponse(200, { id: 99 }));
  web.on("POST", "https://api.github.com/app/installations/99/access_tokens",
    () => jsonResponse(201, { token: "ghs_installation", expires_at: new Date(clock.now + 3600_000).toISOString() }));
  web.on("POST", `https://api.github.com/repos/${REPO}/actions/workflows/upload.yml/dispatches`,
    () => jsonResponse(200, { workflow_run_id: 42, run_url: "x", html_url: RUN_URL }));
  web.on("GET", "https://token.actions.githubusercontent.com/.well-known/jwks", () => jsonResponse(200, JWKS));
  const world = { clock, kv, db, web, env, index };
  // Discord as the bot sees it: what giving a role answers, and the server's roles. Tests change both.
  world.bot = {
    put: () => new Response(null, { status: 204 }),
    roles: [{ id: GUILD, name: "@everyone" }, { id: ROLE, name: "Creator" }],
  };
  web.on("PUT", `https://discord.com/api/v10/guilds/${GUILD}/members/`, (call) => world.bot.put(call));
  web.on("GET", `https://discord.com/api/v10/guilds/${GUILD}/roles`, () => jsonResponse(200, world.bot.roles));
  // The catalogue's index.
  web.on("GET", "https://eltarras.github.io/scarlett-catalogue/v1/index.json", () => jsonResponse(200, world.index));

  world.request = async (method, path, { headers = {}, body, session, token, origin } = {}) => {
    const h = new Headers(headers);
    if (session) h.set("Authorization", "Bearer " + session);
    if (token) h.set("Authorization", "Bearer " + token);
    if (origin) h.set("Origin", origin);
    let payload = body;
    if (body !== undefined && typeof body === "object" && !(body instanceof Uint8Array)) {
      payload = JSON.stringify(body);
      if (!h.has("Content-Type")) h.set("Content-Type", "application/json");
    }
    const init = { method, headers: h };
    if (payload !== undefined) {
      init.body = payload;
      init.duplex = "half";
    }
    return worker.fetch(new Request(ORIGIN + path, init), env, { waitUntil() {} });
  };

  world.session = async (id = USER, name = "Maker One") =>
    __test.makeSession(__test.context(new Request(ORIGIN + "/"), env), id, name);

  world.oidc = (overrides = {}, options = {}) => oidcToken(oidcClaims(overrides, clock.now), options);
  world.publishOidc = (overrides = {}) =>
    world.oidc({ workflow_ref: `${REPO}/.github/workflows/publish.yml@refs/heads/main`, ...overrides });
  world.declinedOidc = (overrides = {}) =>
    world.oidc({ workflow_ref: `${REPO}/.github/workflows/declined.yml@refs/heads/main`, ...overrides });

  // A submission sent and answered by the checks: { session, id }. With a pull request it ends in "review".
  world.answered = async (answer, overrides = {}, user = USER) => {
    const sent = await sentSubmission(world, overrides, {}, user);
    const response = await world.request("POST", `/intake/${sent.id}/result`, { token: world.oidc(), body: answer });
    if (response.status !== 204) throw new Error("result " + response.status);
    return sent;
  };

  return world;
}

export function submissionBody(overrides = {}) {
  return {
    kind: "theme",
    file: { name: "my-theme.scarlett-theme", size: 10 },
    shots: [{ type: "image/png", size: 4 }, { type: "image/jpeg", size: 3 }],
    tags: ["dark", "retro"],
    source: "",
    check_only: false,
    confirm: { own: true, names: true, rules: true },
    ...overrides,
  };
}

export const THEME_BYTES = new Uint8Array([80, 75, 3, 4, 1, 2, 3, 4, 5, 6]);
export const SHOT_BYTES = [new Uint8Array([1, 2, 3, 4]), new Uint8Array([9, 8, 7])];

export async function createDraft(world, session, overrides = {}) {
  const response = await world.request("POST", "/submissions", { session, body: submissionBody(overrides) });
  if (response.status !== 201) throw new Error("create failed " + response.status + " " + (await response.text()));
  return (await response.json()).id;
}

export async function uploadAll(world, session, id, { shots = SHOT_BYTES, types = ["image/png", "image/jpeg"] } = {}) {
  const theme = await world.request("PUT", `/submissions/${id}/theme`, {
    session, body: THEME_BYTES, headers: { "Content-Length": String(THEME_BYTES.length), "Content-Type": "application/zip" },
  });
  if (theme.status !== 204) throw new Error("theme upload " + theme.status);
  for (let i = 0; i < shots.length; i++) {
    const shot = await world.request("PUT", `/submissions/${id}/shots/${i + 1}`, {
      session, body: shots[i], headers: { "Content-Length": String(shots[i].length), "Content-Type": types[i] },
    });
    if (shot.status !== 204) throw new Error("shot upload " + shot.status);
  }
}

export async function sentSubmission(world, overrides = {}, files = {}, user = USER) {
  const session = await world.session(user);
  const id = await createDraft(world, session, overrides);
  await uploadAll(world, session, id, files);
  const response = await world.request("POST", `/submissions/${id}/send`, { session });
  if (response.status !== 202) throw new Error("send " + response.status + " " + (await response.text()));
  return { session, id };
}
