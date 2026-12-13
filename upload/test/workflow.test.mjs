import { test } from "node:test";
import assert from "node:assert/strict";
import {
  setup, sentSubmission, createDraft, uploadAll, oidcClaims, oidcToken, indexWith, jsonResponse, __test,
  STRANGER_KEY, OIDC_KID, USER, REPO, PULL_URL, WEBHOOK, START, THEME_BYTES, SHOT_BYTES,
  APP_PKCS1, APP_PKCS8, verifyAppJwt, createPrivateKey,
} from "./helpers.mjs";

// --- OIDC

test("a good OIDC token reads the submission", async () => {
  const world = setup();
  const { id } = await sentSubmission(world, { tags: ["tv"], source: "https://example.com/x" });
  const response = await world.request("GET", `/intake/${id}`, { token: world.oidc() });
  assert.equal(response.status, 200);
  const record = world.db.record(id);
  assert.deepEqual(await response.json(), {
    id, kind: "theme", owner: { discord: record.owner }, tags: ["tv"], source: "https://example.com/x", check_only: false,
    theme: { name: "my-theme.scarlett-theme", size: 10 }, shots: [{ type: "image/png", size: 4 }, { type: "image/jpeg", size: 3 }],
  });
  // No CORS on the workflow's calls.
  assert.equal(response.headers.get("Access-Control-Allow-Origin"), null);
});

test("OIDC tokens that are wrong in any way are refused", async () => {
  const world = setup();
  const { id } = await sentSubmission(world);
  const s = Math.floor(START / 1000);
  const bad = {
    "wrong audience": world.oidc({ aud: "https://elsewhere.example" }),
    "wrong issuer": world.oidc({ iss: "https://token.actions.example.com" }),
    "wrong repository_id": world.oidc({ repository_id: "1" }),
    "wrong ref": world.oidc({ ref: "refs/heads/feature" }),
    "wrong workflow": world.oidc({ workflow_ref: `${REPO}/.github/workflows/intake.yml@refs/heads/main` }),
    "workflow on a branch": world.oidc({ workflow_ref: `${REPO}/.github/workflows/upload.yml@refs/heads/feature` }),
    "workflow name with a suffix": world.oidc({ workflow_ref: `${REPO}/.github/workflows/upload.yml@refs/heads/main-x` }),
    "another repository's workflow": world.oidc({ workflow_ref: `someone/fork/.github/workflows/upload.yml@refs/heads/main` }),
    "publish workflow on intake": world.publishOidc(),
    "expired": world.oidc({ exp: s - 61 }),
    "not yet valid": world.oidc({ nbf: s + 120 }),
    "no exp": world.oidc({ exp: undefined }),
    "wrong key, same kid": oidcToken(oidcClaims({}, START), { key: STRANGER_KEY }),
    "unknown kid": oidcToken(oidcClaims({}, START), { kid: "other", key: STRANGER_KEY }),
    "alg none": oidcToken(oidcClaims({}, START), { alg: "none", signature: "" }),
    "alg none with signature": oidcToken(oidcClaims({}, START), { alg: "none" }),
    "alg HS256": oidcToken(oidcClaims({}, START), { alg: "HS256" }),
    "bad signature": world.oidc().slice(0, -4) + "AAAA",
    "not a JWT": "abc",
  };
  for (const [why, token] of Object.entries(bad)) {
    const response = await world.request("GET", `/intake/${id}`, { token });
    assert.equal(response.status, 401, why);
    assert.equal((await response.json()).error, "unauthorized", why);
  }
  assert.equal((await world.request("GET", `/intake/${id}`)).status, 401);
});

test("an audience list holding the origin is taken", async () => {
  const world = setup();
  const { id } = await sentSubmission(world);
  assert.equal((await world.request("GET", `/intake/${id}`, { token: world.oidc({ aud: ["x", "https://upload.example"] }) })).status, 200);
});

test("the JWKS is fetched once and kept; an unknown kid refetches at most once a minute", async () => {
  const world = setup();
  const { id } = await sentSubmission(world);
  const jwks = () => world.web.to("GET", "https://token.actions.githubusercontent.com/.well-known/jwks").length;
  await world.request("GET", `/intake/${id}`, { token: world.oidc() });
  await world.request("GET", `/intake/${id}`, { token: world.oidc() });
  assert.equal(jwks(), 1);
  await world.request("GET", `/intake/${id}`, { token: oidcToken(oidcClaims({}, START), { kid: "new", key: STRANGER_KEY }) });
  assert.equal(jwks(), 1);
  world.clock.now += 61_000;
  await world.request("GET", `/intake/${id}`, { token: oidcToken(oidcClaims({}, world.clock.now), { kid: "new", key: STRANGER_KEY }) });
  assert.equal(jwks(), 2);
});

test("GitHub's keys unreadable answers 502", async () => {
  const world = setup();
  const { id } = await sentSubmission(world);
  world.web.on("GET", "https://token.actions.githubusercontent.com/.well-known/jwks", () => new Response("", { status: 500 }));
  assert.equal((await world.request("GET", `/intake/${id}`, { token: world.oidc() })).status, 502);
});

// --- Intake

test("the files stream out with their length and type", async () => {
  const world = setup();
  const { id } = await sentSubmission(world);
  const theme = await world.request("GET", `/intake/${id}/theme`, { token: world.oidc() });
  assert.equal(theme.status, 200);
  assert.equal(theme.headers.get("Content-Length"), "10");
  assert.equal(theme.headers.get("Content-Type"), "application/octet-stream");
  assert.deepEqual(new Uint8Array(await theme.arrayBuffer()), THEME_BYTES);
  const shot = await world.request("GET", `/intake/${id}/shots/2`, { token: world.oidc() });
  assert.equal(shot.headers.get("Content-Type"), "image/jpeg");
  assert.equal(shot.headers.get("Content-Length"), "3");
  assert.deepEqual(new Uint8Array(await shot.arrayBuffer()), SHOT_BYTES[1]);
  assert.equal((await world.request("GET", `/intake/${id}/shots/3`, { token: world.oidc() })).status, 404);
});

test("intake answers only while checking", async () => {
  const world = setup();
  const session = await world.session();
  const draft = await createDraft(world, session);
  await uploadAll(world, session, draft);
  for (const path of [`/intake/${draft}`, `/intake/${draft}/theme`, `/intake/${draft}/shots/1`]) {
    assert.equal((await world.request("GET", path, { token: world.oidc() })).status, 404, path);
  }
  assert.equal((await world.request("POST", `/intake/${draft}/result`, { token: world.oidc(), body: { ok: false, report: "x" } })).status, 404);
  assert.equal((await world.request("GET", `/intake/${"f".repeat(32)}`, { token: world.oidc() })).status, 404);

  const { id } = await sentSubmission(world);
  await world.request("POST", `/intake/${id}/result`, { token: world.oidc(), body: { ok: false, check_only: false, report: "Bad.", failed: false } });
  for (const path of [`/intake/${id}`, `/intake/${id}/theme`]) {
    assert.equal((await world.request("GET", path, { token: world.oidc() })).status, 404, path);
  }
  assert.equal((await world.request("POST", `/intake/${id}/result`, { token: world.oidc(), body: { ok: true } })).status, 404);
});

test("a slow run past 30 minutes can still read and report", async () => {
  const world = setup();
  const { id, session } = await sentSubmission(world);
  world.clock.now = START + 40 * 60 * 1000;
  assert.equal((await world.request("GET", `/intake/${id}`, { token: world.oidc() })).status, 200);
  const result = await world.request("POST", `/intake/${id}/result`, {
    token: world.oidc(), body: { ok: true, check_only: false, entry: "maker.theme", version: "1.0.0", report: "ok", pull: PULL_URL, failed: false },
  });
  assert.equal(result.status, 204);
  assert.equal((await (await world.request("GET", `/submissions/${id}`, { session })).json()).state, "review");
});

// --- Results

function bytesGone(world, id) {
  return !world.kv.has(`sub/${id}/theme`) && !world.kv.has(`sub/${id}/shot/1`) && !world.kv.has(`sub/${id}/shot/2`);
}

async function postResult(world, id, body) {
  return world.request("POST", `/intake/${id}/result`, { token: world.oidc(), body });
}

test("result: review posts to Discord without a mention, marks the wait and deletes the bytes", async () => {
  const world = setup();
  const { id, session } = await sentSubmission(world);
  world.clock.now = START + 120_000;
  const response = await postResult(world, id, {
    ok: true, check_only: false, entry: "maker.neon-night", version: "1.2.0", report: "All checks passed.", pull: PULL_URL, failed: false,
  });
  assert.equal(response.status, 204);
  assert.ok(bytesGone(world, id));
  assert.equal(world.db.column(id, "wait"), "maker.neon-night@1.2.0");
  const status = await (await world.request("GET", `/submissions/${id}`, { session })).json();
  assert.deepEqual(status, {
    id, state: "review", check_only: false, entry: "maker.neon-night", version: "1.2.0", report: "All checks passed.",
    pull: PULL_URL, run: `https://github.com/${REPO}/actions/runs/42`, updated: START / 1000 + 120,
  });
  const posts = world.web.to("POST", WEBHOOK);
  assert.equal(posts.length, 1);
  assert.equal(posts[0].body, JSON.stringify({
    content: `\`maker.neon-night\` 1.2.0 was sent for review: ${PULL_URL}`,
    allowed_mentions: { parse: [] },
  }));
  assert.ok(!posts[0].body.includes(USER));
});

test("result: a second answer for the same submission is refused and posts nothing", async () => {
  const world = setup();
  const { id } = await sentSubmission(world);
  const body = { ok: true, check_only: false, entry: "maker.x", version: "1.0", report: "", pull: PULL_URL, failed: false };
  const answers = await Promise.all([postResult(world, id, body), postResult(world, id, body)]);
  assert.deepEqual(answers.map((r) => r.status).sort(), [204, 404]);
  assert.equal(world.web.to("POST", WEBHOOK).length, 1);
});

test("result: nothing the maker wrote is posted before the review", async () => {
  const world = setup();
  const { id } = await sentSubmission(world);
  await postResult(world, id, {
    ok: true, check_only: false, entry: "maker.x", version: "1.0", report: "@everyone look", pull: PULL_URL, failed: false,
    name: "@everyone [click](https://evil.example) `code` **bold**",
  });
  const { content, allowed_mentions } = JSON.parse(world.web.to("POST", WEBHOOK)[0].body);
  assert.equal(content, `\`maker.x\` 1.0 was sent for review: ${PULL_URL}`);
  assert.deepEqual(allowed_mentions, { parse: [] });
});

test("result: problems, no Discord post", async () => {
  const world = setup();
  const { id, session } = await sentSubmission(world);
  assert.equal((await postResult(world, id, {
    ok: false, check_only: false, entry: "maker.x", version: "1.0.0", report: "1 problem: theme.json is missing.", pull: null, failed: false,
  })).status, 204);
  const status = await (await world.request("GET", `/submissions/${id}`, { session })).json();
  assert.equal(status.state, "problems");
  assert.equal(status.report, "1 problem: theme.json is missing.");
  assert.equal(status.pull, null);
  assert.ok(bytesGone(world, id));
  assert.equal(world.web.to("POST", WEBHOOK).length, 0);
  assert.equal(world.db.column(id, "wait"), null);
});

test("result: a check-only run that passed, no Discord post", async () => {
  const world = setup();
  const { id, session } = await sentSubmission(world, { check_only: true });
  assert.equal((await postResult(world, id, {
    ok: true, check_only: true, entry: "maker.x", version: "1.0.0", report: "Passed.", pull: null, failed: false,
  })).status, 204);
  const status = await (await world.request("GET", `/submissions/${id}`, { session })).json();
  assert.equal(status.state, "passed");
  assert.equal(status.check_only, true);
  assert.ok(bytesGone(world, id));
  assert.equal(world.web.to("POST", WEBHOOK).length, 0);
});

test("result: failed, no Discord post", async () => {
  const world = setup();
  const { id, session } = await sentSubmission(world);
  assert.equal((await postResult(world, id, { ok: false, check_only: false, entry: null, version: null, report: null, pull: null, failed: true })).status, 204);
  assert.equal((await (await world.request("GET", `/submissions/${id}`, { session })).json()).state, "failed");
  assert.ok(bytesGone(world, id));
  assert.equal(world.web.to("POST", WEBHOOK).length, 0);
});

test("result: invalid bodies are refused and change nothing", async () => {
  const world = setup();
  const { id } = await sentSubmission(world);
  for (const body of [
    { ok: "yes" },
    { ok: true, entry: "Not An ID", version: "1.0", pull: PULL_URL },
    { ok: true, entry: "maker.x", version: "v1", pull: PULL_URL },
    { ok: true, entry: "maker.x", version: "1.0", pull: "https://github.com/someone/else/pull/1" },
    { ok: true, entry: "maker.x", version: "1.0", pull: `${PULL_URL}/files` },
    { ok: false, report: "x".repeat(20001) },
    { ok: true, entry: "maker.x", version: "1.0", pull: null },
  ]) {
    assert.equal((await postResult(world, id, body)).status, 400, JSON.stringify(body).slice(0, 80));
  }
  assert.equal(world.db.record(id).state, "checking");
  assert.ok(world.kv.has(`sub/${id}/theme`));
});

test("result: a report of exactly 20000 characters is kept", async () => {
  const world = setup();
  const { id } = await sentSubmission(world);
  assert.equal((await postResult(world, id, { ok: false, report: "x".repeat(20000) })).status, 204);
  assert.equal(world.db.record(id).report.length, 20000);
});

test("result: a failing Discord post doesn't fail the request", async () => {
  const world = setup();
  world.web.on("POST", WEBHOOK, () => { throw new Error("down"); });
  const { id } = await sentSubmission(world);
  assert.equal((await postResult(world, id, { ok: true, entry: "maker.x", version: "1.0", report: "", pull: PULL_URL })).status, 204);
});

test("result: no webhook set, no post", async () => {
  const world = setup({ env: { DISCORD_WEBHOOK_URL: undefined } });
  const { id } = await sentSubmission(world);
  assert.equal((await postResult(world, id, { ok: true, entry: "maker.x", version: "1.0", report: "", pull: PULL_URL })).status, 204);
  assert.equal(world.web.calls.filter((c) => c.url.includes("webhooks")).length, 0);
});

test("a run reads and answers only the submission it was started for", async () => {
  const world = setup();
  const { id } = await sentSubmission(world);
  const other = world.oidc({ run_id: "43" });
  for (const path of [`/intake/${id}`, `/intake/${id}/theme`, `/intake/${id}/shots/1`]) {
    assert.equal((await world.request("GET", path, { token: other })).status, 404, path);
  }
  const answer = { ok: false, check_only: false, entry: null, version: null, report: "x", pull: null, failed: false };
  assert.equal((await world.request("POST", `/intake/${id}/result`, { token: other, body: answer })).status, 404);
  assert.equal(world.db.record(id).state, "checking");
  // A later attempt of the same run has the same run ID.
  assert.equal((await world.request("GET", `/intake/${id}`, { token: world.oidc({ run_id: "42", run_attempt: "2" }) })).status, 200);
  assert.equal((await world.request("POST", `/intake/${id}/result`, { token: world.oidc(), body: answer })).status, 204);
});

test("when GitHub didn't say which run it started, the upload workflow's token is enough", async () => {
  const dispatch = `https://api.github.com/repos/${REPO}/actions/workflows/upload.yml/dispatches`;
  for (const answer of [() => new Response(null, { status: 204 }), () => jsonResponse(200, { workflow_run_id: "42; drop" })]) {
    const world = setup();
    world.web.on("POST", dispatch, answer);
    const { id } = await sentSubmission(world);
    assert.equal(world.db.record(id).run_id, null);
    assert.equal((await world.request("GET", `/intake/${id}`, { token: world.oidc({ run_id: "43" }) })).status, 200);
  }
});

test("result needs the upload workflow's token", async () => {
  const world = setup();
  const { id } = await sentSubmission(world);
  const response = await world.request("POST", `/intake/${id}/result`, { token: world.publishOidc(), body: { ok: false } });
  assert.equal(response.status, 401);
});

// --- Published

async function inReview(world, entry, version) {
  const result = await sentSubmission(world);
  await postResult(world, result.id, { ok: true, check_only: false, entry, version, report: "", pull: PULL_URL, failed: false });
  return result;
}

test("/published marks only what the index lists", async () => {
  const world = setup();
  const a = await inReview(world, "maker.alpha", "1.0.0");
  const b = await inReview(world, "maker.beta", "2.0");
  const c = await inReview(world, "maker.gamma", "1.1");
  world.index = indexWith([
    { kind: "theme", id: "maker.alpha", name: "Alpha @everyone", author: "A. Maker <@1234567>", version: "1.0.0", earlier: [] },
    { kind: "theme", id: "maker.beta", name: "Beta", author: "B", version: "1.0", earlier: [] },
    { kind: "theme", id: "maker.gamma", version: "1.2", earlier: [{ version: "1.1", sha256: "x" }] },
  ]);
  world.clock.now = START + 20 * 60_000;
  const before = world.web.to("POST", WEBHOOK).length;
  const response = await world.request("POST", "/published", { token: world.publishOidc() });
  assert.equal(response.status, 204);

  const state = async (r) => (await (await world.request("GET", `/submissions/${r.id}`, { session: r.session })).json()).state;
  assert.equal(await state(a), "listed");
  assert.equal(await state(b), "review");
  assert.equal(await state(c), "listed");
  assert.equal(world.db.column(a.id, "wait"), null);
  assert.equal(world.db.column(b.id, "wait"), "maker.beta@2.0");
  assert.equal(world.db.column(c.id, "wait"), null);

  const posts = world.web.to("POST", WEBHOOK).slice(before).map((p) => JSON.parse(p.body));
  assert.deepEqual(posts, [
    // The name and the author are the catalogue's own, made inert; no account is mentioned.
    { content: "**Alpha everyone** 1.0.0 by A. Maker 1234567 is now listed: https://eltarras.github.io/scarlett/themes/view.html?id=maker.alpha",
      allowed_mentions: { parse: [] } },
    { content: "**maker.gamma** 1.1 is now listed: https://eltarras.github.io/scarlett/themes/view.html?id=maker.gamma",
      allowed_mentions: { parse: [] } },
  ]);
  // Asked again, nothing is said twice.
  assert.equal((await world.request("POST", "/published", { token: world.publishOidc() })).status, 204);
  assert.equal(world.web.to("POST", WEBHOOK).length, before + 2);
  const [indexCall] = world.web.to("GET", "https://eltarras.github.io/scarlett-catalogue/v1/index.json");
  assert.match(indexCall.url, /\?fresh=\d+$/);

  // A second call changes nothing more.
  await world.request("POST", "/published", { token: world.publishOidc() });
  assert.equal(world.web.to("POST", WEBHOOK).length, before + 2);
});

test("/published needs the publish workflow's token and POST", async () => {
  const world = setup();
  assert.equal((await world.request("POST", "/published", { token: world.oidc() })).status, 401);
  assert.equal((await world.request("POST", "/published")).status, 401);
  assert.equal((await world.request("GET", "/published", { token: world.publishOidc() })).status, 405);
});

test("/published answers 502 when the index can't be read", async () => {
  const world = setup();
  world.web.on("GET", "https://eltarras.github.io/scarlett-catalogue/v1/index.json", () => new Response("<html>", { status: 200 }));
  assert.equal((await world.request("POST", "/published", { token: world.publishOidc() })).status, 502);
});

// --- The App's key

test("the App key works as PKCS#1 and as PKCS#8", async () => {
  for (const pem of [APP_PKCS1, APP_PKCS8, APP_PKCS1.replace(/\n/g, "\\n")]) {
    const world = setup({ env: { GITHUB_APP_PRIVATE_KEY: pem } });
    await sentSubmission(world);
    const [call] = world.web.to("GET", `https://api.github.com/repos/${REPO}/installation`);
    assert.equal(verifyAppJwt(call.headers.get("Authorization").slice(7)).ok, true);
  }
});

test("PKCS#1 wrapped into PKCS#8 matches node's own PKCS#8", async () => {
  const der1 = createPrivateKey(APP_PKCS1).export({ type: "pkcs1", format: "der" });
  const der8 = createPrivateKey(APP_PKCS1).export({ type: "pkcs8", format: "der" });
  assert.deepEqual(Buffer.from(__test.pkcs1ToPkcs8(new Uint8Array(der1))), der8);
});

test("a key that isn't a PEM private key gives 502 and leaves the submission a draft", async () => {
  const world = setup({ env: { GITHUB_APP_PRIVATE_KEY: "-----BEGIN PUBLIC KEY-----\nAAAA\n-----END PUBLIC KEY-----" } });
  const session = await world.session();
  const id = await createDraft(world, session);
  await uploadAll(world, session, id);
  const response = await world.request("POST", `/submissions/${id}/send`, { session });
  assert.equal(response.status, 502);
  assert.equal(world.db.record(id).state, "draft");
});

test("inert text keeps names readable", () => {
  assert.equal(__test.inert("Neon Night"), "Neon Night");
  assert.equal(__test.inert("a\nb"), "a b");
  assert.equal(__test.inert("x".repeat(150)).length, 100);
});
