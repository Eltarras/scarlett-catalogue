import { test } from "node:test";
import assert from "node:assert/strict";
import { setup, indexWith, REPO, PULL_URL, WEBHOOK, START } from "./helpers.mjs";

const PULL_8 = `https://github.com/${REPO}/pull/8`;

function review(entry, version, pull = PULL_URL) {
  return { ok: true, check_only: false, entry, version, report: "All checks passed.", pull, failed: false };
}

async function decline(world, body, token = world.declinedOidc()) {
  return world.request("POST", "/declined", { token, body });
}

async function stateOf(world, sent) {
  return (await (await world.request("GET", `/submissions/${sent.id}`, { session: sent.session })).json()).state;
}

test("/declined moves the upload waiting on that pull request to declined", async () => {
  const world = setup();
  const sent = await world.answered(review("maker.neon", "1.0.0"));
  const posts = world.web.to("POST", WEBHOOK).length;
  world.clock.now = START + 60_000;
  assert.equal((await decline(world, { entry: "maker.neon", version: "1.0.0", pull: 7 })).status, 204);

  const record = world.db.record(sent.id);
  assert.equal(record.state, "declined");
  assert.equal(record.updated, START / 1000 + 60);
  assert.equal(world.db.column(sent.id, "wait"), null);
  // The maker's list shows it, with the entry, the version, the report and the pull request kept.
  const { submissions } = await (await world.request("GET", "/submissions", { session: sent.session })).json();
  assert.equal(submissions[0].state, "declined");
  assert.equal(submissions[0].entry, "maker.neon");
  assert.equal(submissions[0].version, "1.0.0");
  assert.equal(submissions[0].report, "All checks passed.");
  assert.equal(submissions[0].pull, PULL_URL);
  // Nothing is posted.
  assert.equal(world.web.to("POST", WEBHOOK).length, posts);
});

test("/declined needs the declined workflow's token and POST", async () => {
  const world = setup();
  const sent = await world.answered(review("maker.neon", "1.0.0"));
  const body = { entry: "maker.neon", version: "1.0.0", pull: 7 };
  for (const token of [world.oidc(), world.publishOidc(), world.declinedOidc({ ref: "refs/heads/feature" })]) {
    const response = await decline(world, body, token);
    assert.equal(response.status, 401);
    assert.equal((await response.json()).error, "unauthorized");
  }
  assert.equal((await world.request("POST", "/declined", { body })).status, 401);
  assert.equal((await world.request("GET", "/declined", { token: world.declinedOidc() })).status, 405);
  assert.equal(world.db.record(sent.id).state, "review");
});

test("/declined changes nothing for another pull request, version or state, and still answers 204", async () => {
  const world = setup();
  const sent = await world.answered(review("maker.neon", "1.0.0"));
  const passed = await world.answered(
    { ok: true, check_only: true, entry: "maker.check", version: "1.0.0", report: "", pull: null, failed: false },
    { check_only: true });
  const problems = await world.answered(
    { ok: false, check_only: false, entry: "maker.bad", version: "1.0.0", report: "x", pull: null, failed: false });
  for (const body of [
    { entry: "maker.neon", version: "1.0.0", pull: 8 },
    { entry: "maker.neon", version: "1.0.1", pull: 7 },
    { entry: "maker.other", version: "1.0.0", pull: 7 },
    { entry: "maker.check", version: "1.0.0", pull: 7 },
    { entry: "maker.bad", version: "1.0.0", pull: 7 },
  ]) {
    assert.equal((await decline(world, body)).status, 204, JSON.stringify(body));
  }
  assert.equal(world.db.record(sent.id).state, "review");
  assert.equal(world.db.record(passed.id).state, "passed");
  assert.equal(world.db.record(problems.id).state, "problems");
});

test("closing an older pull request for the same entry and version leaves the newer upload waiting", async () => {
  const world = setup();
  const older = await world.answered(review("maker.neon", "1.0.0", PULL_URL));
  const newer = await world.answered(review("maker.neon", "1.0.0", PULL_8));
  assert.equal((await decline(world, { entry: "maker.neon", version: "1.0.0", pull: 7 })).status, 204);
  assert.equal(world.db.record(older.id).state, "declined");
  assert.equal(world.db.record(newer.id).state, "review");
});

test("/declined refuses bad bodies with 400", async () => {
  const world = setup();
  const sent = await world.answered(review("maker.neon", "1.0.0"));
  for (const body of [
    {},
    { entry: "maker.neon", version: "1.0.0" },
    { entry: "Maker.Neon", version: "1.0.0", pull: 7 },
    { entry: "neon", version: "1.0.0", pull: 7 },
    { entry: "a." + "b".repeat(63), version: "1.0.0", pull: 7 },
    { entry: "maker.neon", version: "v1", pull: 7 },
    { entry: "maker.neon", version: "1." + "0".repeat(39), pull: 7 },
    { entry: "maker.neon", version: "1.0.0", pull: "7" },
    { entry: "maker.neon", version: "1.0.0", pull: 0 },
    { entry: "maker.neon", version: "1.0.0", pull: -7 },
    { entry: "maker.neon", version: "1.0.0", pull: 7.5 },
    { entry: "maker.neon", version: "1.0.0", pull: 2 ** 60 },
    { entry: ["maker.neon"], version: "1.0.0", pull: 7 },
  ]) {
    const response = await decline(world, body);
    assert.equal(response.status, 400, JSON.stringify(body));
    assert.equal((await response.json()).error, "invalid");
  }
  for (const text of ["not json", "[1, 2]", ""]) {
    const response = await world.request("POST", "/declined", {
      token: world.declinedOidc(), body: text, headers: { "Content-Type": "application/json" },
    });
    assert.equal(response.status, 400, text);
  }
  assert.equal(world.db.record(sent.id).state, "review");
});

test("/published afterwards doesn't list a declined upload", async () => {
  const world = setup();
  const sent = await world.answered(review("maker.neon", "1.0.0"));
  await decline(world, { entry: "maker.neon", version: "1.0.0", pull: 7 });
  world.index = indexWith([{ kind: "theme", id: "maker.neon", name: "Neon", author: "A", version: "1.0.0", earlier: [] }]);
  const posts = world.web.to("POST", WEBHOOK).length;
  assert.equal((await world.request("POST", "/published", { token: world.publishOidc() })).status, 204);
  assert.equal(await stateOf(world, sent), "declined");
  assert.equal(world.web.to("POST", WEBHOOK).length, posts);
});
