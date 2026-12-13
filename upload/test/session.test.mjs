import { test } from "node:test";
import assert from "node:assert/strict";
import { setup, __test, USER, ORIGIN, SITE, PAGE, START } from "./helpers.mjs";

function ctx(world) {
  return __test.context(new Request(ORIGIN + "/"), world.env);
}

test("a session token round-trips", async () => {
  const world = setup();
  const token = await world.session(USER, "Maker One");
  const [body, mac] = token.split(".");
  assert.match(body, /^[A-Za-z0-9_-]+$/);
  assert.match(mac, /^[A-Za-z0-9_-]{43}$/);
  const claims = JSON.parse(Buffer.from(body, "base64url"));
  assert.deepEqual(claims, { v: 1, sub: USER, name: "Maker One", exp: START / 1000 + 3600 });
  assert.deepEqual(await __test.verifySession(ctx(world), token), { sub: USER, name: "Maker One", exp: START / 1000 + 3600 });
});

test("a session token expires after an hour", async () => {
  const world = setup();
  const token = await world.session();
  world.clock.now = START + 3599_000;
  assert.ok(await __test.verifySession(ctx(world), token));
  world.clock.now = START + 3600_000;
  assert.equal(await __test.verifySession(ctx(world), token), null);
  const response = await world.request("GET", "/me", { session: token });
  assert.equal(response.status, 401);
  assert.equal((await response.json()).error, "signed-out");
});

test("a tampered session token is refused", async () => {
  const world = setup();
  const token = await world.session();
  const [body, mac] = token.split(".");
  const claims = JSON.parse(Buffer.from(body, "base64url"));
  const forged = Buffer.from(JSON.stringify({ ...claims, sub: "999999999999999999" })).toString("base64url");
  const c = ctx(world);
  assert.equal(await __test.verifySession(c, forged + "." + mac), null);
  const flipped = mac.slice(0, -2) + (mac.at(-2) === "A" ? "B" : "A") + mac.at(-1);
  assert.equal(await __test.verifySession(c, body + "." + flipped), null);
  assert.equal(await __test.verifySession(c, body), null);
  assert.equal(await __test.verifySession(c, body + "." + mac + ".x"), null);
  assert.equal(await __test.verifySession(c, ""), null);
  // Signed with another key.
  const other = setup({ env: { SESSION_KEY: "another-session-key-0123456789ab" } });
  const foreign = await other.session();
  assert.equal(await __test.verifySession(c, foreign), null);
});

test("a missing or short SESSION_KEY refuses to work", async () => {
  const world = setup({ env: { SESSION_KEY: "short" } });
  const response = await world.request("GET", "/me", { session: "a.b" });
  assert.equal(response.status, 500);
  assert.equal((await response.json()).error, "not-configured");
});

test("constant-time compare answers equal only for equal bytes", () => {
  const eq = __test.constantTimeEqual;
  assert.equal(eq(Uint8Array.of(1, 2), Uint8Array.of(1, 2)), true);
  assert.equal(eq(Uint8Array.of(1, 2), Uint8Array.of(1, 3)), false);
  assert.equal(eq(Uint8Array.of(1, 2), Uint8Array.of(1, 2, 3)), false);
  assert.equal(eq(null, Uint8Array.of(1)), false);
});

// --- Sign-in

test("/login redirects to Discord with state in a cookie", async () => {
  const world = setup();
  const response = await world.request("GET", "/login");
  assert.equal(response.status, 302);
  const location = new URL(response.headers.get("Location"));
  assert.equal(location.origin + location.pathname, "https://discord.com/oauth2/authorize");
  assert.equal(location.searchParams.get("client_id"), "111111111111111111");
  assert.equal(location.searchParams.get("response_type"), "code");
  assert.equal(location.searchParams.get("scope"), "identify");
  assert.equal(location.searchParams.get("redirect_uri"), ORIGIN + "/callback");
  const state = location.searchParams.get("state");
  assert.match(state, /^[0-9a-f]{32}$/);
  assert.equal(response.headers.get("Set-Cookie"), `state=${state}; Max-Age=600; HttpOnly; Secure; SameSite=Lax; Path=/callback`);
});

test("/login asks for membership reading when a guild is set", async () => {
  const world = setup({ env: { DISCORD_GUILD_ID: "222222222222222222" } });
  const response = await world.request("GET", "/login");
  assert.equal(new URL(response.headers.get("Location")).searchParams.get("scope"), "identify guilds.members.read");
});

const STATE = "0123456789abcdef0123456789abcdef";

async function callback(world, query, cookie = `state=${STATE}`) {
  return world.request("GET", "/callback?" + query, { headers: cookie ? { Cookie: cookie } : {} });
}

function fragment(response) {
  const location = response.headers.get("Location");
  assert.ok(location.startsWith(PAGE + "#"), location);
  return location.slice(PAGE.length + 1);
}

test("/callback with a state that doesn't match the cookie fails without calling Discord", async () => {
  const world = setup();
  for (const [query, cookie] of [
    [`code=abc&state=ffffffffffffffffffffffffffffffff`, `state=${STATE}`],
    [`code=abc&state=${STATE}`, null],
    [`code=abc`, `state=${STATE}`],
    [`state=${STATE}`, `state=${STATE}`],
  ]) {
    const response = await callback(world, query, cookie);
    assert.equal(response.status, 302);
    assert.equal(fragment(response), "error=failed");
    assert.match(response.headers.get("Set-Cookie"), /^state=; Max-Age=0;/);
  }
  assert.equal(world.web.calls.length, 0);
});

test("/callback when the maker said no", async () => {
  const world = setup();
  const response = await callback(world, `error=access_denied&state=${STATE}`);
  assert.equal(fragment(response), "error=denied");
  assert.equal(world.web.calls.length, 0);
});

test("/callback success: exchanges, reads the account, revokes the token, sends the session in the fragment", async () => {
  const world = setup();
  const response = await callback(world, `code=the-code&state=${STATE}`);
  const frag = fragment(response);
  assert.match(frag, /^session=[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/);
  const session = await __test.verifySession(ctx(world), frag.slice("session=".length));
  assert.equal(session.sub, USER);
  assert.equal(session.name, "Maker One");

  const [exchange] = world.web.to("POST", "https://discord.com/api/v10/oauth2/token");
  const form = new URLSearchParams(exchange.body);
  assert.equal(form.get("grant_type"), "authorization_code");
  assert.equal(form.get("code"), "the-code");
  assert.equal(form.get("redirect_uri"), ORIGIN + "/callback");
  const [me] = world.web.to("GET", "https://discord.com/api/v10/users/@me");
  assert.equal(me.headers.get("Authorization"), "Bearer discord-access");
  const revokes = world.web.to("POST", "https://discord.com/api/v10/oauth2/token/revoke");
  assert.equal(revokes.length, 1);
  assert.equal(new URLSearchParams(revokes[0].body).get("token"), "discord-access");
  // Nothing about the sign-in is stored.
  assert.equal(world.kv.map.size, 0);
});

test("/callback: not a member of the server", async () => {
  const world = setup({ env: { DISCORD_GUILD_ID: "222222222222222222" } });
  world.web.on("GET", "https://discord.com/api/v10/users/@me/guilds/222222222222222222/member",
    () => new Response('{"message":"Unknown Guild"}', { status: 404 }));
  const response = await callback(world, `code=c&state=${STATE}`);
  assert.equal(fragment(response), "error=not-member");
  assert.equal(world.web.to("POST", "https://discord.com/api/v10/oauth2/token/revoke").length, 1);
});

test("/callback: a member of the server", async () => {
  const world = setup({ env: { DISCORD_GUILD_ID: "222222222222222222" } });
  const response = await callback(world, `code=c&state=${STATE}`);
  assert.match(fragment(response), /^session=/);
  assert.equal(world.web.to("GET", "https://discord.com/api/v10/users/@me/guilds/222222222222222222/member").length, 1);
});

test("/callback: Discord refuses the code", async () => {
  const world = setup();
  world.web.on("POST", "https://discord.com/api/v10/oauth2/token", () => new Response("{}", { status: 400 }));
  const response = await callback(world, `code=c&state=${STATE}`);
  assert.equal(fragment(response), "error=failed");
  assert.equal(world.web.to("POST", "https://discord.com/api/v10/oauth2/token/revoke").length, 0);
});

test("/callback: reading the account fails, the token is still revoked", async () => {
  const world = setup();
  world.web.on("GET", "https://discord.com/api/v10/users/@me", () => new Response("{}", { status: 500 }));
  const response = await callback(world, `code=c&state=${STATE}`);
  assert.equal(fragment(response), "error=failed");
  assert.equal(world.web.to("POST", "https://discord.com/api/v10/oauth2/token/revoke").length, 1);
});

test("/callback: the display name is cleaned and cut to 64 characters", async () => {
  const world = setup();
  world.web.on("GET", "https://discord.com/api/v10/users/@me",
    () => new Response(JSON.stringify({ id: USER, username: "x", global_name: "A\nB" + "z".repeat(100) })));
  const response = await callback(world, `code=c&state=${STATE}`);
  const session = await __test.verifySession(ctx(world), fragment(response).slice(8));
  assert.equal(session.name.length, 64);
  assert.ok(session.name.startsWith("A B"));
});

test("/callback ignores a redirect target in the query", async () => {
  const world = setup();
  const response = await callback(world, `code=c&state=${STATE}&redirect=https://evil.example/`);
  assert.ok(response.headers.get("Location").startsWith(PAGE + "#session="));
});

// --- CORS

test("preflight from the site is answered", async () => {
  const world = setup();
  const response = await world.request("OPTIONS", "/submissions", {
    origin: SITE, headers: { "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "authorization, content-type" },
  });
  assert.equal(response.status, 204);
  assert.equal(response.headers.get("Access-Control-Allow-Origin"), SITE);
  assert.equal(response.headers.get("Access-Control-Allow-Methods"), "GET, POST, PUT, OPTIONS");
  assert.equal(response.headers.get("Access-Control-Allow-Headers"), "authorization, content-type");
  assert.equal(response.headers.get("Access-Control-Allow-Credentials"), null);
});

test("preflight from another origin or for another method is refused", async () => {
  const world = setup();
  const other = await world.request("OPTIONS", "/submissions", {
    origin: "https://evil.example", headers: { "Access-Control-Request-Method": "POST" },
  });
  assert.equal(other.status, 403);
  assert.equal(other.headers.get("Access-Control-Allow-Origin"), null);
  const del = await world.request("OPTIONS", "/submissions", { origin: SITE, headers: { "Access-Control-Request-Method": "DELETE" } });
  assert.equal(del.status, 403);
});

test("page answers carry the site's origin only, also to other origins and on errors", async () => {
  const world = setup();
  const config = await world.request("GET", "/config", { origin: "https://evil.example" });
  assert.equal(config.headers.get("Access-Control-Allow-Origin"), SITE);
  const error = await world.request("GET", "/me");
  assert.equal(error.status, 401);
  assert.equal(error.headers.get("Access-Control-Allow-Origin"), SITE);
  assert.equal(error.headers.get("Access-Control-Allow-Credentials"), null);
});

test("SITE_ORIGIN can be changed", async () => {
  const world = setup({ env: { SITE_ORIGIN: "https://other.example" } });
  const config = await world.request("GET", "/config");
  assert.equal(config.headers.get("Access-Control-Allow-Origin"), "https://other.example");
});
