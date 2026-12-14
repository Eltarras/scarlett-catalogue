import { test } from "node:test";
import assert from "node:assert/strict";
import {
  setup, createDraft, jsonResponse, indexWith, USER, OTHER_USER, PULL_URL, START, BOT_TOKEN, GUILD, ROLE, CREATOR_ENV,
} from "./helpers.mjs";

const API = "https://discord.com/api/v10";
const PUT_URL = `${API}/guilds/${GUILD}/members/${USER}/roles/${ROLE}`;

function review(entry = "maker.neon", version = "1.0.0") {
  return { ok: true, check_only: false, entry, version, report: "", pull: PULL_URL, failed: false };
}

function puts(world) {
  return world.web.to("PUT", `${API}/guilds/`).length;
}

function lookups(world) {
  return world.web.to("GET", `${API}/guilds/${GUILD}/roles`).length;
}

// A session lasts an hour and these tests move the clock further, so each list is read with a fresh session for the
// same account.
async function fresh(world, session) {
  return world.session(JSON.parse(Buffer.from(session.split(".")[0], "base64url")).sub);
}

async function list(world, session) {
  const response = await world.request("GET", "/submissions", { session: await fresh(world, session) });
  assert.equal(response.status, 200);
  return response.json();
}

async function creator(world, session) {
  return (await list(world, session)).creator;
}

function at(world, seconds) {
  world.clock.now = START + seconds * 1000;
}

// Runs fn with console.log captured; gives every line logged.
async function logged(fn) {
  const lines = [];
  const log = console.log;
  console.log = (...words) => lines.push(words.map(String).join(" "));
  try {
    await fn();
  } finally {
    console.log = log;
  }
  return lines;
}

test("a maker in review is given the role once, and Discord isn't asked again", async () => {
  const world = setup({ env: CREATOR_ENV });
  const { session } = await world.answered(review());
  const lines = await logged(async () => assert.equal(await creator(world, session), "given"));
  assert.deepEqual(lines, ["upload service: creator role given 204"]);

  const [call] = world.web.to("PUT", `${API}/guilds/`);
  assert.equal(call.url, PUT_URL);
  assert.equal(call.headers.get("Authorization"), "Bot " + BOT_TOKEN);
  assert.equal(call.headers.get("X-Audit-Log-Reason"), "Uploaded a theme");
  assert.equal(call.body, "");
  assert.equal(world.db.sql.prepare("SELECT state FROM roles").get().state, "given");

  assert.equal(await creator(world, session), "given");
  at(world, 24 * 60 * 60);
  assert.equal(await creator(world, session), "given");
  assert.equal(puts(world), 1);
});

test("an account that isn't in the server is told to join, asked again after a minute, and given it once it joined", async () => {
  const world = setup({ env: CREATOR_ENV });
  const { session } = await world.answered(review());
  world.bot.put = () => jsonResponse(404, { message: "Unknown Member", code: 10007 });
  assert.equal(await creator(world, session), "join");
  assert.equal(world.db.sql.prepare("SELECT state FROM roles").get().state, "absent");
  at(world, 59);
  assert.equal(await creator(world, session), "join");
  assert.equal(puts(world), 1);
  at(world, 60);
  world.bot.put = () => jsonResponse(404, { message: "Unknown User", code: 10013 });
  assert.equal(await creator(world, session), "join");
  assert.equal(puts(world), 2);
  at(world, 120);
  world.bot.put = () => new Response(null, { status: 204 });
  assert.equal(await creator(world, session), "given");
  assert.equal(puts(world), 3);
});

test("Discord down or busy: nothing is said, and it is asked again after ten minutes", async () => {
  for (const answer of [
    () => new Response("", { status: 502 }),
    () => jsonResponse(429, { message: "You are being rate limited.", retry_after: 1 }),
    () => { throw new TypeError("network"); },
  ]) {
    const world = setup({ env: CREATOR_ENV });
    const { session } = await world.answered(review());
    world.bot.put = answer;
    assert.equal(await creator(world, session), null);
    assert.equal(world.db.sql.prepare("SELECT state FROM roles").get().state, "failed");
    at(world, 10 * 60 - 1);
    assert.equal(await creator(world, session), null);
    assert.equal(puts(world), 1);
    at(world, 10 * 60);
    world.bot.put = () => new Response(null, { status: 204 });
    assert.equal(await creator(world, session), "given");
    assert.equal(puts(world), 2);
  }
});

test("a bot set up wrong: nothing is said, and it is asked again after an hour", async () => {
  for (const answer of [
    () => jsonResponse(403, { message: "Missing Permissions", code: 50013 }),
    () => jsonResponse(401, { message: "401: Unauthorized", code: 0 }),
    () => jsonResponse(404, { message: "Unknown Role", code: 10011 }),
    () => new Response("not found", { status: 404 }),
  ]) {
    const world = setup({ env: CREATOR_ENV });
    const { session } = await world.answered(review());
    world.bot.put = answer;
    assert.equal(await creator(world, session), null);
    assert.equal(world.db.sql.prepare("SELECT state FROM roles").get().state, "misconfigured");
    at(world, 60 * 60 - 1);
    assert.equal(await creator(world, session), null);
    assert.equal(puts(world), 1);
    at(world, 60 * 60);
    assert.equal(await creator(world, session), null);
    assert.equal(puts(world), 2);
  }
});

test("without a usable token or server the feature is off: no Discord call, creator null", async () => {
  for (const env of [
    {},
    { DISCORD_GUILD_ID: GUILD, CREATOR_ROLE_ID: ROLE },
    { ...CREATOR_ENV, DISCORD_BOT_TOKEN: "short" },
    { ...CREATOR_ENV, DISCORD_GUILD_ID: undefined },
    { ...CREATOR_ENV, DISCORD_GUILD_ID: "not-a-server" },
  ]) {
    const world = setup({ env });
    const { session } = await world.answered(review());
    assert.deepEqual(Object.keys(await list(world, session)).sort(), ["creator", "submissions"]);
    assert.equal(await creator(world, session), null);
    assert.equal(puts(world) + lookups(world), 0);
    assert.equal((await (await world.request("GET", "/config")).json()).creator_role, false);
  }
  const on = setup({ env: CREATOR_ENV });
  assert.equal((await (await on.request("GET", "/config")).json()).creator_role, true);
});

test("check-only, problems, declined and drafts never ask Discord", async () => {
  const world = setup({ env: CREATOR_ENV });
  const passed = await world.answered(
    { ok: true, check_only: true, entry: "maker.check", version: "1.0.0", report: "", pull: null, failed: false },
    { check_only: true });
  await world.answered({ ok: false, check_only: false, entry: "maker.bad", version: "1.0.0", report: "x", pull: null, failed: false });
  await world.answered(review());
  assert.equal((await world.request("POST", "/declined", {
    token: world.declinedOidc(), body: { entry: "maker.neon", version: "1.0.0", pull: 7 },
  })).status, 204);
  await createDraft(world, passed.session);
  const answer = await list(world, passed.session);
  assert.deepEqual(answer.submissions.map((s) => s.state).sort(), ["declined", "draft", "passed", "problems"]);
  assert.equal(answer.creator, null);
  assert.equal(await creator(world, passed.session), null);
  assert.equal(puts(world) + lookups(world), 0);
  assert.equal(world.db.sql.prepare("SELECT COUNT(*) AS n FROM roles").get().n, 0);
});

test("CREATOR_ROLE_AT=listed waits for the theme to be listed", async () => {
  const world = setup({ env: { ...CREATOR_ENV, CREATOR_ROLE_AT: "listed" } });
  const { session } = await world.answered(review());
  assert.equal(await creator(world, session), null);
  assert.equal(puts(world), 0);
  world.index = indexWith([{ kind: "theme", id: "maker.neon", name: "Neon", author: "A", version: "1.0.0", earlier: [] }]);
  assert.equal((await world.request("POST", "/published", { token: world.publishOidc() })).status, 204);
  assert.equal(await creator(world, session), "given");
  assert.equal(puts(world), 1);
});

test("an upload in review older than the newest ten still counts", async () => {
  const world = setup({ env: { ...CREATOR_ENV, DAILY_PER_ACCOUNT: "20" } });
  const { session } = await world.answered(review());
  for (let i = 1; i <= 10; i++) {
    at(world, i);
    await createDraft(world, session);
  }
  const answer = await list(world, session);
  assert.ok(answer.submissions.every((s) => s.state === "draft"));
  assert.equal(answer.creator, "given");
  assert.equal(puts(world), 1);
});

test("a role named in place of its ID is looked up once and kept", async () => {
  const world = setup({ env: { ...CREATOR_ENV, CREATOR_ROLE_ID: undefined } });
  const one = await world.answered(review());
  const two = await world.answered(review("maker.other"), {}, OTHER_USER);
  assert.equal(await creator(world, one.session), "given");
  assert.equal(await creator(world, two.session), "given");
  assert.equal(lookups(world), 1);
  const [lookup] = world.web.to("GET", `${API}/guilds/${GUILD}/roles`);
  assert.equal(lookup.headers.get("Authorization"), "Bot " + BOT_TOKEN);
  assert.deepEqual(world.web.to("PUT", `${API}/guilds/`).map((call) => call.url), [
    PUT_URL, `${API}/guilds/${GUILD}/members/${OTHER_USER}/roles/${ROLE}`,
  ]);
});

test("a role name that matches no role, or two, is set up wrong; the lookup is tried again after a minute", async () => {
  for (const roles of [
    [{ id: GUILD, name: "@everyone" }, { id: "555555555555555555", name: "creator" }],
    [{ id: ROLE, name: "Creator" }, { id: "555555555555555555", name: "Creator" }],
  ]) {
    const world = setup({ env: { ...CREATOR_ENV, CREATOR_ROLE_ID: undefined } });
    world.bot.roles = roles;
    const one = await world.answered(review());
    const two = await world.answered(review("maker.other"), {}, OTHER_USER);
    const lines = await logged(async () => assert.equal(await creator(world, one.session), null));
    assert.deepEqual(lines, ["upload service: creator role misconfigured 200"]);
    assert.equal(world.db.sql.prepare("SELECT state FROM roles").get().state, "misconfigured");
    // Another account within the minute doesn't look it up again.
    assert.equal(await creator(world, two.session), null);
    assert.equal(lookups(world), 1);
    assert.equal(puts(world), 0);
    at(world, 61);
    world.bot.roles = [{ id: ROLE, name: "Creator" }];
    assert.equal(await creator(world, one.session), null); // its own retry waits an hour
    const three = await world.answered(review("maker.third"), {}, "222222222222222222");
    assert.equal(await creator(world, three.session), "given");
    assert.equal(lookups(world), 2);
  }
});

test("a role lookup that fails is a Discord failure, not a setup one", async () => {
  const world = setup({ env: { ...CREATOR_ENV, CREATOR_ROLE_ID: undefined } });
  world.web.on("GET", `${API}/guilds/${GUILD}/roles`, () => new Response("", { status: 503 }));
  const { session } = await world.answered(review());
  assert.equal(await creator(world, session), null);
  assert.equal(world.db.sql.prepare("SELECT state FROM roles").get().state, "failed");
  assert.equal(puts(world), 0);
});

test("a CREATOR_ROLE_ID that isn't an ID is set up wrong, never looked up by name", async () => {
  const world = setup({ env: { ...CREATOR_ENV, CREATOR_ROLE_ID: "Creator" } });
  const { session } = await world.answered(review());
  assert.equal(await creator(world, session), null);
  assert.equal(world.db.sql.prepare("SELECT state FROM roles").get().state, "misconfigured");
  assert.equal(puts(world) + lookups(world), 0);
});

test("a broken database or Discord in the role step never fails the list", async () => {
  const world = setup({ env: CREATOR_ENV });
  const { session, id } = await world.answered(review());
  world.bot.put = () => { throw new Error("Discord is gone " + BOT_TOKEN); };
  const thrown = await list(world, session);
  assert.equal(thrown.creator, null);
  assert.deepEqual(thrown.submissions.map((s) => s.id), [id]);

  for (const failOnce of [2, 3]) {
    // The list's own query passes; one of the role step's queries (reading the row, or writing it) fails.
    const broken = setup({ env: CREATOR_ENV });
    const sent = await broken.answered(review());
    broken.db.failOnce = failOnce;
    const lines = await logged(async () => {
      const answer = await list(broken, sent.session);
      assert.deepEqual(answer.submissions.map((s) => s.id), [sent.id]);
      assert.equal(answer.creator, null);
    });
    assert.ok(lines.every((line) => !line.includes("D1_ERROR")), lines.join("\n"));
  }
});

test("the bot token, the account and the owner hash are never in an answer or the log", async () => {
  const world = setup({ env: { ...CREATOR_ENV, CREATOR_ROLE_ID: undefined } });
  const bodies = [];
  let owner;
  const lines = await logged(async () => {
    const { session, id } = await world.answered(review());
    owner = world.db.record(id).owner;
    for (const answer of [
      () => jsonResponse(404, { message: "Unknown Member " + BOT_TOKEN, code: 10007 }),
      () => { throw new Error("down " + BOT_TOKEN + " " + USER); },
      () => jsonResponse(403, { message: BOT_TOKEN }),
      () => new Response(null, { status: 204 }),
    ]) {
      world.bot.put = answer;
      world.clock.now += 2 * 60 * 60 * 1000;
      const now = await fresh(world, session);
      for (const path of ["/submissions", "/me", `/submissions/${id}`, "/config"]) {
        bodies.push(await (await world.request("GET", path, { session: now })).text());
      }
    }
  });
  assert.ok(bodies.some((body) => body.includes('"creator":"given"')));
  assert.ok(lines.filter((line) => line.startsWith("upload service: creator role")).length >= 4);
  for (const text of [...bodies, ...lines]) {
    assert.ok(!text.includes(BOT_TOKEN), text);
    assert.ok(!text.includes(USER), text);
    assert.ok(!text.includes(owner), text);
    assert.ok(!text.includes(`/members/`), text);
  }
});

test("only the list asks Discord, not /me, a single submission or the workflows", async () => {
  const world = setup({ env: CREATOR_ENV });
  const { session, id } = await world.answered(review());
  await world.request("GET", "/me", { session });
  await world.request("GET", `/submissions/${id}`, { session });
  await world.request("POST", "/published", { token: world.publishOidc() });
  assert.equal(puts(world), 0);
  assert.equal((await list(world, session)).creator, "given");
  assert.equal(puts(world), 1);
});
