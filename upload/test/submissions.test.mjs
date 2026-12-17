import { test } from "node:test";
import assert from "node:assert/strict";
import {
  setup, submissionBody, createDraft, uploadAll, sentSubmission, jsonResponse, verifyAppJwt,
  USER, OTHER_USER, REPO, RUN_URL, START, THEME_BYTES, SHOT_BYTES,
} from "./helpers.mjs";

async function errorOf(response) {
  const body = await response.json();
  assert.equal(typeof body.message, "string");
  assert.ok(body.message.length > 10);
  assert.doesNotMatch(body.message, /github|issue|form\b|!/i);
  return body.error;
}

test("/config answers without a session", async () => {
  const world = setup({ env: { OPEN: "false" } });
  const response = await world.request("GET", "/config");
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), {
    open: false, limits: { account: 3, total: 50 }, caps: { theme: 1048576, shot: 2097152, shots: 5 }, creator_role: false, reports: false,
  });
  const open = setup({ env: { DAILY_PER_ACCOUNT: "5", DAILY_TOTAL: "9" } });
  assert.deepEqual(await (await open.request("GET", "/config")).json(), {
    open: true, limits: { account: 5, total: 9 }, caps: { theme: 1048576, shot: 2097152, shots: 5 }, creator_role: false, reports: false,
  });
});

test("/me needs a session and tells what is left today", async () => {
  const world = setup();
  assert.equal(await errorOf(await world.request("GET", "/me")), "signed-out");
  const session = await world.session();
  assert.deepEqual(await (await world.request("GET", "/me", { session })).json(), { name: "Maker One", left: 3, allowed: true });
  // Starting an upload doesn't use one up; sending a theme for review does; a check-only one doesn't.
  await createDraft(world, session);
  assert.equal((await (await world.request("GET", "/me", { session })).json()).left, 3);
  await sentSubmission(world);
  assert.equal((await (await world.request("GET", "/me", { session })).json()).left, 2);
  await sentSubmission(world, { check_only: true, shots: [] }, { shots: [] });
  assert.equal((await (await world.request("GET", "/me", { session })).json()).left, 2);
});

test("while closed only testers are allowed", async () => {
  const world = setup({ env: { OPEN: "false", TESTERS: ` ${OTHER_USER} , 5 ` } });
  const maker = await world.session(USER);
  const tester = await world.session(OTHER_USER, "Tester");
  assert.deepEqual(await (await world.request("GET", "/me", { session: maker })).json(), {
    name: "Maker One", left: 0, allowed: false, reason: "closed", message: "Uploading here isn't open to everyone yet. It opens soon.",
  });
  // An account that isn't allowed costs no storage call.
  assert.equal(world.db.queries, 0);
  assert.equal((await (await world.request("GET", "/me", { session: tester })).json()).allowed, true);
  const refused = await world.request("POST", "/submissions", { session: maker, body: submissionBody() });
  assert.equal(refused.status, 403);
  const body = await refused.json();
  assert.equal(body.error, "closed");
  assert.equal(body.message, "Uploading here isn't open to everyone yet. It opens soon.");
  assert.equal(world.kv.writes, 0);
  assert.equal(world.db.count("new:all"), 0);
  const accepted = await world.request("POST", "/submissions", { session: tester, body: submissionBody() });
  assert.equal(accepted.status, 201);
});

test("OPEN must be exactly \"true\"", async () => {
  const world = setup({ env: { OPEN: "TRUE" } });
  const session = await world.session();
  assert.equal((await world.request("POST", "/submissions", { session, body: submissionBody() })).status, 403);
});

test("POST /submissions counts first, then stores the record", async () => {
  const world = setup();
  const session = await world.session();
  const response = await world.request("POST", "/submissions", {
    session, body: { ...submissionBody({ source: "https://example.com/theme" }), extra: "dropped" },
  });
  assert.equal(response.status, 201);
  const { id } = await response.json();
  assert.match(id, /^[0-9a-f]{32}$/);
  // Nothing goes into KV until a file is uploaded.
  assert.equal(world.kv.writes, 0);
  const record = world.db.record(id);
  assert.match(record.owner, /^[0-9a-f]{64}$/);
  assert.equal(record.state, "draft");
  assert.equal(record.source, "https://example.com/theme");
  assert.equal(record.extra, undefined);
  assert.equal(world.db.column(id, "owner"), record.owner);
  assert.equal(world.db.column(id, "state"), "draft");
  assert.equal(world.db.column(id, "wait"), null);
  // The counts are in D1, never in KV. A started upload isn't yet a theme sent.
  assert.equal(world.db.count("new:all"), 1);
  assert.equal(world.db.count(`new:${record.owner}`), 1);
  assert.equal(world.db.count("sent:all"), 0);
  assert.equal(world.db.count(`bytes:${record.owner}`), 17);
  assert.equal(world.db.count("bytes:all"), 17);
  // The Discord ID and the Discord name are stored nowhere: not in the record, not in a count's name.
  const stored = JSON.stringify(world.db.sql.prepare("SELECT * FROM submissions").all())
    + JSON.stringify(world.db.sql.prepare("SELECT * FROM counters").all());
  assert.ok(!stored.includes(USER));
  assert.ok(!stored.includes("Maker One"));
  assert.equal(record.discord, undefined);
  assert.equal(record.name, undefined);
});

test("a submission is kept for 30 days", async () => {
  const world = setup();
  const session = await world.session();
  const id = await createDraft(world, session);
  world.clock.now = START + 29 * 86400_000;
  assert.equal((await world.request("GET", `/submissions/${id}`, { session: await world.session() })).status, 200);
  world.clock.now = START + 30 * 86400_000 + 1000;
  assert.equal((await world.request("GET", `/submissions/${id}`, { session: await world.session() })).status, 404);
  // The first request of a new day clears what is past its time.
  assert.equal(world.db.record(id), null);
});

test("what one account may store in a day is limited by the sizes it announces", async () => {
  const world = setup({ env: { DAILY_PER_ACCOUNT: "10" } });
  const session = await world.session();
  const big = { shots: Array.from({ length: 5 }, () => ({ type: "image/png", size: 2 * 1024 * 1024 })) };
  // Two uploads of 10 MiB and a bit fit in 24 MiB; a third doesn't, and it changes nothing.
  await createDraft(world, session, big);
  await createDraft(world, session, big);
  const owner = world.db.sql.prepare("SELECT owner FROM submissions LIMIT 1").get().owner;
  const before = world.db.count(`bytes:${owner}`);
  const refused = await world.request("POST", "/submissions", { session, body: submissionBody(big) });
  assert.equal(refused.status, 429);
  assert.match((await refused.json()).message, /smaller screenshots/);
  assert.equal(world.db.count(`bytes:${owner}`), before);
  assert.equal(world.db.count(`new:${owner}`), 2);
  assert.equal(world.db.count("new:all"), 2);
  // A small one still fits.
  await createDraft(world, session);
});

test("an account younger than MIN_ACCOUNT_AGE_DAYS can't upload; a tester can", async () => {
  // A Discord ID starts with the time the account was made.
  const made = (ms) => String((BigInt(ms) - 1420070400000n) << 22n);
  const young = made(START - 6 * 86400_000);
  const old = made(START - 8 * 86400_000);
  const world = setup({ env: { MIN_ACCOUNT_AGE_DAYS: "7", TESTERS: "" } });
  const refused = await world.request("POST", "/submissions", { session: await world.session(young), body: submissionBody() });
  assert.equal(refused.status, 403);
  const body = await refused.json();
  assert.equal(body.error, "too-new");
  assert.match(body.message, /7 days old/);
  const me = await (await world.request("GET", "/me", { session: await world.session(young) })).json();
  assert.equal(me.allowed, false);
  assert.equal(me.reason, "too-new");
  assert.equal(me.message, body.message);
  assert.equal(world.db.queries, 0);
  assert.equal((await world.request("POST", "/submissions", { session: await world.session(old), body: submissionBody() })).status, 201);
  // Off unless it is set, and a tester is never held back by it.
  const off = setup();
  assert.equal((await off.request("POST", "/submissions", { session: await off.session(young), body: submissionBody() })).status, 201);
  const tester = setup({ env: { MIN_ACCOUNT_AGE_DAYS: "7", TESTERS: young } });
  assert.equal((await tester.request("POST", "/submissions", { session: await tester.session(young), body: submissionBody() })).status, 201);
});

test("POST /submissions refuses bad input", async () => {
  const world = setup();
  const session = await world.session();
  const cases = [
    [{ kind: "plugin" }, 400, "invalid"],
    [{ file: { name: "x.rar", size: 10 } }, 415, "wrong-type"],
    [{ file: { name: "../x.zip", size: 10 } }, 400, "invalid"],
    [{ file: { name: "x.zip", size: 8 * 1024 * 1024 + 1 } }, 413, "too-large"],
    [{ file: { name: "x.zip", size: 0 } }, 400, "invalid"],
    [{ file: { name: "x.zip", size: "10" } }, 400, "invalid"],
    [{ shots: [] }, 400, "invalid"],
    [{ shots: Array(6).fill({ type: "image/png", size: 1 }) }, 400, "invalid"],
    [{ shots: [{ type: "image/gif", size: 1 }] }, 415, "wrong-type"],
    [{ shots: [{ type: "image/png", size: 4 * 1024 * 1024 + 1 }] }, 413, "too-large"],
    [{ tags: ["dark", "light", "retro", "tv", "layout"] }, 400, "invalid"],
    [{ tags: ["shiny"] }, 400, "invalid"],
    [{ tags: ["dark", "dark"] }, 400, "invalid"],
    [{ tags: "dark" }, 400, "invalid"],
    [{ source: "http://example.com" }, 400, "invalid"],
    [{ source: "https://" + "a".repeat(195) }, 400, "invalid"],
    [{ source: "javascript:alert(1)" }, 400, "invalid"],
    [{ source: 5 }, 400, "invalid"],
    [{ check_only: "yes" }, 400, "invalid"],
    [{ confirm: { own: true, names: true } }, 400, "invalid"],
    [{ confirm: { own: true, names: true, rules: "true" } }, 400, "invalid"],
  ];
  for (const [overrides, status, code] of cases) {
    const response = await world.request("POST", "/submissions", { session, body: submissionBody(overrides) });
    assert.equal(response.status, status, JSON.stringify(overrides));
    assert.equal(await errorOf(response), code, JSON.stringify(overrides));
  }
  const notJson = await world.request("POST", "/submissions", { session, body: "{not json", headers: { "Content-Type": "application/json" } });
  assert.equal(notJson.status, 400);
  const huge = await world.request("POST", "/submissions", { session, body: { ...submissionBody(), pad: "x".repeat(20000) } });
  assert.equal(huge.status, 413);
  assert.equal(world.kv.writes, 0);
});

test("a check-only run doesn't need the confirmations", async () => {
  const world = setup();
  const session = await world.session();
  const response = await world.request("POST", "/submissions", { session, body: submissionBody({ check_only: true, confirm: undefined }) });
  assert.equal(response.status, 201);
});

test("a source link of exactly 200 characters is taken", async () => {
  const world = setup();
  const session = await world.session();
  const source = "https://e.com/" + "a".repeat(200 - 14);
  assert.equal(source.length, 200);
  assert.equal((await world.request("POST", "/submissions", { session, body: submissionBody({ source }) })).status, 201);
});

test("the daily limit per account counts themes sent for review", async () => {
  const world = setup();
  for (let i = 0; i < 3; i++) await sentSubmission(world);
  const session = await world.session();
  const id = await createDraft(world, session);
  await uploadAll(world, session, id);
  const refused = await world.request("POST", `/submissions/${id}/send`, { session });
  assert.equal(refused.status, 429);
  assert.equal(await errorOf(refused), "limit");
  assert.equal(world.db.record(id).state, "draft");
  assert.equal((await (await world.request("GET", "/me", { session })).json()).left, 0);
  // Nothing was started for it, and it can be sent the next UTC day.
  assert.equal(world.web.to("POST", `https://api.github.com/repos/${REPO}/actions/workflows/upload.yml/dispatches`).length, 3);
  // Another account still can.
  const other = await world.session(OTHER_USER);
  const theirs = await createDraft(world, other);
  await uploadAll(world, other, theirs);
  assert.equal((await world.request("POST", `/submissions/${theirs}/send`, { session: other })).status, 202);
  world.clock.now = Date.UTC(2026, 11, 14, 0, 0, 1);
  assert.equal((await world.request("POST", `/submissions/${id}/send`, { session: await world.session() })).status, 202);
});

test("a full check has its own limit and doesn't use up the themes the catalogue takes", async () => {
  const world = setup({ env: { DAILY_PER_ACCOUNT: "2", DAILY_TOTAL: "2" } });
  const check = { check_only: true, shots: [] };
  for (let i = 0; i < 4; i++) await sentSubmission(world, check, { shots: [] });
  assert.equal(world.db.count("sent:all"), 0);
  assert.equal(world.db.count("check:all"), 4);
  // The theme for review still goes through.
  await sentSubmission(world);
  assert.equal(world.db.count("sent:all"), 1);
  // A fifth check today is one too many for the account (twice the per-account limit).
  const session = await world.session();
  const id = await createDraft(world, session, check);
  await uploadAll(world, session, id, { shots: [] });
  const refused = await world.request("POST", `/submissions/${id}/send`, { session });
  assert.equal(refused.status, 429);
  assert.match((await refused.json()).message, /full checks/);
  assert.equal(world.db.count("check:all"), 4);
  // And one too many for the catalogue (twice the total), which another account is told in other words.
  const other = await world.session(OTHER_USER);
  const theirs = await createDraft(world, other, check);
  await uploadAll(world, other, theirs, { shots: [] });
  const full = await world.request("POST", `/submissions/${theirs}/send`, { session: other });
  assert.equal(full.status, 429);
  assert.match((await full.json()).message, /catalogue has run/);
});

test("the daily limit for everyone counts themes sent for review", async () => {
  const world = setup({ env: { DAILY_TOTAL: "2" } });
  await sentSubmission(world, {}, {}, USER);
  await sentSubmission(world, {}, {}, OTHER_USER);
  const session = await world.session("555555555555");
  const id = await createDraft(world, session);
  await uploadAll(world, session, id);
  const refused = await world.request("POST", `/submissions/${id}/send`, { session });
  assert.equal(refused.status, 429);
  const body = await refused.json();
  assert.equal(body.error, "limit");
  assert.match(body.message, /catalogue/);
  // The account's own count went back down with the refusal.
  assert.equal(world.db.count(`sent:${world.db.record(id).owner}`), 0);
});

test("uploads started are limited too, before anything is stored", async () => {
  const world = setup({ env: { DAILY_PER_ACCOUNT: "1", DAILY_DRAFTS: "6" } });
  const session = await world.session();
  for (let i = 0; i < 3; i++) await createDraft(world, session);
  const rows = () => world.db.sql.prepare("SELECT COUNT(*) AS n FROM submissions").get().n;
  const refused = await world.request("POST", "/submissions", { session, body: submissionBody() });
  assert.equal(refused.status, 429);
  assert.match((await refused.json()).message, /started/);
  assert.equal(rows(), 3);
  // Six in all (DAILY_DRAFTS): another account gets three, a third account none.
  const other = await world.session(OTHER_USER);
  for (let i = 0; i < 3; i++) await createDraft(world, other);
  const third = await world.request("POST", "/submissions", { session: await world.session("555555555555"), body: submissionBody() });
  assert.equal(third.status, 429);
  assert.match((await third.json()).message, /catalogue/);
  assert.equal(rows(), 6);
  assert.equal(world.db.count("bytes:all"), 6 * 17);
  assert.equal(world.kv.writes, 0);
});

test("requests at the same moment can't pass a limit", async () => {
  const world = setup({ env: { DAILY_PER_ACCOUNT: "1", DAILY_TOTAL: "50" } });
  const session = await world.session();
  // Twenty uploads started at once on an account that may start three.
  const made = await Promise.all(Array.from({ length: 20 }, () =>
    world.request("POST", "/submissions", { session, body: submissionBody() })));
  assert.equal(made.filter((r) => r.status === 201).length, 3);
  assert.equal(made.filter((r) => r.status === 429).length, 17);
  assert.equal(world.db.sql.prepare("SELECT COUNT(*) AS n FROM submissions").get().n, 3);
  assert.equal(world.db.count("new:all"), 3);
  assert.equal(world.db.count("bytes:all"), 3 * 17);

  // The three sent at once on an account that may send one a day: one starts the checks.
  const ids = await Promise.all(made.filter((r) => r.status === 201).map(async (r) => (await r.json()).id));
  for (const id of ids) await uploadAll(world, session, id);
  const sent = await Promise.all(ids.map((id) => world.request("POST", `/submissions/${id}/send`, { session })));
  assert.deepEqual(sent.map((r) => r.status).sort(), [202, 429, 429]);
  assert.equal(world.web.to("POST", `https://api.github.com/repos/${REPO}/actions/workflows/upload.yml/dispatches`).length, 1);
  assert.equal(world.db.count("sent:all"), 1);
});

test("one submission sent many times at once starts the checks once", async () => {
  const world = setup();
  const session = await world.session();
  const id = await createDraft(world, session);
  await uploadAll(world, session, id);
  const sent = await Promise.all(Array.from({ length: 8 }, () => world.request("POST", `/submissions/${id}/send`, { session })));
  assert.equal(sent.filter((r) => r.status === 202).length, 1);
  assert.equal(sent.filter((r) => r.status === 409).length, 7);
  assert.equal(world.web.to("POST", `https://api.github.com/repos/${REPO}/actions/workflows/upload.yml/dispatches`).length, 1);
  assert.equal(world.db.count("sent:all"), 1);
  assert.equal(world.db.record(id).state, "checking");
});

test("sends either side of midnight start the checks once too", async () => {
  const world = setup();
  const before = Date.UTC(2026, 11, 13, 23, 59, 59);
  world.clock.now = before;
  const session = await world.session();
  const id = await createDraft(world, session);
  await uploadAll(world, session, id);
  // A clock that reads 23:59:59 and 00:00:01 in turn: the day's counts can't be what holds the second send back.
  let reads = 0;
  Object.defineProperty(world.clock, "now", { configurable: true, get: () => before + (reads++ % 2) * 2000 });
  const sent = await Promise.all(Array.from({ length: 8 }, () => world.request("POST", `/submissions/${id}/send`, { session })));
  Object.defineProperty(world.clock, "now", { configurable: true, writable: true, value: before + 2000 });
  assert.equal(sent.filter((r) => r.status === 202).length, 1);
  assert.equal(sent.filter((r) => r.status === 409).length, 7);
  assert.equal(world.web.to("POST", `https://api.github.com/repos/${REPO}/actions/workflows/upload.yml/dispatches`).length, 1);
  assert.equal(world.db.record(id).state, "checking");
});

test("a send that was cut off is never started again and reads as failed", async () => {
  const world = setup();
  const session = await world.session();
  const id = await createDraft(world, session);
  await uploadAll(world, session, id);
  // The checks start, then the last write of the record fails: it is left "sending".
  const dispatch = `https://api.github.com/repos/${REPO}/actions/workflows/upload.yml/dispatches`;
  world.web.on("POST", dispatch, () => {
    world.db.failOnce = 1;
    return jsonResponse(200, { workflow_run_id: 42, html_url: RUN_URL });
  });
  assert.equal((await world.request("POST", `/submissions/${id}/send`, { session })).status, 500);
  assert.equal(world.db.column(id, "state"), "sending");
  const read = async () => (await (await world.request("GET", `/submissions/${id}`, { session })).json()).state;
  assert.equal(await read(), "checking");
  // The run that was started finds nothing to check.
  assert.equal((await world.request("GET", `/intake/${id}`, { token: world.oidc() })).status, 404);

  world.clock.now += 121 * 1000;
  assert.equal(await read(), "failed");
  const again = await world.request("POST", `/submissions/${id}/send`, { session });
  assert.equal(again.status, 409);
  assert.equal(await errorOf(again), "already-sent");
  assert.equal(world.web.to("POST", dispatch).length, 1);
});

test("when the checks can't be started the counts go back down", async () => {
  const world = setup();
  const session = await world.session();
  const id = await createDraft(world, session);
  await uploadAll(world, session, id);
  const dispatch = `https://api.github.com/repos/${REPO}/actions/workflows/upload.yml/dispatches`;
  world.web.on("POST", dispatch, () => new Response("{}", { status: 500 }));
  assert.equal((await world.request("POST", `/submissions/${id}/send`, { session })).status, 502);
  assert.equal(world.db.count("sent:all"), 0);
  assert.equal(world.db.count(`once:${id}`), 0);
  world.web.on("POST", dispatch, () => jsonResponse(200, { html_url: RUN_URL }));
  assert.equal((await world.request("POST", `/submissions/${id}/send`, { session })).status, 202);
});

test("without the database nothing is taken", async () => {
  const world = setup();
  const session = await world.session();
  world.db.fail = true;
  const failed = await world.request("POST", "/submissions", { session, body: submissionBody() });
  assert.equal(failed.status, 500);
  assert.equal(world.kv.writes, 0);
  delete world.env.DB;
  const unset = await world.request("POST", "/submissions", { session, body: submissionBody() });
  assert.equal(unset.status, 500);
  assert.equal((await unset.json()).error, "not-configured");
  assert.equal(world.kv.writes, 0);
});

test("a count that fails half way leaves nothing raised and nothing started", async () => {
  const world = setup();
  const session = await world.session();
  const id = await createDraft(world, session);
  await uploadAll(world, session, id);
  const owner = world.db.record(id).owner;
  // Sending reads the record, takes it, then raises two counts, one call each: the second count fails.
  world.db.failOnce = 4;
  const failed = await world.request("POST", `/submissions/${id}/send`, { session });
  assert.equal(failed.status, 500);
  assert.equal(world.db.count(`sent:${owner}`), 0);
  assert.equal(world.db.count("sent:all"), 0);
  assert.equal(world.web.to("POST", `https://api.github.com/repos/${REPO}/actions/workflows/upload.yml/dispatches`).length, 0);
  assert.equal(world.db.record(id).state, "draft");
  assert.equal((await world.request("POST", `/submissions/${id}/send`, { session })).status, 202);

  // The same when an upload is started: the second count fails, the first is lowered, nothing is stored.
  const writes = world.kv.writes;
  world.db.failOnce = 2;
  assert.equal((await world.request("POST", "/submissions", { session, body: submissionBody() })).status, 500);
  assert.equal(world.db.count(`new:${owner}`), 1);
  assert.equal(world.db.count("new:all"), 1);
  assert.equal(world.kv.writes, writes);
});

test("the gate is checked on every step, not only when an upload is started", async () => {
  const world = setup({ env: { OPEN: "false", TESTERS: USER } });
  const session = await world.session();
  const id = await createDraft(world, session);
  // The account is taken off the testers' list while its draft is waiting.
  world.env.TESTERS = OTHER_USER;
  const reads = world.kv.writes;
  for (const [method, path, extra] of [
    ["PUT", `/submissions/${id}/theme`, { body: THEME_BYTES, headers: { "Content-Length": String(THEME_BYTES.length) } }],
    ["POST", `/submissions/${id}/send`, {}],
    ["GET", `/submissions/${id}`, {}],
    ["GET", "/submissions", {}],
  ]) {
    const response = await world.request(method, path, { session, ...extra });
    assert.equal(response.status, 403, `${method} ${path}`);
    assert.equal((await response.json()).error, "closed");
  }
  assert.equal(world.kv.writes, reads);
});

test("uploading the theme and the screenshots", async () => {
  const world = setup();
  const session = await world.session();
  const id = await createDraft(world, session);
  await uploadAll(world, session, id);
  const theme = world.kv.map.get(`sub/${id}/theme`);
  assert.deepEqual([...theme.bytes], [...THEME_BYTES]);
  assert.deepEqual(theme.metadata, { type: "application/octet-stream", size: 10 });
  assert.equal(theme.expiration, START / 1000 + 86400);
  assert.deepEqual(world.kv.map.get(`sub/${id}/shot/1`).metadata, { type: "image/png", size: 4 });
  assert.deepEqual(world.kv.map.get(`sub/${id}/shot/2`).metadata, { type: "image/jpeg", size: 3 });
});

test("uploads are refused when they don't match what was announced", async () => {
  const world = setup();
  const session = await world.session();
  const id = await createDraft(world, session);
  const put = (path, body, headers) => world.request("PUT", `/submissions/${id}/${path}`, { session, body, headers });

  // Too large by its header: refused before anything is read.
  let response = await put("theme", new Uint8Array(1), { "Content-Length": String(9 * 1024 * 1024) });
  assert.equal(response.status, 413);
  assert.equal(await errorOf(response), "too-large");
  response = await put("theme", new Uint8Array(3), { "Content-Length": "3" });
  assert.equal(response.status, 400);
  assert.equal(await errorOf(response), "invalid");
  response = await put("shots/1", new Uint8Array(4), { "Content-Length": "4", "Content-Type": "image/jpeg" });
  assert.equal(response.status, 415);
  response = await put("shots/3", new Uint8Array(4), { "Content-Length": "4", "Content-Type": "image/png" });
  assert.equal(response.status, 404);
  response = await world.request("PUT", `/submissions/${id}/theme`, { session });
  assert.equal(response.status, 400);
  assert.equal(world.kv.has(`sub/${id}/theme`), false);
});

test("a too-large shot is refused with 413", async () => {
  const world = setup();
  const session = await world.session();
  const id = await createDraft(world, session, { shots: [{ type: "image/png", size: 2 * 1024 * 1024 }] });
  const response = await world.request("PUT", `/submissions/${id}/shots/1`, {
    session, body: new Uint8Array(1), headers: { "Content-Length": String(2 * 1024 * 1024 + 1), "Content-Type": "image/png" },
  });
  assert.equal(response.status, 413);
  // And when the page announces one: 2 MiB and a byte for a screenshot, 1 MiB and a byte for the theme.
  for (const over of [{ shots: [{ type: "image/png", size: 2 * 1024 * 1024 + 1 }] }, { file: { name: "a.zip", size: 1024 * 1024 + 1 } }]) {
    const refused = await world.request("POST", "/submissions", { session, body: submissionBody(over) });
    assert.equal(refused.status, 413);
    assert.match((await refused.json()).message, /MiB/);
  }
});

test("a piece can be uploaded once only", async () => {
  const world = setup();
  const session = await world.session();
  const id = await createDraft(world, session);
  const put = () => world.request("PUT", `/submissions/${id}/theme`, {
    session, body: THEME_BYTES, headers: { "Content-Length": "10" },
  });
  assert.equal((await put()).status, 204);
  const again = await put();
  assert.equal(again.status, 409);
  assert.equal(await errorOf(again), "already-sent");
});

test("one piece sent many times at once is written once", async () => {
  const world = setup();
  const session = await world.session();
  const id = await createDraft(world, session);
  const writes = world.kv.writes;
  const put = () => world.request("PUT", `/submissions/${id}/theme`, {
    session, body: THEME_BYTES, headers: { "Content-Length": String(THEME_BYTES.length) },
  });
  const all = await Promise.all(Array.from({ length: 6 }, put));
  assert.equal(all.filter((r) => r.status === 204).length, 1);
  assert.equal(all.filter((r) => r.status === 409).length, 5);
  assert.equal(world.kv.writes, writes + 1);
});

test("a body that isn't as long as it announced is stored nowhere", async () => {
  const world = setup();
  const session = await world.session();
  const id = await createDraft(world, session);
  const announced = String(THEME_BYTES.length);
  const longer = new Uint8Array(THEME_BYTES.length + 1);
  longer.set(THEME_BYTES);
  for (const body of [longer, THEME_BYTES.slice(0, THEME_BYTES.length - 1)]) {
    // The header says one size, the body is another: sent as a stream, as a client that lies would.
    const response = await world.request("PUT", `/submissions/${id}/theme`, {
      session, body: new Response(body).body, headers: { "Content-Length": announced },
    });
    assert.equal(response.status, 502);
    assert.equal(await errorOf(response), "storage");
    assert.equal(world.kv.map.size, 0);
  }
  // The piece wasn't used up by the failures.
  const good = await world.request("PUT", `/submissions/${id}/theme`, {
    session, body: THEME_BYTES, headers: { "Content-Length": announced },
  });
  assert.equal(good.status, 204);
  assert.equal(world.kv.map.size, 1);
});

test("a claim left by a request that was cut off can be taken again after five minutes", async () => {
  const world = setup();
  const session = await world.session();
  const id = await createDraft(world, session);
  const put = () => world.request("PUT", `/submissions/${id}/theme`, {
    session, body: THEME_BYTES, headers: { "Content-Length": String(THEME_BYTES.length) },
  });
  // What a request leaves when its client goes away mid-upload: the claim, and nothing in storage.
  world.db.sql.prepare("INSERT INTO pieces (id, piece, taken, made) VALUES (?, 'theme', 1, ?)").run(id, Math.floor(world.clock.now / 1000));
  assert.equal((await put()).status, 409);
  world.clock.now += 4 * 60 * 1000;
  assert.equal((await put()).status, 409);
  assert.equal(world.kv.writes, 0);
  world.clock.now += 61 * 1000;
  const all = await Promise.all([put(), put(), put()]);
  assert.deepEqual(all.map((r) => r.status).sort(), [204, 409, 409]);
  assert.equal(world.kv.writes, 1);
  // Stored now: no age frees it again.
  world.clock.now += 30 * 60 * 1000;
  assert.equal((await put()).status, 409);
  assert.equal(world.kv.writes, 1);
});

test("an old claim whose piece is in storage after all isn't written again", async () => {
  const world = setup();
  const session = await world.session();
  const id = await createDraft(world, session);
  const put = () => world.request("PUT", `/submissions/${id}/theme`, {
    session, body: THEME_BYTES, headers: { "Content-Length": String(THEME_BYTES.length) },
  });
  assert.equal((await put()).status, 204);
  // As if noting it as stored had failed: the row still says "being written".
  world.db.sql.prepare("UPDATE pieces SET taken = 1 WHERE id = ?").run(id);
  world.clock.now += 6 * 60 * 1000;
  const again = await put();
  assert.equal(again.status, 409);
  assert.equal(await errorOf(again), "already-sent");
  assert.equal(world.kv.writes, 1);
  assert.equal(world.db.sql.prepare("SELECT taken FROM pieces WHERE id = ?").get(id).taken, 2);
});

test("a late failure doesn't let go of a claim another request took over", async () => {
  const world = setup();
  const session = await world.session();
  const id = await createDraft(world, session);
  const put = () => world.request("PUT", `/submissions/${id}/theme`, {
    session, body: THEME_BYTES, headers: { "Content-Length": String(THEME_BYTES.length) },
  });
  // The first request's write fails only after another request has taken its claim over (a newer claim time).
  const realPut = world.kv.put.bind(world.kv);
  world.kv.put = async () => {
    world.kv.put = realPut;
    world.db.sql.prepare("UPDATE pieces SET made = made + 400 WHERE id = ?").run(id);
    throw new Error("KV PUT failed: the test failed this write");
  };
  assert.equal((await put()).status, 502);
  assert.equal(world.db.sql.prepare("SELECT taken FROM pieces WHERE id = ?").get(id).taken, 1);
  assert.equal((await put()).status, 409);
});

test("a write that fails leaves the piece free to send again", async () => {
  const world = setup();
  const session = await world.session();
  const id = await createDraft(world, session);
  const put = () => world.request("PUT", `/submissions/${id}/theme`, {
    session, body: THEME_BYTES, headers: { "Content-Length": String(THEME_BYTES.length) },
  });
  world.kv.failPuts = 1;
  const failed = await put();
  assert.equal(failed.status, 502);
  assert.equal(await errorOf(failed), "storage");
  assert.equal((await put()).status, 204);
  assert.equal((await put()).status, 409);
});

test("another account's submission reads as missing everywhere", async () => {
  const world = setup();
  const session = await world.session();
  const id = await createDraft(world, session);
  const other = await world.session(OTHER_USER);
  const calls = [
    ["GET", `/submissions/${id}`, {}],
    ["PUT", `/submissions/${id}/theme`, { body: THEME_BYTES, headers: { "Content-Length": "10" } }],
    ["PUT", `/submissions/${id}/shots/1`, { body: SHOT_BYTES[0], headers: { "Content-Length": "4", "Content-Type": "image/png" } }],
    ["POST", `/submissions/${id}/send`, {}],
  ];
  const missing = await world.request("GET", `/submissions/${"0".repeat(32)}`, { session: other });
  const missingBody = await missing.json();
  for (const [method, path, options] of calls) {
    const response = await world.request(method, path, { session: other, ...options });
    assert.equal(response.status, 404, method + " " + path);
    assert.deepEqual(await response.json(), missingBody);
  }
  const list = await (await world.request("GET", "/submissions", { session: other })).json();
  assert.deepEqual(list, { submissions: [], creator: null });
});

test("every page call but /config needs a session", async () => {
  const world = setup();
  const id = "a".repeat(32);
  for (const [method, path] of [
    ["GET", "/me"], ["GET", "/submissions"], ["POST", "/submissions"], ["GET", `/submissions/${id}`],
    ["PUT", `/submissions/${id}/theme`], ["PUT", `/submissions/${id}/shots/1`], ["POST", `/submissions/${id}/send`],
  ]) {
    const response = await world.request(method, path, { headers: { Authorization: "Bearer nonsense.token" } });
    assert.equal(response.status, 401, method + " " + path);
    assert.equal(await errorOf(response), "signed-out");
  }
});

test("sending starts the workflow as the App and marks the submission checking", async () => {
  const world = setup();
  const { session, id } = await sentSubmission(world);

  const [installation] = world.web.to("GET", `https://api.github.com/repos/${REPO}/installation`);
  const jwt = installation.headers.get("Authorization").slice("Bearer ".length);
  const { ok, header, claims } = verifyAppJwt(jwt);
  assert.equal(ok, true);
  assert.deepEqual(header, { alg: "RS256", typ: "JWT" });
  assert.deepEqual(claims, { iat: START / 1000 - 60, exp: START / 1000 + 540, iss: "Iv23liTESTCLIENT" });
  for (const call of world.web.calls.filter((c) => c.url.startsWith("https://api.github.com/"))) {
    assert.equal(call.headers.get("User-Agent"), "scarlett-upload");
    assert.equal(call.headers.get("X-GitHub-Api-Version"), "2022-11-28");
  }
  const [token] = world.web.to("POST", "https://api.github.com/app/installations/99/access_tokens");
  assert.equal(token.headers.get("Authorization"), "Bearer " + jwt);
  assert.deepEqual(JSON.parse(token.body), { repositories: ["scarlett-catalogue"], permissions: { actions: "write" } });
  const [dispatch] = world.web.to("POST", `https://api.github.com/repos/${REPO}/actions/workflows/upload.yml/dispatches`);
  assert.equal(dispatch.headers.get("Authorization"), "Bearer ghs_installation");
  assert.deepEqual(JSON.parse(dispatch.body), { ref: "main", inputs: { submission: id }, return_run_details: true });

  const status = await (await world.request("GET", `/submissions/${id}`, { session })).json();
  assert.deepEqual(status, {
    id, state: "checking", check_only: false, entry: null, version: null, report: null, pull: null, run: RUN_URL,
    updated: START / 1000,
  });
});

test("the installation token is reused while it lasts", async () => {
  const world = setup();
  await sentSubmission(world);
  await sentSubmission(world);
  assert.equal(world.web.to("GET", `https://api.github.com/repos/${REPO}/installation`).length, 1);
  assert.equal(world.web.to("POST", "https://api.github.com/app/installations/99/access_tokens").length, 1);
  assert.equal(world.web.to("POST", `https://api.github.com/repos/${REPO}/actions/workflows/upload.yml/dispatches`).length, 2);
  world.clock.now += 56 * 60 * 1000;
  await sentSubmission(world);
  assert.equal(world.web.to("POST", "https://api.github.com/app/installations/99/access_tokens").length, 2);
});

test("a 204 from the dispatch is taken, with no run link", async () => {
  const world = setup();
  world.web.on("POST", `https://api.github.com/repos/${REPO}/actions/workflows/upload.yml/dispatches`, () => new Response(null, { status: 204 }));
  const { session, id } = await sentSubmission(world);
  const status = await (await world.request("GET", `/submissions/${id}`, { session })).json();
  assert.equal(status.state, "checking");
  assert.equal(status.run, null);
});

test("a dispatch refused with 422 is tried once more without the run's details", async () => {
  const world = setup();
  const dispatch = `https://api.github.com/repos/${REPO}/actions/workflows/upload.yml/dispatches`;
  world.web.on("POST", dispatch, (request) =>
    ("return_run_details" in JSON.parse(request.body)
      ? jsonResponse(422, { message: "Invalid request." })
      : new Response(null, { status: 204 })));
  const { id, session } = await sentSubmission(world);
  const calls = world.web.to("POST", dispatch).map((call) => JSON.parse(call.body));
  assert.deepEqual(calls, [
    { ref: "main", inputs: { submission: id }, return_run_details: true },
    { ref: "main", inputs: { submission: id } },
  ]);
  assert.equal(world.db.record(id).state, "checking");
  assert.equal(world.db.record(id).run_id, null);
  assert.equal((await (await world.request("GET", `/submissions/${id}`, { session })).json()).run, null);
  assert.equal(world.db.count("sent:all"), 1);
});

test("each send logs which way GitHub took it, with the submission's ID and nothing else", async () => {
  const dispatch = `https://api.github.com/repos/${REPO}/actions/workflows/upload.yml/dispatches`;
  const ways = {
    named: null,
    "no-details": () => new Response(null, { status: 204 }),
    "refused-details": (request) =>
      ("return_run_details" in JSON.parse(request.body)
        ? jsonResponse(422, { message: "Invalid request." })
        : new Response(null, { status: 204 })),
  };
  for (const [way, answer] of Object.entries(ways)) {
    const world = setup();
    if (answer) world.web.on("POST", dispatch, answer);
    const lines = [];
    const log = console.log;
    console.log = (...words) => lines.push(words.join(" "));
    let id;
    try {
      ({ id } = await sentSubmission(world));
    } finally {
      console.log = log;
    }
    assert.deepEqual(lines.filter((line) => line.includes("checks started")), [`upload service: checks started for ${id}, run ${way}`]);
  }
});

test("a dispatch refused twice is a failure, tried no third time", async () => {
  const world = setup();
  const dispatch = `https://api.github.com/repos/${REPO}/actions/workflows/upload.yml/dispatches`;
  world.web.on("POST", dispatch, () => jsonResponse(422, { message: "Workflow does not have 'workflow_dispatch' trigger" }));
  const session = await world.session();
  const id = await createDraft(world, session);
  await uploadAll(world, session, id);
  const response = await world.request("POST", `/submissions/${id}/send`, { session });
  assert.equal(response.status, 502);
  assert.equal(world.web.to("POST", dispatch).length, 2);
  assert.equal(world.db.record(id).state, "draft");
  assert.equal(world.db.count("sent:all"), 0);
});

test("a run link for another repository isn't kept", async () => {
  const world = setup();
  world.web.on("POST", `https://api.github.com/repos/${REPO}/actions/workflows/upload.yml/dispatches`,
    () => jsonResponse(200, { html_url: "https://evil.example/actions/runs/1" }));
  const { session, id } = await sentSubmission(world);
  assert.equal((await (await world.request("GET", `/submissions/${id}`, { session })).json()).run, null);
});

test("a GitHub error answers 502 and the submission can be sent again", async () => {
  const world = setup();
  let fail = true;
  world.web.on("POST", `https://api.github.com/repos/${REPO}/actions/workflows/upload.yml/dispatches`,
    () => (fail ? jsonResponse(422, { message: "nope" }) : new Response(null, { status: 204 })));
  const session = await world.session();
  const id = await createDraft(world, session);
  await uploadAll(world, session, id);
  const failed = await world.request("POST", `/submissions/${id}/send`, { session });
  assert.equal(failed.status, 502);
  assert.equal(await errorOf(failed), "unavailable");
  assert.equal(world.db.record(id).state, "draft");
  fail = false;
  const retried = await world.request("POST", `/submissions/${id}/send`, { session });
  assert.equal(retried.status, 202);
  assert.deepEqual(await retried.json(), { id, state: "checking" });
});

test("an installation lookup error answers 502 too", async () => {
  const world = setup();
  world.web.on("GET", `https://api.github.com/repos/${REPO}/installation`, () => jsonResponse(404, {}));
  const session = await world.session();
  const id = await createDraft(world, session);
  await uploadAll(world, session, id);
  assert.equal((await world.request("POST", `/submissions/${id}/send`, { session })).status, 502);
  assert.equal(world.db.record(id).state, "draft");
});

test("sending with a piece missing, or twice", async () => {
  const world = setup();
  const session = await world.session();
  const id = await createDraft(world, session);
  await uploadAll(world, session, id, { shots: [SHOT_BYTES[0]] });
  const missing = await world.request("POST", `/submissions/${id}/send`, { session });
  assert.equal(missing.status, 409);
  assert.equal(await errorOf(missing), "missing");
  assert.equal(world.web.calls.length, 0);
  await world.request("PUT", `/submissions/${id}/shots/2`, {
    session, body: SHOT_BYTES[1], headers: { "Content-Length": "3", "Content-Type": "image/jpeg" },
  });
  assert.equal((await world.request("POST", `/submissions/${id}/send`, { session })).status, 202);
  const twice = await world.request("POST", `/submissions/${id}/send`, { session });
  assert.equal(twice.status, 409);
  assert.equal(await errorOf(twice), "already-sent");
  const late = await world.request("PUT", `/submissions/${id}/theme`, { session, body: THEME_BYTES, headers: { "Content-Length": "10" } });
  assert.equal(late.status, 409);
});

test("a submission still checking after 30 minutes reads as failed", async () => {
  const world = setup();
  const { session, id } = await sentSubmission(world);
  world.clock.now = START + 30 * 60 * 1000;
  assert.equal((await (await world.request("GET", `/submissions/${id}`, { session })).json()).state, "checking");
  world.clock.now = START + 30 * 60 * 1000 + 1000;
  assert.equal((await (await world.request("GET", `/submissions/${id}`, { session })).json()).state, "failed");
  const list = await (await world.request("GET", "/submissions", { session })).json();
  assert.equal(list.submissions[0].state, "failed");
});

test("GET /submissions lists the account's own, newest first, at most 10", async () => {
  const world = setup({ env: { DAILY_PER_ACCOUNT: "20" } });
  const session = await world.session();
  const ids = [];
  for (let i = 0; i < 12; i++) {
    world.clock.now = START + i * 1000;
    ids.push(await createDraft(world, session));
  }
  await createDraft(world, await world.session(OTHER_USER));
  const { submissions } = await (await world.request("GET", "/submissions", { session })).json();
  assert.equal(submissions.length, 10);
  assert.deepEqual(submissions.map((s) => s.id), ids.slice(2).reverse());
  assert.deepEqual(Object.keys(submissions[0]).sort(), ["check_only", "entry", "id", "pull", "report", "run", "state", "updated", "version"]);
});

test("unknown paths and methods", async () => {
  const world = setup();
  const session = await world.session();
  assert.equal((await world.request("GET", "/nothing", { session })).status, 404);
  assert.equal((await world.request("DELETE", "/submissions", { session })).status, 405);
  assert.equal((await world.request("GET", "/submissions/NOT-AN-ID", { session })).status, 404);
  assert.equal((await world.request("POST", "/config")).status, 405);
});

test("a check needs no screenshots, a submission needs at least one", async () => {
  const world = setup();
  const session = await world.session();
  const checked = await world.request("POST", "/submissions", { session, body: submissionBody({ shots: [], check_only: true }) });
  assert.equal(checked.status, 201);
  const refused = await world.request("POST", "/submissions", { session, body: submissionBody({ shots: [] }) });
  assert.equal(refused.status, 400);
  assert.equal(await errorOf(refused), "invalid");
});
