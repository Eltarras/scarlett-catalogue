// Scarlett upload service: a Cloudflare Worker that lets a maker sign in with Discord on Scarlett's website, send a
// theme and its screenshots, and follow the catalogue's checks. It holds the files for at most a day, starts the
// catalogue's upload workflow as a GitHub App, hands the files to that workflow only, and keeps the workflow's result.
//
// What it never does: it never opens, unpacks or parses an uploaded file (files go straight from the request into KV
// and straight back out); it never stores the Discord access token (it is revoked at once); it never stores the raw
// Discord ID or the Discord name at all (a submission carries a keyed hash of the ID); it never mentions a Discord
// account in a post; it never logs tokens, IDs or secrets; it never redirects anywhere but UPLOAD_PAGE and Discord's
// sign-in page.
//
// Where things are: the files wait in KV (binding STORE) for at most a day; the submissions' records and the day's
// counts are in D1 (binding DB), which, unlike KV, answers every request with what the last one wrote.
//
// It also takes problem reports from the Scarlett app (POST /report) and posts each, with its log as a file, to a
// private Discord channel through its webhook (or the bot). A report is never stored: only the day's counts, by keyed hashes of the
// install's random key and of the network address.
//
// One file, no imports, web-standard APIs only, so it can be pasted into Cloudflare's editor as it is and tested with
// `node --test`. `__test`, on the default export, exists for the tests only.

// ---------------------------------------------------------------------------------------------------------------
// Constants

const DEFAULTS = {
  REPOSITORY: "Eltarras/scarlett-catalogue",
  REPOSITORY_ID: "1495052656",
  WORKFLOW: "upload.yml",
  PUBLISH_WORKFLOW: "publish.yml",
  DECLINED_WORKFLOW: "declined.yml",
  CREATOR_ROLE_NAME: "Creator",
  CREATOR_ROLE_AT: "review",
  SITE_ORIGIN: "https://eltarras.github.io",
  UPLOAD_PAGE: "https://eltarras.github.io/scarlett/themes/upload.html",
  INDEX_URL: "https://eltarras.github.io/scarlett-catalogue/v1/index.json",
  DAILY_PER_ACCOUNT: "3",
  DAILY_TOTAL: "50",
  DAILY_DRAFTS: "150",
  MIN_ACCOUNT_AGE_DAYS: "0",
  REPORTS_PER_INSTALL: "10",
  REPORTS_PER_NETWORK: "30",
  REPORTS_TOTAL: "300",
};

const MiB = 1024 * 1024;
// Smaller than the catalogue's own caps (tools/cat/fetch.py PACKAGE_CAP 8 MiB, tools/cat/pictures.py SHOT_MAX_SENT
// 4 MiB), because here the files wait in the free plan's 1 GB of KV: one upload is at most 1 + 5 × 2 = 11 MiB. A theme
// is a few KiB of JSON, and the catalogue stores every screenshot as WebP of at most 1 MiB anyway.
const CAPS = { theme: 1 * MiB, shot: 2 * MiB, shots: 5 };
// What may be stored in a UTC day, by the sizes the page announces: by one account, and by everyone. Files are kept
// for a day at most, so KV never holds more than two days of it: 2 × 440 = 880 MiB of the 1 GB.
const ACCOUNT_BYTES = 24 * MiB;
const DAY_BYTES = 440 * MiB;
// The same list as tools/tags.txt. Keep the two in step.
const TAGS = ["dark", "light", "colorful", "minimal", "blades", "layout", "high-contrast", "retro", "tv"];
const MAX_TAGS = 4;
const MAX_SOURCE_LENGTH = 200;
const MAX_REPORT_LENGTH = 20000;
const SHOT_TYPES = ["image/png", "image/jpeg"];

const SUBMISSION_ID_RE = /^[0-9a-f]{32}$/;
// tools/cat/common.py ID_RE, MAX_ID_LENGTH, VERSION_RE, MAX_VERSION_LENGTH.
const ENTRY_ID_RE = /^[a-z0-9]+(-[a-z0-9]+)*(\.[a-z0-9]+(-[a-z0-9]+)*)+$/;
const MAX_ENTRY_ID_LENGTH = 64;
const VERSION_RE = /^[0-9]+(\.[0-9]+){1,3}$/;
const MAX_VERSION_LENGTH = 40;
const DISCORD_ID_RE = /^[0-9]{5,20}$/;
const REPOSITORY_RE = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;
const WORKFLOW_FILE_RE = /^[A-Za-z0-9_.-]+\.ya?ml$/;

const SESSION_SECONDS = 60 * 60;
const STATE_SECONDS = 10 * 60;
const RECORD_SECONDS = 30 * 24 * 60 * 60;
const BYTES_SECONDS = 24 * 60 * 60;
const CHECKING_TIMEOUT_SECONDS = 30 * 60;
const SENDING_STALE_SECONDS = 2 * 60;
const CLAIM_STALE_SECONDS = 5 * 60;
const CLOCK_SKEW_SECONDS = 60;
const JWKS_SECONDS = 60 * 60;
const JWKS_REFETCH_SECONDS = 60;
const LIST_LIMIT = 10;
const PUBLISHED_BATCH = 20;
const JSON_BODY_CAP = 16 * 1024;
const RESULT_BODY_CAP = 64 * 1024;
const INDEX_CAP = 8 * MiB;
// The Creator role. Discord is asked again for an account after a wait that depends on how the last try ended: soon
// for an account that hasn't joined the server yet (it may join any moment), later when Discord was down, and an hour
// when the bot or the role is set up wrong, which needs the owner.
const ROLE_ABSENT_RETRY_SECONDS = 60;
const ROLE_FAILED_RETRY_SECONDS = 10 * 60;
const ROLE_MISCONFIGURED_RETRY_SECONDS = 60 * 60;
const ROLE_RETRY_SECONDS = {
  absent: ROLE_ABSENT_RETRY_SECONDS,
  failed: ROLE_FAILED_RETRY_SECONDS,
  misconfigured: ROLE_MISCONFIGURED_RETRY_SECONDS,
};
// A role found by its name is kept for an hour; a lookup that found none is tried again after a minute.
const ROLE_NAME_SECONDS = 60 * 60;
const ROLE_NAME_RETRY_SECONDS = 60;
const DISCORD_BOT_TIMEOUT_MS = 4000;
const DISCORD_BODY_CAP = 256 * 1024;
// Discord's error codes for an account that isn't in the server, and for one that doesn't exist.
const DISCORD_UNKNOWN_MEMBER = 10007;
const DISCORD_UNKNOWN_USER = 10013;

// Problem reports from the app. The request is JSON (ProblemReport.ToJson in the app): the app keeps the log to 512 KiB
// and the whole report under 600 KiB, so anything much past that isn't the app's.
const REPORT_BODY_CAP = 640 * 1024;
const REPORT_TEXT_CAP = 600 * 1024;
const REPORT_LINE_LENGTH = 200;
const REPORT_HEAD = "Scarlett problem report\n";
const REPORT_CATEGORIES = {
  crash: "Crash",
  controls: "Controls",
  power: "Power and battery",
  library: "Library and store",
  display: "Display",
  other: "Other",
};
const REPORT_INSTALL_RE = /^[0-9a-f]{32}$/;
// SR- and five of 32 characters with no 0, O, 1 or I, so it reads back the same from a screen.
const REPORT_ID_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ";
const REPORT_ID_LENGTH = 5;
// One a minute from one install, a few from one network (a household, a café).
const REPORT_INSTALL_PER_MINUTE = 1;
const REPORT_NETWORK_PER_MINUTE = 3;
const REPORT_POST_TIMEOUT_MS = 8000;
const DISCORD_SUPPRESS_EMBEDS = 1 << 2;

const OIDC_ISSUER = "https://token.actions.githubusercontent.com";
const OIDC_JWKS_URL = OIDC_ISSUER + "/.well-known/jwks";
const DISCORD_API = "https://discord.com/api/v10";
const DISCORD_AUTHORIZE = "https://discord.com/oauth2/authorize";
const GITHUB_API = "https://api.github.com";
const THEME_PAGE = "https://eltarras.github.io/scarlett/themes/view.html?id=";

const RSA = { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" };

// Sentences for makers.
const SAY = {
  signedOut: "You're signed out. Sign in with Discord again.",
  closed: "Uploading here isn't open to everyone yet. It opens soon.",
  notFound: "There is no submission with that ID on your account.",
  limitAccount: "You have sent as many themes as one account can today. You can send more tomorrow.",
  limitTotal: "The catalogue has taken as many themes as it can today. Try again tomorrow.",
  limitDrafts: "You have started as many uploads as one account can today. Try again tomorrow.",
  limitBytes: "You have uploaded as much as one account can in a day. Try again tomorrow, or send smaller screenshots.",
  limitChecks: "You have had as many full checks as one account can today. The quick check on the page still works.",
  limitChecksTotal: "The catalogue has run as many full checks as it can today. The quick check on the page still works.",
  invalid: "The request wasn't what the upload service expects. Reload the page and try again.",
  kind: "Only themes can be sent here.",
  fileName: "The theme file needs a name ending in .scarlett-theme or .zip.",
  themeTooLarge: "The theme file is larger than 1 MiB. A theme is a few KiB of JSON; zip only the theme's own folder.",
  shotCount: "Add one to five screenshots.",
  shotType: "Screenshots must be PNG or JPEG pictures.",
  shotTooLarge: "Each screenshot can be at most 2 MiB. Send a smaller picture, or save it as JPEG.",
  tags: "Pick at most four tags from the list.",
  source: "The source link must start with https:// and be at most 200 characters long.",
  confirm: "Tick the three confirmations before sending.",
  length: "The upload had no length. Reload the page and try again.",
  sizeMismatch: "The file isn't the size the page announced. Reload the page and try again.",
  pieceFailed: "The file couldn't be stored whole. Send it again in a moment.",
  piecePresent: "That file was already uploaded for this submission.",
  noSuchShot: "This submission doesn't have a screenshot with that number.",
  notDraft: "This submission was already sent.",
  missing: "A file is missing. Upload the theme and every screenshot, then send it again.",
  unreachable: "The catalogue couldn't be reached to start the checks. Try sending it again in a few minutes.",
  method: "That isn't something this address does.",
  notConfigured: "The upload service isn't set up yet.",
  unexpected: "Something went wrong on the upload service. Try again in a few minutes.",
  reportsOff: "Problem reports aren't set up on this service.",
  reportInvalid: "The report wasn't what the service expects.",
  reportTooLarge: "The report is larger than the service takes.",
  reportMinute: "A report was sent less than a minute ago. Wait a minute.",
  reportDay: "This install has sent as many reports as it can today.",
  reportTotal: "The service has taken as many reports as it can today.",
  reportUnreachable: "The report couldn't be posted. Try again later.",
};

// Module memory, kept between requests on the same isolate. Every entry has an expiry.
const memory = { jwks: null, appKey: null, install: null, ready: null, role: null };

// ---------------------------------------------------------------------------------------------------------------
// Entry point

const worker = {
  async fetch(request, env, ctx) {
    const c = context(request, env);
    const path = c.url.pathname;

    if (path === "/login" || path === "/callback") {
      return guard(c, () => (path === "/login" ? login(c) : callback(c)));
    }
    // From the app, not from a page: no CORS, no session.
    if (path === "/report") return guard(c, () => reportRoute(c));
    if (path === "/published" || path === "/declined" || path.startsWith("/intake/")) {
      return guard(c, () => workflowRoute(c));
    }
    if (request.method === "OPTIONS") return preflight(c);
    return withCors(await guard(c, () => pageRoute(c)), c);
  },
};

export default worker;

async function guard(c, handler) {
  try {
    return await handler();
  } catch (error) {
    if (error instanceof Refusal) return refusalResponse(error);
    // Only the error's kind is logged: messages can carry values.
    console.log("upload service: unexpected", error && error.name);
    return errorJson(500, "unexpected", SAY.unexpected);
  }
}

function context(request, env) {
  return {
    request,
    env,
    url: new URL(request.url),
    cfg: config(env),
    // All outgoing HTTP goes through here so the tests can play the other services.
    fetch: typeof env.__fetch === "function" ? env.__fetch : (input, init) => fetch(input, init),
    now: typeof env.__now === "function" ? () => env.__now() : () => Date.now(),
  };
}

function seconds(c) {
  return Math.floor(c.now() / 1000);
}

function config(env) {
  const text = (name) => (typeof env[name] === "string" && env[name].trim() !== "" ? env[name].trim() : DEFAULTS[name]);
  const count = (name) => {
    const value = Number.parseInt(text(name), 10);
    return Number.isSafeInteger(value) && value >= 0 ? value : Number.parseInt(DEFAULTS[name], 10);
  };
  const testers = new Set(
    (typeof env.TESTERS === "string" ? env.TESTERS : "").split(",").map((s) => s.trim()).filter((s) => DISCORD_ID_RE.test(s)),
  );
  const uploadPage = text("UPLOAD_PAGE").split("#")[0];
  const discordId = (name) => {
    const value = text(name);
    return typeof value === "string" && DISCORD_ID_RE.test(value) ? value : null;
  };
  return {
    open: env.OPEN === "true",
    testers,
    repository: text("REPOSITORY"),
    repositoryId: text("REPOSITORY_ID"),
    workflow: text("WORKFLOW"),
    publishWorkflow: text("PUBLISH_WORKFLOW"),
    declinedWorkflow: text("DECLINED_WORKFLOW"),
    guildId: discordId("DISCORD_GUILD_ID"),
    // Kept as written: one that is set but isn't an ID reads as set up wrong, rather than falling back to the name.
    creatorRoleId: text("CREATOR_ROLE_ID") ?? null,
    creatorRoleName: text("CREATOR_ROLE_NAME"),
    creatorRoleAt: text("CREATOR_ROLE_AT") === "listed" ? "listed" : "review",
    siteOrigin: text("SITE_ORIGIN").replace(/\/+$/, ""),
    uploadPage,
    indexUrl: text("INDEX_URL"),
    perAccount: count("DAILY_PER_ACCOUNT"),
    total: count("DAILY_TOTAL"),
    drafts: count("DAILY_DRAFTS"),
    minAgeDays: count("MIN_ACCOUNT_AGE_DAYS"),
    reportChannelId: discordId("REPORT_CHANNEL_ID"),
    reportsPerInstall: count("REPORTS_PER_INSTALL"),
    reportsPerNetwork: count("REPORTS_PER_NETWORK"),
    reportsTotal: count("REPORTS_TOTAL"),
  };
}

// A secret the service can't work without. An empty key would make every MAC forgeable, so it is refused.
function secret(c, name) {
  const value = c.env[name];
  if (typeof value !== "string" || value.length < 16) throw new Refusal(500, "not-configured", SAY.notConfigured);
  return value;
}

// ---------------------------------------------------------------------------------------------------------------
// Responses

class Refusal extends Error {
  constructor(status, code, message) {
    super(code);
    this.status = status;
    this.code = code;
    this.sentence = message;
  }
}

function refusalResponse(error) {
  return errorJson(error.status, error.code, error.sentence);
}

function json(status, value, headers = {}) {
  return new Response(JSON.stringify(value), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", ...headers },
  });
}

function errorJson(status, code, message) {
  return json(status, { error: code, message });
}

function empty(status) {
  return new Response(null, { status, headers: { "Cache-Control": "no-store" } });
}

// Only the configured origin, never the request's own Origin echoed back. No credentials: the session travels in
// the Authorization header, never in a cookie, so other sites can't ride on it.
function corsHeaders(c) {
  return {
    "Access-Control-Allow-Origin": c.cfg.siteOrigin,
    "Access-Control-Allow-Headers": "authorization, content-type",
    "Access-Control-Allow-Methods": "GET, POST, PUT, OPTIONS",
    "Vary": "Origin",
  };
}

function withCors(response, c) {
  const headers = new Headers(response.headers);
  for (const [name, value] of Object.entries(corsHeaders(c))) headers.set(name, value);
  return new Response(response.body, { status: response.status, headers });
}

function preflight(c) {
  const origin = c.request.headers.get("Origin");
  const method = c.request.headers.get("Access-Control-Request-Method");
  if (origin !== c.cfg.siteOrigin || !["GET", "POST", "PUT"].includes(method)) {
    return new Response(null, { status: 403, headers: { "Vary": "Origin" } });
  }
  return new Response(null, { status: 204, headers: { ...corsHeaders(c), "Access-Control-Max-Age": "600" } });
}

function redirect(location, extraHeaders = {}) {
  return new Response(null, { status: 302, headers: { Location: location, "Cache-Control": "no-store", ...extraHeaders } });
}

// ---------------------------------------------------------------------------------------------------------------
// Bytes, base64url, HMAC

const encoder = new TextEncoder();
const decoder = new TextDecoder();

function bytesToBase64url(bytes) {
  let text = "";
  for (let i = 0; i < bytes.length; i++) text += String.fromCharCode(bytes[i]);
  return btoa(text).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function base64urlToBytes(text) {
  if (typeof text !== "string" || !/^[A-Za-z0-9_-]*$/.test(text) || text.length % 4 === 1) return null;
  const padded = text.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((text.length + 3) % 4);
  try {
    const binary = atob(padded);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
    return bytes;
  } catch {
    return null;
  }
}

function base64ToBytes(text) {
  const binary = atob(text.replace(/\s+/g, ""));
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  return bytes;
}

function hex(bytes) {
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

function randomHex(byteCount) {
  return hex(crypto.getRandomValues(new Uint8Array(byteCount)));
}

async function hmac(key, message) {
  const cryptoKey = await crypto.subtle.importKey("raw", encoder.encode(key), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return new Uint8Array(await crypto.subtle.sign("HMAC", cryptoKey, encoder.encode(message)));
}

// Constant-time: the time taken depends only on the lengths, never on where the first difference is.
function constantTimeEqual(a, b) {
  if (!(a instanceof Uint8Array) || !(b instanceof Uint8Array) || a.length !== b.length) return false;
  let difference = 0;
  for (let i = 0; i < a.length; i++) difference |= a[i] ^ b[i];
  return difference === 0;
}

function parseJsonBytes(bytes) {
  if (!bytes) return null;
  try {
    const value = JSON.parse(decoder.decode(bytes));
    return value && typeof value === "object" && !Array.isArray(value) ? value : null;
  } catch {
    return null;
  }
}

async function readCappedText(request, cap) {
  const declared = request.headers.get("Content-Length");
  if (declared !== null && (!/^[0-9]+$/.test(declared) || Number(declared) > cap)) return null;
  if (!request.body) return "";
  const reader = request.body.getReader();
  const chunks = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.length;
    if (total > cap) {
      await reader.cancel();
      return null;
    }
    chunks.push(value);
  }
  const all = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    all.set(chunk, offset);
    offset += chunk.length;
  }
  return decoder.decode(all);
}

async function readJsonBody(request, cap) {
  const text = await readCappedText(request, cap);
  if (text === null) throw new Refusal(413, "too-large", SAY.invalid);
  try {
    const value = JSON.parse(text);
    if (value && typeof value === "object" && !Array.isArray(value)) return value;
  } catch {
    // falls through
  }
  throw new Refusal(400, "invalid", SAY.invalid);
}

// ---------------------------------------------------------------------------------------------------------------
// Session token: base64url(JSON) "." base64url(HMAC-SHA256(SESSION_KEY, first part))

async function makeSession(c, discordId, name) {
  const body = bytesToBase64url(encoder.encode(JSON.stringify({ v: 1, sub: discordId, name, exp: seconds(c) + SESSION_SECONDS })));
  return body + "." + bytesToBase64url(await hmac(secret(c, "SESSION_KEY"), body));
}

async function verifySession(c, token) {
  if (typeof token !== "string") return null;
  const parts = token.split(".");
  if (parts.length !== 2) return null;
  const [body, mac] = parts;
  const given = base64urlToBytes(mac);
  const expected = await hmac(secret(c, "SESSION_KEY"), body);
  if (!constantTimeEqual(given, expected)) return null;
  const claims = parseJsonBytes(base64urlToBytes(body));
  if (!claims || claims.v !== 1 || typeof claims.sub !== "string" || !DISCORD_ID_RE.test(claims.sub)) return null;
  if (typeof claims.name !== "string" || !Number.isSafeInteger(claims.exp) || claims.exp <= seconds(c)) return null;
  return { sub: claims.sub, name: claims.name, exp: claims.exp };
}

async function requireSession(c) {
  const match = /^Bearer ([A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)$/.exec(c.request.headers.get("Authorization") || "");
  const session = match ? await verifySession(c, match[1]) : null;
  if (!session) throw new Refusal(401, "signed-out", SAY.signedOut);
  return session;
}

async function ownerHash(c, discordId) {
  return hex(await hmac(secret(c, "OWNER_KEY"), "discord:" + discordId));
}

// Why an account may not upload, or null when it may. Testers always may. Everyone else may once OPEN is "true" and,
// when MIN_ACCOUNT_AGE_DAYS is set, once the account is that old. The age is read from the ID itself (a Discord ID
// starts with the time it was made), so Discord is asked for nothing more.
function barred(c, discordId) {
  if (c.cfg.testers.has(discordId)) return null;
  if (!c.cfg.open) return { error: "closed", message: SAY.closed };
  if (c.cfg.minAgeDays > 0 && accountAgeDays(c, discordId) < c.cfg.minAgeDays) {
    const days = c.cfg.minAgeDays === 1 ? "a day" : `${c.cfg.minAgeDays} days`;
    return { error: "too-new", message: `Your Discord account is too new to upload here. It can once it is ${days} old.` };
  }
  return null;
}

const DISCORD_EPOCH_MS = 1420070400000;

function accountAgeDays(c, discordId) {
  try {
    const made = Number(BigInt(discordId) >> 22n) + DISCORD_EPOCH_MS;
    return (c.now() - made) / (24 * 60 * 60 * 1000);
  } catch {
    return 0;
  }
}

// ---------------------------------------------------------------------------------------------------------------
// Sign-in with Discord

function callbackUrl(c) {
  return c.url.origin + "/callback";
}

function stateCookie(value, maxAge) {
  return `state=${value}; Max-Age=${maxAge}; HttpOnly; Secure; SameSite=Lax; Path=/callback`;
}

async function login(c) {
  if (c.request.method !== "GET") throw new Refusal(405, "method", SAY.method);
  const clientId = c.env.DISCORD_CLIENT_ID;
  if (typeof clientId !== "string" || !DISCORD_ID_RE.test(clientId)) throw new Refusal(500, "not-configured", SAY.notConfigured);
  const state = randomHex(16);
  // The least Discord gives: who the account is. Any Discord account may sign in.
  const scope = "identify";
  const target = new URL(DISCORD_AUTHORIZE);
  target.searchParams.set("response_type", "code");
  target.searchParams.set("client_id", clientId);
  target.searchParams.set("scope", scope);
  target.searchParams.set("redirect_uri", callbackUrl(c));
  target.searchParams.set("state", state);
  return redirect(target.toString(), { "Set-Cookie": stateCookie(state, STATE_SECONDS) });
}

function readCookie(request, name) {
  for (const part of (request.headers.get("Cookie") || "").split(";")) {
    const index = part.indexOf("=");
    if (index > 0 && part.slice(0, index).trim() === name) return part.slice(index + 1).trim();
  }
  return null;
}

async function callback(c) {
  if (c.request.method !== "GET") throw new Refusal(405, "method", SAY.method);
  // The only place the service redirects to, with only fixed words or our own token in the fragment.
  const back = (fragment) => redirect(c.cfg.uploadPage + "#" + fragment, { "Set-Cookie": stateCookie("", 0) });
  const params = c.url.searchParams;
  if (params.has("error")) return back("error=denied");

  // The state must match the cookie set by /login in this browser, so a sign-in can't be started by another site.
  const cookieState = readCookie(c.request, "state");
  const state = params.get("state");
  const code = params.get("code");
  if (!cookieState || !state || !/^[0-9a-f]{32}$/.test(cookieState)
      || !constantTimeEqual(encoder.encode(state), encoder.encode(cookieState)) || !code || code.length > 200) {
    return back("error=failed");
  }

  const accessToken = await discordExchange(c, code);
  if (!accessToken) return back("error=failed");
  try {
    const user = await discordGet(c, "/users/@me", accessToken);
    if (!user || user.status !== 200) return back("error=failed");
    const me = await user.json().catch(() => null);
    if (!me || typeof me.id !== "string" || !DISCORD_ID_RE.test(me.id)) return back("error=failed");
    const name = displayName(me);
    return back("session=" + (await makeSession(c, me.id, name)));
  } finally {
    // The access token is never kept: it is revoked as soon as the account is known.
    await discordRevoke(c, accessToken);
  }
}

function displayName(me) {
  const raw = typeof me.global_name === "string" && me.global_name.trim() ? me.global_name : me.username;
  const name = (typeof raw === "string" ? raw : "").replace(/[\u0000-\u001f\u007f-\u009f\u2028\u2029]/g, " ").trim();
  return Array.from(name).slice(0, 64).join("") || "Discord user";
}

async function discordExchange(c, code) {
  const form = new URLSearchParams({
    client_id: c.env.DISCORD_CLIENT_ID,
    client_secret: secret(c, "DISCORD_CLIENT_SECRET"),
    grant_type: "authorization_code",
    code,
    redirect_uri: callbackUrl(c),
  });
  try {
    const response = await c.fetch(DISCORD_API + "/oauth2/token", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: form.toString(),
    });
    if (response.status !== 200) return null;
    const value = await response.json();
    return typeof value.access_token === "string" && value.access_token ? value.access_token : null;
  } catch {
    return null;
  }
}

async function discordGet(c, path, accessToken) {
  try {
    return await c.fetch(DISCORD_API + path, { headers: { Authorization: "Bearer " + accessToken } });
  } catch {
    return null;
  }
}

async function discordRevoke(c, accessToken) {
  try {
    await c.fetch(DISCORD_API + "/oauth2/token/revoke", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({
        client_id: c.env.DISCORD_CLIENT_ID,
        client_secret: secret(c, "DISCORD_CLIENT_SECRET"),
        token: accessToken,
        token_type_hint: "access_token",
      }).toString(),
    });
  } catch {
    // The token expires on its own within a week; a failed revoke doesn't stop the sign-in.
  }
}

// ---------------------------------------------------------------------------------------------------------------
// Page-facing routes

async function pageRoute(c) {
  const method = c.request.method;
  const parts = c.url.pathname.split("/").slice(1);

  if (c.url.pathname === "/config") return method === "GET" ? configAnswer(c) : notAllowed();
  if (c.url.pathname === "/me") return method === "GET" ? me(c) : notAllowed();
  if (c.url.pathname === "/submissions") {
    if (method === "GET") return listSubmissions(c);
    if (method === "POST") return createSubmission(c);
    return notAllowed();
  }
  if (parts[0] === "submissions" && SUBMISSION_ID_RE.test(parts[1] || "")) {
    const id = parts[1];
    if (parts.length === 2) return method === "GET" ? readSubmission(c, id) : notAllowed();
    if (parts.length === 3 && parts[2] === "theme") return method === "PUT" ? putPiece(c, id, "theme", 0) : notAllowed();
    if (parts.length === 3 && parts[2] === "send") return method === "POST" ? send(c, id) : notAllowed();
    if (parts.length === 4 && parts[2] === "shots" && /^[1-9]$/.test(parts[3])) {
      return method === "PUT" ? putPiece(c, id, "shot", Number(parts[3])) : notAllowed();
    }
  }
  return errorJson(404, "not-found", SAY.method);
}

function notAllowed() {
  return errorJson(405, "method", SAY.method);
}

function configAnswer(c) {
  return json(200, {
    open: c.cfg.open,
    limits: { account: c.cfg.perAccount, total: c.cfg.total },
    caps: { theme: CAPS.theme, shot: CAPS.shot, shots: CAPS.shots },
    // Whether the page should mention the Creator role at all.
    creator_role: creatorSettings(c) !== null,
    // Whether POST /report has a bot and a channel to post to.
    reports: reportSettings(c) !== null,
  });
}

// The maker of a page request: signed in, and allowed to upload (everyone when OPEN, else only TESTERS). Checked on
// every route that reads or writes a submission, before anything is read from storage.
async function requireMaker(c) {
  const session = await requireSession(c);
  const bar = barred(c, session.sub);
  if (bar) throw new Refusal(403, bar.error, bar.message);
  return session;
}

async function me(c) {
  const session = await requireSession(c);
  // An account that isn't allowed costs no storage call at all.
  const bar = barred(c, session.sub);
  if (bar) return json(200, { name: session.name, left: 0, allowed: false, reason: bar.error, message: bar.message });
  const owner = await ownerHash(c, session.sub);
  const counts = await readCounts(c, [`sent:${owner}`, "sent:all"]);
  const left = Math.max(0, Math.min(c.cfg.perAccount - counts[`sent:${owner}`], c.cfg.total - counts["sent:all"]));
  return json(200, { name: session.name, left, allowed: true });
}

// --- Daily limits.
// The counts live in a D1 database (the binding DB). D1 runs one statement at a time and a batch is one transaction,
// so every request that raises a count sees a number no other request saw: with a limit of 3, exactly three of any
// number of simultaneous requests are let through. KV, where the files are, can't do that.
//
// A count is raised by one statement that only acts while the count stays within its limit, so no count ever passes
// its limit, not even for a moment. A request that needs several counts raises them one after the other, its own
// first and the catalogue's last, and lowers what it raised when a later one refuses: an account at its own limit
// never touches the count everyone shares. If a lowering is lost, a count stays too high, never too low.
//
// Names, per UTC day: "new:<owner>", "new:all" (uploads started); "bytes:<owner>", "bytes:all" (what their files
// may add up to); "sent:<owner>", "sent:all" (themes sent for review, the limits in DAILY_PER_ACCOUNT and
// DAILY_TOTAL); "check:<owner>", "check:all" (full checks that submit nothing).

// One account may start three times as many uploads as it may send themes (room for its full checks), and may have
// twice as many full checks. Uploads started by everyone are capped by DAILY_DRAFTS, which with the byte limits is
// what keeps the service inside Cloudflare's free plan for KV: an upload writes at most 6 keys (the theme and five
// screenshots) and they are deleted when its result arrives, so 150 uploads are at most 900 of the 1,000 writes and
// 900 of the 1,000 deletes a day. Raise DAILY_DRAFTS only with that sum. The records and counts are in D1, where a
// day's work is a few thousand of the 100,000 rows that may be written.
const DRAFTS_FACTOR = 3;
const CHECKS_FACTOR = 2;

function utcDay(c) {
  return new Date(c.now()).toISOString().slice(0, 10);
}

function database(c) {
  const db = c.env.DB;
  if (!db || typeof db.prepare !== "function" || typeof db.batch !== "function") {
    throw new Refusal(500, "not-configured", SAY.notConfigured);
  }
  return db;
}

// The tables are made on first use, and old days and old submissions are cleared, once a day for each running copy.
async function ready(c) {
  const db = database(c);
  const day = utcDay(c);
  if (memory.ready !== day) {
    const keep = new Date(c.now() - 2 * 24 * 60 * 60 * 1000).toISOString().slice(0, 10);
    await db.batch([
      db.prepare("CREATE TABLE IF NOT EXISTS counters (day TEXT NOT NULL, name TEXT NOT NULL, n INTEGER NOT NULL, PRIMARY KEY (day, name))"),
      db.prepare("CREATE TABLE IF NOT EXISTS submissions (id TEXT PRIMARY KEY, owner TEXT NOT NULL, created INTEGER NOT NULL, state TEXT NOT NULL, wait TEXT, body TEXT NOT NULL)"),
      db.prepare("CREATE INDEX IF NOT EXISTS submissions_owner ON submissions (owner, created)"),
      db.prepare("CREATE TABLE IF NOT EXISTS pieces (id TEXT NOT NULL, piece TEXT NOT NULL, taken INTEGER NOT NULL, made INTEGER NOT NULL, PRIMARY KEY (id, piece))"),
      // Never cleared: it holds only owner hashes, and a role given once is never asked for again.
      db.prepare("CREATE TABLE IF NOT EXISTS roles (owner TEXT PRIMARY KEY, state TEXT NOT NULL, tried INTEGER NOT NULL)"),
      db.prepare("DELETE FROM counters WHERE day < ?").bind(keep),
      db.prepare("DELETE FROM submissions WHERE created < ?").bind(seconds(c) - RECORD_SECONDS),
      db.prepare("DELETE FROM pieces WHERE made < ?").bind(seconds(c) - 2 * BYTES_SECONDS),
    ]);
    memory.ready = day;
  }
  return { db, day };
}

function marks(count) {
  return Array(count).fill("?").join(", ");
}

// Raises one count by `by` if that keeps it within its limit. True when it was raised.
async function raise(db, day, name, limit, by) {
  if (!(by > 0) || !(limit >= by)) return false;
  const results = await db.batch([
    db.prepare("INSERT OR IGNORE INTO counters (day, name, n) VALUES (?, ?, 0)").bind(day, name),
    db.prepare("UPDATE counters SET n = n + ? WHERE day = ? AND name = ? AND n + ? <= ? RETURNING n").bind(by, day, name, by, limit),
  ]);
  const rows = results[1] && Array.isArray(results[1].results) ? results[1].results : [];
  return rows.length === 1;
}

// Raises every count in wants ([{ name, limit, by }], by is 1 when left out), in that order, all or none. Gives
// { ok: true, day, raised } or, at the first count that has no room, { ok: false, over: name } with the earlier ones
// lowered again.
async function consume(c, wants) {
  const { db, day } = await ready(c);
  const raised = [];
  try {
    for (const want of wants) {
      const by = want.by === undefined ? 1 : want.by;
      if (!(await raise(db, day, want.name, want.limit, by))) {
        await giveBack(c, day, raised);
        return { ok: false, over: want.name };
      }
      raised.push({ name: want.name, by });
    }
  } catch (error) {
    await giveBack(c, day, raised);
    throw error;
  }
  return { ok: true, day, raised };
}

// Lowers counts again ([{ name, by }]), after a refusal or when what they were raised for didn't happen.
async function giveBack(c, day, raised) {
  if (!raised.length) return;
  try {
    const db = database(c);
    await db.batch(raised.map((item) =>
      db.prepare("UPDATE counters SET n = MAX(n - ?, 0) WHERE day = ? AND name = ?").bind(item.by, day, item.name)));
  } catch {
    console.log("upload service: a count couldn't be lowered again");
  }
}

// Today's counts for names, as { name: number }.
async function readCounts(c, names) {
  const { db, day } = await ready(c);
  const found = await db.prepare(`SELECT name, n FROM counters WHERE day = ? AND name IN (${marks(names.length)})`)
    .bind(day, ...names).all();
  const counts = Object.fromEntries(names.map((name) => [name, 0]));
  for (const row of Array.isArray(found.results) ? found.results : []) {
    if (Number.isSafeInteger(row.n) && row.n > 0) counts[row.name] = row.n;
  }
  return counts;
}

// ---------------------------------------------------------------------------------------------------------------
// Submissions

// --- Creating a submission

function validateSubmission(body) {
  if (body.kind !== "theme") throw new Refusal(400, "invalid", SAY.kind);

  const file = body.file;
  if (!file || typeof file !== "object" || typeof file.name !== "string" || !isSize(file.size)) {
    throw new Refusal(400, "invalid", SAY.invalid);
  }
  if (file.name.length > 128 || /[\u0000-\u001f\u007f/\\]/.test(file.name)) throw new Refusal(400, "invalid", SAY.fileName);
  if (!/^[^.].*\.(scarlett-theme|zip)$/i.test(file.name)) throw new Refusal(415, "wrong-type", SAY.fileName);
  if (file.size > CAPS.theme) throw new Refusal(413, "too-large", SAY.themeTooLarge);

  const checkOnly = body.check_only === undefined ? false : body.check_only;
  if (typeof checkOnly !== "boolean") throw new Refusal(400, "invalid", SAY.invalid);

  // A check needs no screenshots; a submission needs one to five.
  const shots = body.shots === undefined && checkOnly ? [] : body.shots;
  if (!Array.isArray(shots) || shots.length > CAPS.shots || (shots.length < 1 && !checkOnly)) {
    throw new Refusal(400, "invalid", SAY.shotCount);
  }
  for (const shot of shots) {
    if (!shot || typeof shot !== "object" || !isSize(shot.size)) throw new Refusal(400, "invalid", SAY.invalid);
    if (!SHOT_TYPES.includes(shot.type)) throw new Refusal(415, "wrong-type", SAY.shotType);
    if (shot.size > CAPS.shot) throw new Refusal(413, "too-large", SAY.shotTooLarge);
  }

  const tags = body.tags === undefined ? [] : body.tags;
  if (!Array.isArray(tags) || tags.length > MAX_TAGS || new Set(tags).size !== tags.length
      || !tags.every((tag) => typeof tag === "string" && TAGS.includes(tag))) {
    throw new Refusal(400, "invalid", SAY.tags);
  }

  const source = body.source === undefined || body.source === null ? "" : body.source;
  if (typeof source !== "string" || !validSource(source)) throw new Refusal(400, "invalid", SAY.source);

  const confirm = body.confirm && typeof body.confirm === "object" ? body.confirm : {};
  const confirmed = confirm.own === true && confirm.names === true && confirm.rules === true;
  if (!checkOnly && !confirmed) throw new Refusal(400, "invalid", SAY.confirm);

  // Only the validated fields are kept; anything else in the body is dropped.
  return {
    kind: "theme",
    file: { name: file.name, size: file.size },
    shots: shots.map((shot) => ({ type: shot.type, size: shot.size })),
    tags: [...tags],
    source,
    check_only: checkOnly,
    confirm: { own: confirm.own === true, names: confirm.names === true, rules: confirm.rules === true },
  };
}

function isSize(value) {
  return Number.isSafeInteger(value) && value > 0;
}

function validSource(source) {
  if (source === "") return true;
  if (source.length > MAX_SOURCE_LENGTH || !source.startsWith("https://") || /[\s\u0000-\u001f\u007f<>"`]/.test(source)) {
    return false;
  }
  try {
    return new URL(source).protocol === "https:";
  } catch {
    return false;
  }
}

async function createSubmission(c) {
  const session = await requireMaker(c);
  const submission = validateSubmission(await readJsonBody(c.request, JSON_BODY_CAP));

  // The counts are raised before anything is stored, so a request over a limit writes nothing at all. What is
  // counted here is uploads started; the limits on themes sent are counted when one is sent.
  const owner = await ownerHash(c, session.sub);
  const mine = `new:${owner}`;
  const bytes = submission.file.size + submission.shots.reduce((sum, shot) => sum + shot.size, 0);
  const taken = await consume(c, [
    { name: mine, limit: c.cfg.perAccount * DRAFTS_FACTOR },
    { name: `bytes:${owner}`, limit: ACCOUNT_BYTES, by: bytes },
    { name: "new:all", limit: c.cfg.drafts },
    { name: "bytes:all", limit: DAY_BYTES, by: bytes },
  ]);
  if (!taken.ok) {
    const say = taken.over === mine ? SAY.limitDrafts : taken.over === `bytes:${owner}` ? SAY.limitBytes : SAY.limitTotal;
    throw new Refusal(429, "limit", say);
  }

  const now = seconds(c);
  const id = randomHex(16);
  const record = {
    v: 1,
    id,
    owner,
    ...submission,
    state: "draft",
    entry: null,
    version: null,
    report: null,
    pull: null,
    run: null,
    created: now,
    sent: null,
    updated: now,
  };
  // One row in D1. The files add one KV write each.
  try {
    await putRecord(c, record);
  } catch (error) {
    await giveBack(c, taken.day, taken.raised);
    throw error;
  }
  return json(201, { id });
}

// --- The records, in D1. One row a submission; "wait" is "<entry>@<version>" while its pull request is open.

function waitOf(record) {
  return record.state === "review" && record.entry && record.version ? `${record.entry}@${record.version}` : null;
}

// The text each record was read or written as. A record is changed only if the stored text is still this one.
const storedAs = new WeakMap();

async function putRecord(c, record) {
  const { db } = await ready(c);
  const body = JSON.stringify(record);
  await db.prepare("INSERT INTO submissions (id, owner, created, state, wait, body) VALUES (?, ?, ?, ?, ?, ?)")
    .bind(record.id, record.owner, record.created, record.state, waitOf(record), body).run();
  storedAs.set(record, body);
}

// Writes the record only if the stored one is still in state `from` and still reads as it did when this request
// read it. True when it was written: of two requests that both try the same step, one gets true.
async function moveRecord(c, record, from) {
  const { db } = await ready(c);
  const body = JSON.stringify(record);
  const was = storedAs.get(record);
  const done = was === undefined
    ? await db.prepare("UPDATE submissions SET state = ?, wait = ?, body = ? WHERE id = ? AND state = ? RETURNING id")
      .bind(record.state, waitOf(record), body, record.id, from).all()
    : await db.prepare("UPDATE submissions SET state = ?, wait = ?, body = ? WHERE id = ? AND state = ? AND body = ? RETURNING id")
      .bind(record.state, waitOf(record), body, record.id, from, was).all();
  const moved = Array.isArray(done.results) && done.results.length === 1;
  if (moved) storedAs.set(record, body);
  return moved;
}

function parseRecord(c, text) {
  try {
    const record = JSON.parse(text);
    // Kept for 30 days; the daily clearing may come a little later than that.
    if (!record || !Number.isSafeInteger(record.created) || record.created + RECORD_SECONDS < seconds(c)) return null;
    storedAs.set(record, text);
    return record;
  } catch {
    return null;
  }
}

async function getRecord(c, id) {
  if (!SUBMISSION_ID_RE.test(id)) return null;
  const { db } = await ready(c);
  const found = await db.prepare("SELECT body FROM submissions WHERE id = ?").bind(id).all();
  const row = Array.isArray(found.results) ? found.results[0] : null;
  return row && typeof row.body === "string" ? parseRecord(c, row.body) : null;
}

// Someone else's submission answers exactly as a missing one, so IDs can't be probed.
async function ownRecord(c, session, id) {
  const record = await getRecord(c, id);
  const owner = await ownerHash(c, session.sub);
  if (!record || typeof record.owner !== "string"
      || !constantTimeEqual(encoder.encode(record.owner), encoder.encode(owner))) {
    throw new Refusal(404, "not-found", SAY.notFound);
  }
  return record;
}

// --- Uploading the files

function pieceKey(id, piece, number) {
  return piece === "theme" ? `sub/${id}/theme` : `sub/${id}/shot/${number}`;
}

async function putPiece(c, id, piece, number) {
  const session = await requireMaker(c);
  const record = await ownRecord(c, session, id);
  if (record.state !== "draft") throw new Refusal(409, "already-sent", SAY.notDraft);

  let declared;
  let type;
  if (piece === "theme") {
    declared = record.file.size;
    type = "application/octet-stream";
  } else {
    const shot = record.shots[number - 1];
    if (!shot) throw new Refusal(404, "not-found", SAY.noSuchShot);
    declared = shot.size;
    type = shot.type;
    const sent = (c.request.headers.get("Content-Type") || "").split(";")[0].trim().toLowerCase();
    if (sent !== type) throw new Refusal(415, "wrong-type", SAY.shotType);
  }

  // The size is announced in the header, and the body is held to exactly that many bytes on its way into storage:
  // a body that is longer or shorter fails the write. The bytes themselves are never read here.
  const length = c.request.headers.get("Content-Length");
  if (length === null || !/^[0-9]{1,10}$/.test(length) || !c.request.body) throw new Refusal(400, "invalid", SAY.length);
  const size = Number(length);
  if (size > (piece === "theme" ? CAPS.theme : CAPS.shot)) {
    throw new Refusal(413, "too-large", piece === "theme" ? SAY.themeTooLarge : SAY.shotTooLarge);
  }
  if (size !== declared) throw new Refusal(400, "invalid", SAY.sizeMismatch);

  // Each piece is written once, which keeps the writes per submission bounded. The piece is claimed in D1 first, so
  // of two requests with the same piece at the same moment one writes; the claim is let go if the write fails. A
  // request that is cut off (the client went away) can't let go: its claim can be taken again once it is five
  // minutes old, longer than any upload here lasts, and only if the piece isn't in storage after all.
  const name = piece === "theme" ? "theme" : `shot/${number}`;
  const key = pieceKey(id, piece, number);
  const claimed = await claimPiece(c, id, name);
  if (claimed === null) throw new Refusal(409, "already-sent", SAY.piecePresent);
  const stored = await c.env.STORE.getWithMetadata(key, { type: "stream" });
  if (stored && stored.value !== null) {
    await cancelStream(stored.value);
    await markPiece(c, id, name, "stored");
    throw new Refusal(409, "already-sent", SAY.piecePresent);
  }
  const exact = exactLength(size);
  const piped = c.request.body.pipeTo(exact.writable).catch(() => {});
  try {
    await c.env.STORE.put(key, exact.readable, { expirationTtl: BYTES_SECONDS, metadata: { type, size } });
    await piped;
  } catch (error) {
    await markPiece(c, id, name, "free", claimed);
    console.log("upload service: a file wasn't stored", error && error.name);
    throw new Refusal(502, "storage", SAY.pieceFailed);
  }
  await markPiece(c, id, name, "stored");
  return empty(204);
}

// A stream that passes on exactly `size` bytes and fails when its source has more or fewer. Cloudflare's own
// FixedLengthStream where there is one (it also tells KV the length ahead); the same promise kept by counting
// elsewhere.
function exactLength(size) {
  if (typeof globalThis.FixedLengthStream === "function") return new globalThis.FixedLengthStream(size);
  let seen = 0;
  return new TransformStream({
    transform(chunk, controller) {
      seen += chunk.byteLength;
      if (seen > size) throw new TypeError("more bytes than announced");
      controller.enqueue(chunk);
    },
    flush() {
      if (seen !== size) throw new TypeError("fewer bytes than announced");
    },
  });
}

// A piece's row in `pieces`: taken 0 is free, 1 is being written since `made`, 2 is stored.
//
// Takes the piece for this request: the time of the claim, or null when another request has it or it is stored. A
// claim that has stood for CLAIM_STALE_SECONDS without ending is taken over.
async function claimPiece(c, id, name) {
  const { db } = await ready(c);
  const now = seconds(c);
  const results = await db.batch([
    db.prepare("INSERT OR IGNORE INTO pieces (id, piece, taken, made) VALUES (?, ?, 0, ?)").bind(id, name, now),
    db.prepare("UPDATE pieces SET taken = 1, made = ? WHERE id = ? AND piece = ? AND (taken = 0 OR (taken = 1 AND made <= ?)) RETURNING piece")
      .bind(now, id, name, now - CLAIM_STALE_SECONDS),
  ]);
  const rows = results[1] && Array.isArray(results[1].results) ? results[1].results : [];
  return rows.length === 1 ? now : null;
}

// Ends a claim: "stored" for good, or "free" again, which only the claim made at `claimed` may do (a claim that
// was taken over in the meantime is no longer this request's to let go). A failure here is lived with: a stored
// piece left as "being written" is found in storage by the next request, a free one left so frees itself with time.
async function markPiece(c, id, name, how, claimed) {
  try {
    const db = database(c);
    if (how === "stored") await db.prepare("UPDATE pieces SET taken = 2 WHERE id = ? AND piece = ?").bind(id, name).run();
    else await db.prepare("UPDATE pieces SET taken = 0 WHERE id = ? AND piece = ? AND taken = 1 AND made = ?").bind(id, name, claimed).run();
  } catch {
    console.log("upload service: a file's claim couldn't be ended");
  }
}

async function cancelStream(value) {
  if (value && typeof value.cancel === "function") {
    try {
      await value.cancel();
    } catch {
      // nothing to do
    }
  }
}

// --- Sending

async function send(c, id) {
  const session = await requireMaker(c);
  const record = await ownRecord(c, session, id);
  if (record.state !== "draft") throw new Refusal(409, "already-sent", SAY.notDraft);

  // Every piece must be there with the announced size. Reads are cheap on KV; nothing is read into memory.
  const wanted = [{ key: pieceKey(id, "theme"), size: record.file.size }];
  record.shots.forEach((shot, index) => wanted.push({ key: pieceKey(id, "shot", index + 1), size: shot.size }));
  for (const piece of wanted) {
    const found = await c.env.STORE.getWithMetadata(piece.key, { type: "stream" });
    const present = found && found.value !== null && found.metadata && found.metadata.size === piece.size;
    if (found) await cancelStream(found.value);
    if (!present) throw new Refusal(409, "missing", SAY.missing);
  }

  // The submission is taken first: its record goes from "draft" to "sending" only if it is still as this request
  // read it, so however many requests ask, on whichever day, one goes on. Everything below hands it back if it
  // doesn't end in "checking". One that is cut off in between stays "sending" and is never started a second time:
  // it reads as failed, and the theme is uploaded again.
  let now = seconds(c);
  Object.assign(record, { state: "sending", updated: now });
  if (!(await moveRecord(c, record, "draft"))) throw new Refusal(409, "already-sent", SAY.notDraft);
  const handBack = async () => {
    Object.assign(record, { state: "draft", updated: seconds(c) });
    try {
      await moveRecord(c, record, "sending");
    } catch {
      console.log("upload service: a submission couldn't be handed back");
    }
  };

  // The limits are counted here, where a theme with all its files is really sent. A full check that submits nothing
  // has its own, wider limits and doesn't count against the themes the catalogue takes in a day.
  const kind = record.check_only === true ? "check" : "sent";
  const factor = record.check_only === true ? CHECKS_FACTOR : 1;
  const mine = `${kind}:${record.owner}`;
  let taken;
  try {
    taken = await consume(c, [
      { name: mine, limit: c.cfg.perAccount * factor },
      { name: `${kind}:all`, limit: c.cfg.total * factor },
    ]);
  } catch (error) {
    await handBack();
    throw error;
  }
  if (!taken.ok) {
    await handBack();
    if (taken.over === mine) {
      throw new Refusal(429, "limit", record.check_only === true ? SAY.limitChecks : SAY.limitAccount);
    }
    throw new Refusal(429, "limit", record.check_only === true ? SAY.limitChecksTotal : SAY.limitTotal);
  }

  // A GitHub error leaves it a draft that can be sent again: the counts raised for it are lowered again.
  let started;
  try {
    started = await startWorkflow(c, id);
  } catch (error) {
    await giveBack(c, taken.day, taken.raised);
    await handBack();
    if (error instanceof Refusal) throw error;
    console.log("upload service: starting the workflow failed", error && error.name);
    throw new Refusal(502, "unavailable", SAY.unreachable);
  }
  now = seconds(c);
  Object.assign(record, { state: "checking", sent: now, updated: now, run: started.url, run_id: started.id });
  await moveRecord(c, record, "sending");
  return json(202, { id, state: "checking" });
}

// --- Reading

// Every stored state reads as itself ("declined" too), but for a send in progress and a run that never answered.
function statusOf(c, record) {
  // A send in progress reads as checking: the checks start a moment later. One still "sending" after two minutes
  // was cut off, and reads as failed.
  let state = record.state;
  if (state === "sending") state = seconds(c) - record.updated > SENDING_STALE_SECONDS ? "failed" : "checking";
  // A run that never reported back reads as failed: the checks couldn't finish.
  if (state === "checking" && Number.isSafeInteger(record.sent) && seconds(c) - record.sent > CHECKING_TIMEOUT_SECONDS) {
    state = "failed";
  }
  return {
    id: record.id,
    state,
    check_only: record.check_only === true,
    entry: record.entry ?? null,
    version: record.version ?? null,
    report: record.report ?? null,
    pull: record.pull ?? null,
    run: record.run ?? null,
    updated: record.updated,
  };
}

async function readSubmission(c, id) {
  const session = await requireMaker(c);
  return json(200, statusOf(c, await ownRecord(c, session, id)));
}

async function listSubmissions(c) {
  const session = await requireMaker(c);
  const owner = await ownerHash(c, session.sub);
  // One query, the newest first. Nothing is listed from KV.
  const { db } = await ready(c);
  const found = await db.prepare("SELECT body FROM submissions WHERE owner = ? ORDER BY created DESC, id LIMIT ?")
    .bind(owner, LIST_LIMIT).all();
  const records = (Array.isArray(found.results) ? found.results : []).map((row) => parseRecord(c, row.body))
    .filter((record) => record && record.owner === owner);
  const submissions = records.map((record) => statusOf(c, record));
  return json(200, { submissions, creator: await creatorRole(c, session, owner, records) });
}

// ---------------------------------------------------------------------------------------------------------------
// The Creator role in Scarlett's Discord server
//
// A maker whose theme reached review (or, with CREATOR_ROLE_AT "listed", the catalogue) is given the role by the bot.
// It happens here, when the maker's list is read, because only a signed-in request has the Discord ID, and it is
// never stored. What is stored is how the last try for an owner hash ended, in `roles`; "given" is asked for once.
// The role is never taken away.

// The settings, or null when the feature is off: it needs a bot token and the server's ID. The token isn't one the
// service needs to work, so a missing one turns the feature off instead of refusing.
function creatorSettings(c) {
  const token = typeof c.env.DISCORD_BOT_TOKEN === "string" ? c.env.DISCORD_BOT_TOKEN.trim() : "";
  if (token.length < 16 || !c.cfg.guildId) return null;
  return {
    token,
    guild: c.cfg.guildId,
    roleId: c.cfg.creatorRoleId,
    roleName: c.cfg.creatorRoleName,
    states: c.cfg.creatorRoleAt === "listed" ? ["listed"] : ["review", "listed"],
  };
}

// What the page is told: "given", "join" (it qualifies but the account isn't in the server), or null. Nothing in
// here may fail the list: on any error the list answers as it would without the feature.
async function creatorRole(c, session, owner, records) {
  const settings = creatorSettings(c);
  if (!settings) return null;
  try {
    return await creatorStep(c, settings, session, owner, records);
  } catch (error) {
    console.log("upload service: creator role unexpected", error && error.name);
    return null;
  }
}

async function creatorStep(c, settings, session, owner, records) {
  const { db } = await ready(c);
  const found = await db.prepare("SELECT state, tried FROM roles WHERE owner = ?").bind(owner).all();
  const row = Array.isArray(found.results) && found.results[0] ? found.results[0] : null;
  if (row && row.state === "given") return "given";

  // The list holds the newest ten only. Before the first try an older qualifying upload is looked for too; after it,
  // the list alone decides, which keeps every later read to the one query above.
  let qualifies = records.some((record) => settings.states.includes(record.state));
  if (!qualifies && !row) {
    const states = marks(settings.states.length);
    const older = await db.prepare(`SELECT 1 FROM submissions WHERE owner = ? AND state IN (${states}) LIMIT 1`)
      .bind(owner, ...settings.states).all();
    qualifies = Array.isArray(older.results) && older.results.length > 0;
  }
  if (!qualifies) return null;

  const wait = row ? ROLE_RETRY_SECONDS[row.state] : undefined;
  const due = !row || !Number.isSafeInteger(row.tried) || wait === undefined || seconds(c) - row.tried >= wait;
  if (!due) return row.state === "absent" ? "join" : null;
  if (!DISCORD_ID_RE.test(session.sub)) return null;

  const { outcome, status } = await giveRole(c, settings, session.sub);
  // Only the kind of the outcome: never the token, the account, the owner hash or an address holding the account.
  console.log("upload service: creator role", outcome, status);
  await db.prepare("INSERT INTO roles (owner, state, tried) VALUES (?, ?, ?) "
    + "ON CONFLICT (owner) DO UPDATE SET state = excluded.state, tried = excluded.tried")
    .bind(owner, outcome, seconds(c)).run();
  return outcome === "given" ? "given" : outcome === "absent" ? "join" : null;
}

// Gives the role: { outcome, status }, the outcome one of "given", "absent", "failed", "misconfigured" and the status
// Discord's HTTP status, or 0 when there was none.
async function giveRole(c, settings, discordId) {
  const role = await creatorRoleId(c, settings);
  if (!role.id) return { outcome: role.outcome, status: role.status };
  const answer = await discordBot(c, settings, "PUT", `/guilds/${settings.guild}/members/${discordId}/roles/${role.id}`);
  if (!answer) return { outcome: "failed", status: 0 };
  const status = answer.status;
  if (status >= 200 && status < 300) return { outcome: "given", status };
  const code = answer.body && answer.body.code;
  if (status === 404 && (code === DISCORD_UNKNOWN_MEMBER || code === DISCORD_UNKNOWN_USER)) {
    return { outcome: "absent", status };
  }
  // 429 and Discord's own faults pass; any other refusal (a token without the permission, a role above the bot's, an
  // unknown role or server) needs the owner.
  if (status === 429 || status >= 500 || status < 400) return { outcome: "failed", status };
  return { outcome: "misconfigured", status };
}

// The role's ID: CREATOR_ROLE_ID, or the one role in the server named CREATOR_ROLE_NAME. A name is looked up with the
// bot token and kept in memory for an hour; a lookup that failed is kept for a minute, so it isn't made on every
// request. Gives { id } or { id: null, outcome, status }.
async function creatorRoleId(c, settings) {
  if (settings.roleId !== null) {
    if (DISCORD_ID_RE.test(settings.roleId)) return { id: settings.roleId };
    return { id: null, outcome: "misconfigured", status: 0 };
  }
  const key = settings.guild + "|" + settings.roleName;
  const cached = memory.role;
  if (cached && cached.key === key && cached.until > c.now()) return cached.found;

  let found;
  const answer = await discordBot(c, settings, "GET", `/guilds/${settings.guild}/roles`);
  const status = answer ? answer.status : 0;
  if (!answer || status === 429 || status >= 500) found = { id: null, outcome: "failed", status };
  else if (status !== 200 || !Array.isArray(answer.body)) found = { id: null, outcome: "misconfigured", status };
  else {
    // Two roles with the name, or none, can't be told apart from a mistake: the owner names the role by ID instead.
    const named = answer.body.filter((role) => role && role.name === settings.roleName && typeof role.id === "string");
    found = named.length === 1 && DISCORD_ID_RE.test(named[0].id)
      ? { id: named[0].id } : { id: null, outcome: "misconfigured", status: answer.status };
  }
  const keep = found.id ? ROLE_NAME_SECONDS : ROLE_NAME_RETRY_SECONDS;
  memory.role = { key, found, until: c.now() + keep * 1000 };
  return found;
}

// One call to Discord's API as the bot, cut off after four seconds: { status, body } with the JSON body or null, or
// null when Discord couldn't be reached in time.
async function discordBot(c, settings, method, path) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), DISCORD_BOT_TIMEOUT_MS);
  try {
    const response = await c.fetch(DISCORD_API + path, {
      method,
      headers: {
        Authorization: "Bot " + settings.token,
        "User-Agent": `DiscordBot (https://github.com/${c.cfg.repository}, 1)`,
        ...(method === "PUT" ? { "X-Audit-Log-Reason": "Uploaded a theme" } : {}),
      },
      // An empty body, so the PUT goes out with Content-Length: 0, which Discord wants.
      body: method === "PUT" ? "" : undefined,
      signal: controller.signal,
    });
    const text = response.status === 204 ? "" : await readCappedText(response, DISCORD_BODY_CAP);
    let body = null;
    try {
      body = text ? JSON.parse(text) : null;
    } catch {
      // A body that isn't JSON is read by its status alone.
    }
    return { status: response.status, body };
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

// ---------------------------------------------------------------------------------------------------------------
// Problem reports from the app
//
// Settings → Updates and about → Report a problem in Scarlett sends one report: the kind of problem, the player's line,
// the version, channel, device and Windows build, and the report itself (those facts and the end of the log, scrubbed
// on the device and shown to the player before they press Send). It is posted at once to a private channel as one
// message with the report attached as a file, and the answer is its ID. Nothing of it is stored: what is written is
// the day's counts, named by keyed hashes of the install's random key and of the network address, cleared with the
// other counts after two days. The log line for a report is its ID and how the post went.

// Where a report is posted, or null when reports are off. REPORT_WEBHOOK_URL (a secret: the channel's webhook, so the
// posts come from a name of their own) comes first; without it, the bot token and REPORT_CHANNEL_ID.
function reportSettings(c) {
  const hook = typeof c.env.REPORT_WEBHOOK_URL === "string" ? c.env.REPORT_WEBHOOK_URL.trim() : "";
  if (hook) {
    const m = REPORT_WEBHOOK_RE.exec(hook);
    // Rebuilt from its two parts, so a pasted query string or another host never reaches the post.
    return m ? { url: `${DISCORD_API}/webhooks/${m[1]}/${m[2]}?wait=true` } : null;
  }
  const token = typeof c.env.DISCORD_BOT_TOKEN === "string" ? c.env.DISCORD_BOT_TOKEN.trim() : "";
  if (token.length < 16 || !c.cfg.reportChannelId) return null;
  return { url: `${DISCORD_API}/channels/${c.cfg.reportChannelId}/messages`, token };
}

// A Discord webhook address as Discord gives it: its ID and its token.
const REPORT_WEBHOOK_RE = /^https:\/\/(?:ptb\.|canary\.)?discord(?:app)?\.com\/api\/(?:v\d+\/)?webhooks\/(\d{15,25})\/([A-Za-z0-9_-]{20,200})\/?$/;

async function reportRoute(c) {
  if (c.request.method !== "POST") return notAllowed();
  const settings = reportSettings(c);
  if (!settings) throw new Refusal(503, "not-configured", SAY.reportsOff);
  const text = await readCappedText(c.request, REPORT_BODY_CAP);
  if (text === null) throw new Refusal(413, "too-large", SAY.reportTooLarge);
  let body = null;
  try {
    body = JSON.parse(text);
  } catch {
    // read as invalid below
  }
  const report = validateReport(body);

  // Counted before the post, so two sends at the same moment can't both pass a limit of one; given back when the post
  // fails, so the player can send it again at once.
  const ownerKey = secret(c, "OWNER_KEY");
  const install = (await hmac(ownerKey, "report-install:" + report.install)).slice(0, 32);
  const network = (await hmac(ownerKey, "report-network:" + (c.request.headers.get("CF-Connecting-IP") || "unknown"))).slice(0, 32);
  const minute = Math.floor(c.now() / 60000);
  const counted = await consume(c, [
    { name: `rmin:${install}:${minute}`, limit: REPORT_INSTALL_PER_MINUTE },
    { name: `rminnet:${network}:${minute}`, limit: REPORT_NETWORK_PER_MINUTE },
    { name: `report:${install}`, limit: c.cfg.reportsPerInstall },
    { name: `reportnet:${network}`, limit: c.cfg.reportsPerNetwork },
    { name: "report:all", limit: c.cfg.reportsTotal },
  ]);
  if (!counted.ok) {
    const over = counted.over;
    const [code, message, wait] = over.startsWith("rmin")
      ? ["limit-minute", SAY.reportMinute, 60 - Math.floor((c.now() / 1000) % 60)]
      : over === "report:all"
        ? ["limit-total", SAY.reportTotal, secondsToNextDay(c)]
        : ["limit-day", SAY.reportDay, secondsToNextDay(c)];
    return json(429, { error: code, message }, { "Retry-After": String(wait) });
  }

  const id = reportId();
  const status = await postReport(c, settings, report, id);
  // Only the ID and Discord's status: never the report, the player's line or a hash.
  console.log("upload service: report", id, status);
  if (status < 200 || status >= 300) {
    await giveBack(c, counted.day, counted.raised);
    return errorJson(502, "unreachable", SAY.reportUnreachable);
  }
  return json(200, { id });
}

function secondsToNextDay(c) {
  const now = c.now();
  const next = new Date(now);
  next.setUTCHours(24, 0, 0, 0);
  return Math.max(1, Math.ceil((next.getTime() - now) / 1000));
}

// The request's fields as the post uses them, or a 400. Text fields are one line, without control characters.
function validateReport(body) {
  const invalid = () => new Refusal(400, "invalid", SAY.reportInvalid);
  if (!body || typeof body !== "object" || Array.isArray(body) || body.v !== 1) throw invalid();
  const { install, category, line, version, channel, device, windows, report } = body;
  if (typeof install !== "string" || !REPORT_INSTALL_RE.test(install)) throw invalid();
  if (typeof category !== "string" || !Object.hasOwn(REPORT_CATEGORIES, category)) throw invalid();
  if (typeof line !== "string" || Array.from(line).length > REPORT_LINE_LENGTH) throw invalid();
  if (typeof version !== "string" || version.length > MAX_VERSION_LENGTH || !VERSION_RE.test(version)) throw invalid();
  if (channel !== "stable" && channel !== "experimental") throw invalid();
  if (typeof device !== "string" || device.trim() === "" || Array.from(device).length > 100) throw invalid();
  if (typeof windows !== "string" || windows.trim() === "" || Array.from(windows).length > 60) throw invalid();
  if (typeof report !== "string" || !report.startsWith(REPORT_HEAD)) throw invalid();
  // A character is at most three bytes: most reports are counted without encoding them (the free plan's CPU time).
  if (report.length > REPORT_TEXT_CAP || (report.length * 3 > REPORT_TEXT_CAP && encoder.encode(report).length > REPORT_TEXT_CAP)) {
    throw new Refusal(413, "too-large", SAY.reportTooLarge);
  }
  return { install, category, line: oneLine(line), version, channel, device: oneLine(device), windows: oneLine(windows), report };
}

function oneLine(text) {
  return String(text).replace(CONTROL_CHARACTERS, " ").replace(/\s+/g, " ").trim();
}

// C0 and C1 controls, and the line and paragraph separators (U+2028, U+2029), which would end a line in a post.
const CONTROL_CHARACTERS = new RegExp("[\\x00-\\x1f\\x7f-\\x9f" + String.fromCharCode(0x2028, 0x2029) + "]", "g");

// Shown as typed, never read as Discord formatting: every character Discord's markdown reacts to is escaped. Mentions
// can't ping anyone either way (allowed_mentions is empty).
function asText(text) {
  return oneLine(text).replace(/[\\`*_~|<>[\]()#@:-]/g, (ch) => "\\" + ch);
}

function reportId() {
  const bytes = crypto.getRandomValues(new Uint8Array(REPORT_ID_LENGTH));
  // 32 characters: a byte's low five bits pick one with no bias.
  return "SR-" + Array.from(bytes, (b) => REPORT_ID_ALPHABET[b & 31]).join("");
}

// The post: the ID, the kind of problem, the player's line and the facts, with the report as SR-XXXXX.txt. Discord's
// status, or 0 when it couldn't be reached in time.
async function postReport(c, settings, report, id) {
  const said = report.line ? asText(report.line) : "*(no line added)*";
  const content = [
    `**${id}** · ${REPORT_CATEGORIES[report.category]}`,
    `> ${said}`,
    `Scarlett ${asText(report.version)} · ${report.channel === "experimental" ? "Experimental" : "Stable"} · ${asText(report.device)} · Windows ${asText(report.windows)}`,
  ].join("\n");
  const form = new FormData();
  form.append("payload_json", JSON.stringify({
    content: Array.from(content).slice(0, 2000).join(""),
    allowed_mentions: { parse: [] },
    flags: DISCORD_SUPPRESS_EMBEDS,
    attachments: [{ id: 0, filename: `${id}.txt` }],
  }));
  form.append("files[0]", new Blob([report.report], { type: "text/plain; charset=utf-8" }), `${id}.txt`);

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), REPORT_POST_TIMEOUT_MS);
  try {
    const headers = { "User-Agent": `DiscordBot (https://github.com/${c.cfg.repository}, 1)` };
    if (settings.token) headers.Authorization = "Bot " + settings.token;
    const response = await c.fetch(settings.url, {
      method: "POST",
      headers,
      body: form,
      signal: controller.signal,
    });
    // The answer's body isn't needed; read and drop it so the connection is let go.
    await readCappedText(response, DISCORD_BODY_CAP).catch(() => null);
    return response.status;
  } catch {
    return 0;
  } finally {
    clearTimeout(timer);
  }
}

// ---------------------------------------------------------------------------------------------------------------
// Starting the workflow as the GitHub App

async function githubCall(c, method, path, bearer, body) {
  const headers = {
    Accept: "application/vnd.github+json",
    Authorization: "Bearer " + bearer,
    "User-Agent": "scarlett-upload",
    "X-GitHub-Api-Version": "2022-11-28",
  };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  return c.fetch(GITHUB_API + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
}

function checkRepositorySettings(c) {
  if (!REPOSITORY_RE.test(c.cfg.repository) || !WORKFLOW_FILE_RE.test(c.cfg.workflow)) {
    throw new Refusal(500, "not-configured", SAY.notConfigured);
  }
}

async function startWorkflow(c, id) {
  checkRepositorySettings(c);
  const repo = c.cfg.repository;
  const token = await installationToken(c);
  const path = `/repos/${repo}/actions/workflows/${c.cfg.workflow}/dispatches`;
  const body = { ref: "main", inputs: { submission: id } };
  // With the run's details asked for, GitHub answers 200 and names the run; without them it answers 204 (API
  // version 2022-11-28, the one sent here).
  let response = await githubCall(c, "POST", path, token, { ...body, return_run_details: true });
  let refused = false;
  if (response.status === 422) {
    refused = true;
    // 422 is GitHub refusing the request as it is written; nothing was started. Should it ever be that one optional
    // field it refuses, the same request without it still starts the checks, and the run just isn't named. Tried
    // once; a second refusal is the answer.
    await cancelStream(response.body);
    response = await githubCall(c, "POST", path, token, body);
  }
  if (response.status === 204) {
    saidHowStarted(id, refused ? "refused-details" : "no-details");
    return { url: null, id: null };
  }
  if (response.status === 200) {
    const value = await response.json().catch(() => null);
    const prefix = `https://github.com/${repo}/actions/runs/`;
    const url = value && typeof value.html_url === "string" ? value.html_url : null;
    const run = value && Number.isSafeInteger(value.workflow_run_id) && value.workflow_run_id > 0 ? String(value.workflow_run_id) : null;
    saidHowStarted(id, run ? "named" : refused ? "refused-details" : "no-details");
    return {
      // Only a run page of this repository is kept, so the status view never shows another link.
      url: url && url.startsWith(prefix) && /^[0-9]+(\/attempts\/[0-9]+)?$/.test(url.slice(prefix.length)) ? url : null,
      id: run,
    };
  }
  if (response.status === 401) memory.install = null;
  throw new Error("dispatch " + response.status);
}

// One line in the Worker's log for each send, saying which way GitHub took the request: "named" (it gave the run's
// number, so only that run may fetch and answer the submission), "no-details" (it started the checks without naming
// the run) or "refused-details" (it refused the request with the run's details asked for and took it without). In
// the last two no run number is stored and any run of the workflow on main may fetch and answer. The line carries
// the submission's own ID and nothing else: no run number, no account.
function saidHowStarted(id, how) {
  console.log(`upload service: checks started for ${id}, run ${how}`);
}

// The installation token lives about an hour; it is kept in memory and refreshed five minutes before it ends.
async function installationToken(c) {
  const clientId = c.env.GITHUB_APP_CLIENT_ID;
  if (typeof clientId !== "string" || !/^[A-Za-z0-9.]+$/.test(clientId)) throw new Refusal(500, "not-configured", SAY.notConfigured);
  const cacheKey = clientId + "|" + c.cfg.repository;
  const cached = memory.install;
  if (cached && cached.key === cacheKey && cached.until > c.now() + 5 * 60 * 1000) return cached.token;

  const jwt = await appJwt(c, clientId);
  const installation = await githubCall(c, "GET", `/repos/${c.cfg.repository}/installation`, jwt);
  if (installation.status !== 200) throw new Error("installation " + installation.status);
  const found = await installation.json();
  if (!found || !Number.isSafeInteger(found.id)) throw new Error("installation id");

  const issued = await githubCall(c, "POST", `/app/installations/${found.id}/access_tokens`, jwt,
    // Narrowed to this one repository and this one permission, whatever the App is installed on.
    { repositories: [c.cfg.repository.split("/")[1]], permissions: { actions: "write" } });
  if (issued.status !== 201) throw new Error("access token " + issued.status);
  const value = await issued.json();
  const until = Date.parse(value && value.expires_at);
  if (!value || typeof value.token !== "string" || !value.token || !Number.isFinite(until)) throw new Error("access token");
  memory.install = { key: cacheKey, token: value.token, until };
  return value.token;
}

async function appJwt(c, clientId) {
  const now = seconds(c);
  const header = bytesToBase64url(encoder.encode(JSON.stringify({ alg: "RS256", typ: "JWT" })));
  const payload = bytesToBase64url(encoder.encode(JSON.stringify({ iat: now - 60, exp: now + 9 * 60, iss: clientId })));
  const key = await appKey(c);
  const signature = new Uint8Array(await crypto.subtle.sign(RSA, key, encoder.encode(header + "." + payload)));
  return `${header}.${payload}.${bytesToBase64url(signature)}`;
}

async function appKey(c) {
  const pem = c.env.GITHUB_APP_PRIVATE_KEY;
  if (typeof pem !== "string" || !pem) throw new Refusal(500, "not-configured", SAY.notConfigured);
  if (memory.appKey && memory.appKey.pem === pem) return memory.appKey.key;
  const key = await importPrivateKeyPem(pem);
  memory.appKey = { pem, key };
  return key;
}

// GitHub downloads the App key as PKCS#1 ("RSA PRIVATE KEY"); Web Crypto takes only PKCS#8 ("PRIVATE KEY").
async function importPrivateKeyPem(pem) {
  // A key pasted with literal "\n" sequences in place of line breaks is accepted too.
  const text = pem.replace(/\\n/g, "\n");
  const match = /-----BEGIN (RSA )?PRIVATE KEY-----([A-Za-z0-9+/=\s]+)-----END (RSA )?PRIVATE KEY-----/.exec(text);
  if (!match || (match[1] || "") !== (match[3] || "")) throw new Error("not a PEM private key");
  const der = base64ToBytes(match[2]);
  const pkcs8 = match[1] ? pkcs1ToPkcs8(der) : der;
  return crypto.subtle.importKey("pkcs8", pkcs8, RSA, false, ["sign"]);
}

// PrivateKeyInfo ::= SEQUENCE { version INTEGER 0, algorithm SEQUENCE { rsaEncryption OID, NULL }, key OCTET STRING }
function pkcs1ToPkcs8(pkcs1) {
  const version = Uint8Array.of(0x02, 0x01, 0x00);
  const algorithm = Uint8Array.of(0x30, 0x0d, 0x06, 0x09, 0x2a, 0x86, 0x48, 0x86, 0xf7, 0x0d, 0x01, 0x01, 0x01, 0x05, 0x00);
  return derElement(0x30, concatBytes(version, algorithm, derElement(0x04, pkcs1)));
}

function derElement(tag, content) {
  const length = content.length;
  let lengthBytes;
  if (length < 0x80) lengthBytes = Uint8Array.of(length);
  else if (length < 0x100) lengthBytes = Uint8Array.of(0x81, length);
  else if (length < 0x10000) lengthBytes = Uint8Array.of(0x82, length >> 8, length & 0xff);
  else lengthBytes = Uint8Array.of(0x83, length >> 16, (length >> 8) & 0xff, length & 0xff);
  return concatBytes(Uint8Array.of(tag), lengthBytes, content);
}

function concatBytes(...arrays) {
  const all = new Uint8Array(arrays.reduce((sum, array) => sum + array.length, 0));
  let offset = 0;
  for (const array of arrays) {
    all.set(array, offset);
    offset += array.length;
  }
  return all;
}

// ---------------------------------------------------------------------------------------------------------------
// Workflow-facing routes: proof is a GitHub Actions OIDC token

async function workflowRoute(c) {
  const method = c.request.method;
  const path = c.url.pathname;
  if (path === "/published") {
    if (method !== "POST") return notAllowed();
    await requireWorkflow(c, c.cfg.publishWorkflow);
    return published(c);
  }
  if (path === "/declined") {
    if (method !== "POST") return notAllowed();
    await requireWorkflow(c, c.cfg.declinedWorkflow);
    return declined(c);
  }
  const parts = path.split("/").slice(1);
  const id = parts[1] || "";
  const shape = parts.length === 2 ? "record"
    : parts.length === 3 && parts[2] === "theme" ? "theme"
      : parts.length === 3 && parts[2] === "result" ? "result"
        : parts.length === 4 && parts[2] === "shots" && /^[1-9]$/.test(parts[3]) ? "shot" : null;
  if (!SUBMISSION_ID_RE.test(id) || !shape) return errorJson(404, "not-found", SAY.notFound);
  if ((shape === "result") !== (method === "POST") || (method !== "GET" && method !== "POST")) return notAllowed();

  // The token is checked before anything about the submission is looked up or said.
  const claims = await requireWorkflow(c, c.cfg.workflow);
  const record = await getRecord(c, id);
  // Only a submission that was sent and hasn't had its result is handed out. The stored state counts here, not the
  // 30-minute reading, so a slow run can still deliver its result.
  if (!record || record.state !== "checking") return errorJson(404, "not-found", SAY.notFound);
  // A run may read and answer only the submission it was started for: a token from one run is no use for another
  // maker's upload. Held to whenever GitHub said which run it started (a later attempt of a run keeps its ID).
  if (typeof record.run_id === "string" && String(claims.run_id) !== record.run_id) {
    return errorJson(404, "not-found", SAY.notFound);
  }

  if (shape === "record") return intakeRecord(record);
  if (shape === "theme") return intakeBytes(c, pieceKey(id, "theme"));
  if (shape === "shot") {
    const number = Number(parts[3]);
    if (number > record.shots.length) return errorJson(404, "not-found", SAY.notFound);
    return intakeBytes(c, pieceKey(id, "shot", number));
  }
  return result(c, record);
}

function unauthorized() {
  return new Refusal(401, "unauthorized", "A valid GitHub Actions token is needed.");
}

async function requireWorkflow(c, workflowFile) {
  checkRepositorySettings(c);
  if (!WORKFLOW_FILE_RE.test(workflowFile)) throw new Refusal(500, "not-configured", SAY.notConfigured);
  const match = /^Bearer ([A-Za-z0-9_-]+)\.([A-Za-z0-9_-]+)\.([A-Za-z0-9_-]+)$/.exec(c.request.headers.get("Authorization") || "");
  if (!match) throw unauthorized();
  const [, headerPart, payloadPart, signaturePart] = match;

  // Only RS256 is accepted: "none", HMAC and every other algorithm are refused before any key is touched.
  const header = parseJsonBytes(base64urlToBytes(headerPart));
  if (!header || header.alg !== "RS256" || typeof header.kid !== "string" || header.kid.length > 200) throw unauthorized();
  const key = await oidcKey(c, header.kid);
  const signature = base64urlToBytes(signaturePart);
  if (!key || !signature) throw unauthorized();
  const valid = await crypto.subtle.verify(RSA, key, signature, encoder.encode(headerPart + "." + payloadPart));
  if (!valid) throw unauthorized();

  const claims = parseJsonBytes(base64urlToBytes(payloadPart));
  const now = seconds(c);
  const audience = c.url.origin;
  const audienceOk = claims && (claims.aud === audience || (Array.isArray(claims.aud) && claims.aud.includes(audience)));
  const expectedWorkflow = `${c.cfg.repository}/.github/workflows/${workflowFile}@refs/heads/main`;
  if (!claims
      || claims.iss !== OIDC_ISSUER
      || !audienceOk
      || typeof claims.exp !== "number" || claims.exp + CLOCK_SKEW_SECONDS <= now
      || (claims.nbf !== undefined && (typeof claims.nbf !== "number" || claims.nbf - CLOCK_SKEW_SECONDS > now))
      || String(claims.repository_id) !== c.cfg.repositoryId
      || claims.ref !== "refs/heads/main"
      // Exactly this workflow file on main: a longer value (another file name starting the same way) is refused.
      || claims.workflow_ref !== expectedWorkflow) {
    throw unauthorized();
  }
  return claims;
}

// GitHub's signing keys, kept in memory for an hour. An unknown key ID refetches them, at most once a minute.
async function oidcKey(c, kid) {
  const now = c.now();
  const cached = memory.jwks;
  if (cached && cached.until > now && cached.keys.has(kid)) return cached.keys.get(kid);
  if (cached && cached.until > now && now - cached.fetched < JWKS_REFETCH_SECONDS * 1000) return null;

  let body;
  try {
    const response = await c.fetch(OIDC_JWKS_URL, { headers: { Accept: "application/json" } });
    if (response.status !== 200) throw new Error("jwks " + response.status);
    body = await response.json();
  } catch {
    throw new Refusal(502, "unavailable", "GitHub's signing keys couldn't be read.");
  }
  const keys = new Map();
  for (const jwk of Array.isArray(body && body.keys) ? body.keys : []) {
    if (!jwk || jwk.kty !== "RSA" || typeof jwk.kid !== "string" || typeof jwk.n !== "string" || typeof jwk.e !== "string") continue;
    if (jwk.alg !== undefined && jwk.alg !== "RS256") continue;
    try {
      keys.set(jwk.kid, await crypto.subtle.importKey("jwk", { kty: "RSA", n: jwk.n, e: jwk.e }, RSA, false, ["verify"]));
    } catch {
      // A key that can't be imported is skipped.
    }
  }
  memory.jwks = { keys, until: now + JWKS_SECONDS * 1000, fetched: now };
  return keys.get(kid) || null;
}

function intakeRecord(record) {
  return json(200, {
    id: record.id,
    kind: record.kind,
    owner: { discord: record.owner },
    tags: record.tags,
    source: record.source,
    check_only: record.check_only,
    theme: { name: record.file.name, size: record.file.size },
    shots: record.shots,
  });
}

// The bytes go from KV to the response as a stream; they are never read here.
async function intakeBytes(c, key) {
  const found = await c.env.STORE.getWithMetadata(key, { type: "stream" });
  if (!found || found.value === null || !found.metadata || !Number.isSafeInteger(found.metadata.size)) {
    if (found) await cancelStream(found.value);
    return errorJson(404, "not-found", SAY.notFound);
  }
  const size = found.metadata.size;
  let body = found.value;
  // On Cloudflare a FixedLengthStream makes the runtime send Content-Length instead of a chunked body.
  if (typeof FixedLengthStream === "function") {
    const fixed = new FixedLengthStream(size);
    body.pipeTo(fixed.writable).catch(() => {});
    body = fixed.readable;
  }
  return new Response(body, {
    status: 200,
    headers: {
      "Content-Type": found.metadata.type === "image/png" || found.metadata.type === "image/jpeg"
        ? found.metadata.type : "application/octet-stream",
      "Content-Length": String(size),
      "Cache-Control": "no-store",
    },
  });
}

// --- The workflow's result

function validateResult(c, body) {
  const nullable = (value, test) => value === null || value === undefined || test(value);
  const ok = body.ok;
  const failed = body.failed === undefined ? false : body.failed;
  if (typeof ok !== "boolean" || typeof failed !== "boolean") return null;
  if (body.check_only !== undefined && typeof body.check_only !== "boolean") return null;
  if (!nullable(body.entry, (v) => typeof v === "string" && v.length <= MAX_ENTRY_ID_LENGTH && ENTRY_ID_RE.test(v))) return null;
  if (!nullable(body.version, (v) => typeof v === "string" && v.length <= MAX_VERSION_LENGTH && VERSION_RE.test(v))) return null;
  if (!nullable(body.report, (v) => typeof v === "string" && v.length <= MAX_REPORT_LENGTH)) return null;
  const pullPrefix = `https://github.com/${c.cfg.repository}/pull/`;
  if (!nullable(body.pull, (v) => typeof v === "string" && v.startsWith(pullPrefix) && /^[0-9]{1,9}$/.test(v.slice(pullPrefix.length)))) {
    return null;
  }
  if (!nullable(body.name, (v) => typeof v === "string" && v.length <= 200)) return null;
  return {
    ok,
    failed,
    entry: body.entry ?? null,
    version: body.version ?? null,
    report: body.report ?? null,
    pull: body.pull ?? null,
    name: body.name ?? null,
  };
}

async function result(c, record) {
  const body = validateResult(c, await readJsonBody(c.request, RESULT_BODY_CAP));
  if (!body) return errorJson(400, "invalid", SAY.invalid);

  // The maker's own choice decides whether this was a check-only run, not the workflow's word.
  let state;
  if (body.failed) state = "failed";
  else if (!body.ok) state = "problems";
  else if (record.check_only) state = "passed";
  else if (body.pull && body.entry && body.version) state = "review";
  else return errorJson(400, "invalid", "An accepted submission needs its entry, version and pull request.");

  const now = seconds(c);
  Object.assign(record, {
    state,
    entry: body.entry,
    version: body.version,
    report: body.report,
    pull: state === "review" ? body.pull : null,
    updated: now,
  });
  // The answer is taken once: a second one for the same submission finds it no longer "checking".
  if (!(await moveRecord(c, record, "checking"))) return errorJson(404, "not-found", SAY.notFound);
  // The files have done their work. One that can't be deleted now expires within the day.
  const store = c.env.STORE;
  const deletes = [store.delete(pieceKey(record.id, "theme"))];
  record.shots.forEach((_, index) => deletes.push(store.delete(pieceKey(record.id, "shot", index + 1))));
  await Promise.allSettled(deletes);

  // Nobody has reviewed the theme yet, so nothing the maker wrote is posted: only the ID, the version and the link.
  if (state === "review") {
    await postDiscord(c, `\`${body.entry}\` ${body.version} was sent for review: ${body.pull}`);
  }
  return empty(204);
}

// --- After a merge: mark what the published index now lists

async function published(c) {
  const listed = await readIndex(c);
  if (!listed) return errorJson(502, "unavailable", "The published index couldn't be read.");

  const { db } = await ready(c);
  const found = await db.prepare("SELECT body FROM submissions WHERE wait IS NOT NULL ORDER BY created LIMIT 500").all();
  const waiting = (Array.isArray(found.results) ? found.results : []).map((row) => parseRecord(c, row.body))
    .filter((record) => record && record.state === "review" && listed.has(`${record.entry}@${record.version}`));

  // At most PUBLISHED_BATCH a call keeps within the free plan's subrequests; the rest wait for the next publish.
  const said = new Set();
  for (const record of waiting.slice(0, PUBLISHED_BATCH)) {
    const key = `${record.entry}@${record.version}`;
    Object.assign(record, { state: "listed", updated: seconds(c) });
    if (!(await moveRecord(c, record, "review")) || said.has(key)) continue;
    said.add(key);
    // The owner has merged it, so its name and its author's name, as the catalogue lists them, can be said.
    const entry = listed.get(key);
    const by = entry.author ? ` by ${inert(entry.author, 60)}` : "";
    await postDiscord(c, `**${inert(entry.name || record.entry)}** ${record.version}${by} is now listed: ${THEME_PAGE}${record.entry}`);
  }
  return empty(204);
}

// --- A pull request closed without a merge: its uploads read as declined
//
// Only the uploads that were waiting on that very pull request are moved: closing an older pull request for the same
// entry and version never declines a newer upload. Nothing is posted; only "sent for review" and "now listed" are.
// The answer is the same whether anything matched or not: the workflow has nothing to learn from it.
async function declined(c) {
  const body = await readJsonBody(c.request, JSON_BODY_CAP);
  const { entry, version, pull } = body;
  if (typeof entry !== "string" || entry.length > MAX_ENTRY_ID_LENGTH || !ENTRY_ID_RE.test(entry)
      || typeof version !== "string" || version.length > MAX_VERSION_LENGTH || !VERSION_RE.test(version)
      || !Number.isSafeInteger(pull) || pull < 1) {
    return errorJson(400, "invalid", SAY.invalid);
  }
  const address = `https://github.com/${c.cfg.repository}/pull/${pull}`;
  const { db } = await ready(c);
  const found = await db.prepare("SELECT body FROM submissions WHERE wait = ?").bind(`${entry}@${version}`).all();
  const waiting = (Array.isArray(found.results) ? found.results : []).map((row) => parseRecord(c, row.body))
    .filter((record) => record && record.state === "review" && record.pull === address);
  for (const record of waiting) {
    // The entry, the version, the report and the link stay, so the maker sees which pull request it was.
    Object.assign(record, { state: "declined", updated: seconds(c) });
    await moveRecord(c, record, "review");
  }
  return empty(204);
}

// Every "<entry id>@<version>" the index lists, the newest version and the earlier ones, with the entry's name and
// its author's name.
async function readIndex(c) {
  try {
    const url = new URL(c.cfg.indexUrl);
    // GitHub Pages caches for minutes; a fresh query string asks for the index just published.
    url.searchParams.set("fresh", String(c.now()));
    const response = await c.fetch(url.toString(), { headers: { Accept: "application/json", "Cache-Control": "no-cache" } });
    if (response.status !== 200) return null;
    const text = await readCappedText(response, INDEX_CAP);
    const index = text === null ? null : JSON.parse(text);
    if (!index || !Array.isArray(index.entries)) return null;
    const listed = new Map();
    for (const item of index.entries) {
      if (!item || typeof item.id !== "string") continue;
      const said = {
        name: typeof item.name === "string" ? item.name : "",
        author: typeof item.author === "string" ? item.author : "",
      };
      if (typeof item.version === "string") listed.set(item.id + "@" + item.version, said);
      for (const earlier of Array.isArray(item.earlier) ? item.earlier : []) {
        if (earlier && typeof earlier.version === "string") listed.set(item.id + "@" + earlier.version, said);
      }
    }
    return listed;
  } catch {
    return null;
  }
}

// ---------------------------------------------------------------------------------------------------------------
// Discord posts

// Text from a submission is made inert before it reaches Discord: no mentions, no markdown, no links.
function inert(text, limit = 100) {
  const flat = String(text)
    .replace(/[\u0000-\u001f\u007f-\u009f\u2028\u2029]/g, " ")
    .replace(/[@`*_~|\\<>[\]()#:]/g, "")
    .replace(/\s+/g, " ")
    .trim();
  const chars = Array.from(flat);
  return chars.length > limit ? chars.slice(0, limit - 1).join("").trimEnd() + "…" : flat;
}

// A post in the results channel. It never mentions anyone: the catalogue doesn't say which Discord account a theme
// came from.
async function postDiscord(c, content) {
  const hook = c.env.DISCORD_WEBHOOK_URL;
  if (typeof hook !== "string" || !/^https:\/\/(discord\.com|discordapp\.com)\/api\/webhooks\//.test(hook)) return;
  try {
    await c.fetch(hook, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ content, allowed_mentions: { parse: [] } }),
    });
  } catch {
    // A failed post never fails the request.
  }
}

// ---------------------------------------------------------------------------------------------------------------
// For the tests only. Kept on the default export: a Worker module's other exports are read as entry points.

worker.__test = {
  reset() {
    memory.jwks = null;
    memory.appKey = null;
    memory.install = null;
    memory.ready = null;
    memory.role = null;
  },
  memory,
  makeSession,
  verifySession,
  pkcs1ToPkcs8,
  importPrivateKeyPem,
  inert,
  constantTimeEqual,
  context,
  TAGS,
  CAPS,
  reportId,
  asText,
};
