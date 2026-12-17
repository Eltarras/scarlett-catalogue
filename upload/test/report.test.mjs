import { test } from "node:test";
import assert from "node:assert/strict";
import { setup, jsonResponse, BOT_TOKEN, START, __test } from "./helpers.mjs";

const CHANNEL = "555555555555555555";
const POST_URL = `https://discord.com/api/v10/channels/${CHANNEL}/messages`;
const REPORT_ENV = { DISCORD_BOT_TOKEN: BOT_TOKEN, REPORT_CHANNEL_ID: CHANNEL };
const INSTALL = "00112233445566778899aabbccddeeff";
const OTHER_INSTALL = "ffeeddccbbaa99887766554433221100";

const TEXT = "Scarlett problem report\nProblem: Controls\nIn the player's words: the stick drifts\n"
  + "Scarlett: 0.2.8.0 (Stable channel)\nDevice: ROG Xbox Ally X\n\nRecent log, the last 1 line, oldest first:\n[09:00:00.000] [Input] hello\n";

function reportBody(overrides = {}) {
  return {
    v: 1,
    install: INSTALL,
    category: "controls",
    line: "the stick drifts",
    version: "0.2.8.0",
    channel: "stable",
    device: "ROG Xbox Ally X (ASUSTeK COMPUTER INC. RC73XA_RC73XA)",
    windows: "10.0.26100.4652 (24H2)",
    report: TEXT,
    ...overrides,
  };
}

function world(env = {}) {
  const w = setup({ env: { ...REPORT_ENV, ...env } });
  w.discord = () => jsonResponse(200, { id: "1" });
  w.web.on("POST", POST_URL, (call) => w.discord(call));
  w.report = (overrides = {}, { ip = "203.0.113.7", headers = {} } = {}) =>
    w.request("POST", "/report", { body: reportBody(overrides), headers: { "CF-Connecting-IP": ip, ...headers } });
  w.posts = () => w.web.to("POST", POST_URL);
  return w;
}

async function logged(fn) {
  const lines = [];
  const log = console.log;
  console.log = (...words) => lines.push(words.map(String).join(" "));
  try {
    return { value: await fn(), lines };
  } finally {
    console.log = log;
  }
}

async function payloadOf(call) {
  assert.ok(call.raw instanceof FormData);
  const payload = JSON.parse(call.raw.get("payload_json"));
  const file = call.raw.get("files[0]");
  return { payload, file, text: await file.text() };
}

test("a report is posted to the private channel with its report attached, and answers its ID", async () => {
  const w = world();
  const { value: response, lines } = await logged(() => w.report());
  assert.equal(response.status, 200);
  const { id } = await response.json();
  assert.match(id, /^SR-[2-9A-HJ-NP-Z]{5}$/);

  const posts = w.posts();
  assert.equal(posts.length, 1);
  assert.equal(posts[0].headers.get("Authorization"), "Bot " + BOT_TOKEN);
  const { payload, file, text } = await payloadOf(posts[0]);
  assert.equal(payload.content, [
    `**${id}** · Controls`,
    "> the stick drifts",
    "Scarlett 0.2.8.0 · Stable · ROG Xbox Ally X \\(ASUSTeK COMPUTER INC. RC73XA\\_RC73XA\\) · Windows 10.0.26100.4652 \\(24H2\\)",
  ].join("\n"));
  assert.deepEqual(payload.allowed_mentions, { parse: [] });
  assert.equal(payload.flags, 4);
  assert.deepEqual(payload.attachments, [{ id: 0, filename: `${id}.txt` }]);
  assert.equal(file.name, `${id}.txt`);
  assert.equal(text, TEXT);
  // The log line is the ID and Discord's status, nothing of the report.
  assert.deepEqual(lines, [`upload service: report ${id} 200`]);
});

test("nothing of a report is stored: KV is untouched and the counts are named by hashes", async () => {
  const w = world();
  assert.equal((await w.report({ line: "mail me at someone@example.com" })).status, 200);
  assert.equal(w.kv.map.size, 0);
  assert.equal(w.kv.writes, 0);
  const rows = w.db.sql.prepare("SELECT day, name, n FROM counters ORDER BY name").all();
  assert.equal(rows.length, 5);
  for (const row of rows) {
    assert.ok(!row.name.includes(INSTALL), row.name);
    assert.ok(!row.name.includes("203.0.113.7"), row.name);
    assert.equal(row.n, 1);
  }
  const tables = w.db.sql.prepare("SELECT name FROM sqlite_master WHERE type = 'table'").all().map((t) => t.name);
  for (const table of tables) {
    if (table === "counters") continue;
    assert.equal(w.db.sql.prepare(`SELECT COUNT(*) AS n FROM ${table}`).get().n, 0, table);
  }
});

test("the player's words are shown as typed: no formatting, links or mentions", async () => {
  const w = world();
  const line = "@everyone **bold** [x](https://evil.example) `code` <@123> #rules";
  assert.equal((await w.report({ line })).status, 200);
  const { payload } = await payloadOf(w.posts()[0]);
  const said = payload.content.split("\n")[1];
  assert.equal(said, "> \\@everyone \\*\\*bold\\*\\* \\[x\\]\\(https\\://evil.example\\) \\`code\\` \\<\\@123\\> \\#rules");
  assert.deepEqual(payload.allowed_mentions, { parse: [] });
});

test("a report without a line says so, and an experimental one says so", async () => {
  const w = world();
  assert.equal((await w.report({ line: "", channel: "experimental", category: "power" })).status, 200);
  const { payload } = await payloadOf(w.posts()[0]);
  const [head, said, facts] = payload.content.split("\n");
  assert.match(head, / · Power and battery$/);
  assert.equal(said, "> *(no line added)*");
  assert.match(facts, /^Scarlett 0\.2\.8\.0 · Experimental · /);
});

test("reports are off without the bot token or the channel, and /config says which", async () => {
  for (const env of [{ REPORT_CHANNEL_ID: "" }, { DISCORD_BOT_TOKEN: "" }, { REPORT_CHANNEL_ID: "not-an-id" }]) {
    const w = world(env);
    const response = await w.report();
    assert.equal(response.status, 503);
    assert.equal((await response.json()).error, "not-configured");
    assert.equal(w.posts().length, 0);
    assert.equal((await (await w.request("GET", "/config")).json()).reports, false);
  }
  const on = world();
  assert.equal((await (await on.request("GET", "/config")).json()).reports, true);
});

test("only POST", async () => {
  const w = world();
  assert.equal((await w.request("GET", "/report")).status, 405);
  assert.equal((await w.request("PUT", "/report", { body: reportBody() })).status, 405);
});

test("a report that isn't what the app sends is refused before anything is counted", async () => {
  const bad = [
    { v: 2 },
    { install: "not-hex" },
    { install: INSTALL.toUpperCase() },
    { category: "sleep" },
    { category: "__proto__" },
    { line: "x".repeat(201) },
    { line: 5 },
    { version: "latest" },
    { channel: "beta" },
    { device: "" },
    { device: "d".repeat(101) },
    { windows: "   " },
    { report: "hello" },
    { report: undefined },
  ];
  for (const overrides of bad) {
    const w = world();
    const response = await w.report(overrides);
    assert.equal(response.status, 400, JSON.stringify(overrides));
    assert.equal((await response.json()).error, "invalid");
    assert.equal(w.posts().length, 0);
    assert.equal(w.db.sql.prepare("SELECT name FROM sqlite_master WHERE name = 'counters'").all().length, 0);
  }
  const w = world();
  const notJson = await w.request("POST", "/report", { body: "{not json", headers: { "Content-Type": "application/json" } });
  assert.equal(notJson.status, 400);
  assert.equal((await w.request("POST", "/report", { body: [1, 2] })).status, 400);
});

test("a line of 200 characters with emoji is taken", async () => {
  const w = world();
  assert.equal((await w.report({ line: "🎮".repeat(200) })).status, 200);
});

test("a report larger than the cap is refused as too large", async () => {
  const w = world();
  const big = await w.report({ report: TEXT + "x".repeat(600 * 1024) });
  assert.equal(big.status, 413);
  assert.equal((await big.json()).error, "too-large");
  const huge = await w.report({ report: TEXT + "x".repeat(700 * 1024) });
  assert.equal(huge.status, 413);
  assert.equal(w.posts().length, 0);
});

test("one a minute from an install, with Retry-After", async () => {
  const w = world();
  assert.equal((await w.report()).status, 200);
  w.clock.now = START + 20_000;
  const again = await w.report();
  assert.equal(again.status, 429);
  assert.equal((await again.json()).error, "limit-minute");
  assert.equal(again.headers.get("Retry-After"), "40");
  // Another install on the same network isn't held by it.
  assert.equal((await w.report({ install: OTHER_INSTALL })).status, 200);
  w.clock.now = START + 60_000;
  assert.equal((await w.report()).status, 200);
  assert.equal(w.posts().length, 3);
});

test("ten a day from an install, counted per UTC day", async () => {
  const w = world();
  for (let i = 0; i < 10; i++) {
    w.clock.now = START + i * 61_000;
    assert.equal((await w.report()).status, 200, `report ${i + 1}`);
  }
  w.clock.now = START + 11 * 61_000;
  const over = await w.report();
  assert.equal(over.status, 429);
  assert.equal((await over.json()).error, "limit-day");
  assert.equal(Number(over.headers.get("Retry-After")), 12 * 3600 - 11 * 61);
  // From another network the install is still at its limit.
  assert.equal((await w.report({}, { ip: "198.51.100.9" })).status, 429);
  w.clock.now = Date.UTC(2026, 11, 14, 0, 0, 30);
  assert.equal((await w.report()).status, 200);
});

test("a network has its own daily and per-minute limits", async () => {
  const w = world({ REPORTS_PER_NETWORK: "4" });
  const install = (i) => i.toString(16).padStart(32, "0");
  for (let i = 0; i < 3; i++) assert.equal((await w.report({ install: install(i) })).status, 200);
  const fourth = await w.report({ install: install(3) });
  assert.equal(fourth.status, 429);
  assert.equal((await fourth.json()).error, "limit-minute");
  w.clock.now = START + 60_000;
  assert.equal((await w.report({ install: install(3) })).status, 200);
  w.clock.now = START + 120_000;
  const fifth = await w.report({ install: install(4) });
  assert.equal(fifth.status, 429);
  assert.equal((await fifth.json()).error, "limit-day");
  // A request without an address counts as one network of its own.
  assert.equal((await w.request("POST", "/report", { body: reportBody({ install: install(5) }) })).status, 200);
});

test("the service's daily total for everyone", async () => {
  const w = world({ REPORTS_TOTAL: "2" });
  assert.equal((await w.report({ install: INSTALL }, { ip: "192.0.2.1" })).status, 200);
  assert.equal((await w.report({ install: OTHER_INSTALL }, { ip: "192.0.2.2" })).status, 200);
  const full = await w.report({ install: "1".repeat(32) }, { ip: "192.0.2.3" });
  assert.equal(full.status, 429);
  assert.equal((await full.json()).error, "limit-total");
});

test("when Discord refuses or can't be reached, the report isn't counted and can be sent again at once", async () => {
  for (const failure of [() => jsonResponse(500, {}), () => jsonResponse(403, { code: 50001 }), () => { throw new Error("down"); }]) {
    const w = world();
    w.discord = failure;
    const { value: response, lines } = await logged(() => w.report());
    assert.equal(response.status, 502);
    assert.equal((await response.json()).error, "unreachable");
    assert.match(lines[0], /^upload service: report SR-[2-9A-HJ-NP-Z]{5} (500|403|0)$/);
    w.discord = () => jsonResponse(200, { id: "1" });
    assert.equal((await w.report()).status, 200);
    const counts = w.db.sql.prepare("SELECT n FROM counters").all().map((row) => row.n);
    assert.ok(counts.every((n) => n === 1), JSON.stringify(counts));
  }
});

test("report IDs use 32 characters that read back the same", () => {
  const seen = new Set();
  for (let i = 0; i < 2000; i++) {
    const id = __test.reportId();
    assert.match(id, /^SR-[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{5}$/);
    for (const ch of id.slice(3)) seen.add(ch);
  }
  assert.equal(seen.size, 32);
});

test("the report route needs no session and sends no CORS headers", async () => {
  const w = world();
  const response = await w.report({}, { headers: { Origin: "https://evil.example" } });
  assert.equal(response.status, 200);
  assert.equal(response.headers.get("Access-Control-Allow-Origin"), null);
});

const HOOK_ID = "1582990000000000000";
const HOOK_TOKEN = "reportHookToken_abcdefghijklmnopqrstuvwxyz-0123456789";
const HOOK_URL = `https://discord.com/api/v10/webhooks/${HOOK_ID}/${HOOK_TOKEN}?wait=true`;

test("with REPORT_WEBHOOK_URL a report goes through the webhook, without the bot's token", async () => {
  const w = world({ REPORT_WEBHOOK_URL: `https://discord.com/api/webhooks/${HOOK_ID}/${HOOK_TOKEN}` });
  w.web.on("POST", HOOK_URL, () => jsonResponse(200, { id: "2" }));
  const { value: response, lines } = await logged(() => w.report());
  assert.equal(response.status, 200);
  const { id } = await response.json();
  assert.equal(w.posts().length, 0);
  const hooked = w.web.to("POST", HOOK_URL);
  assert.equal(hooked.length, 1);
  assert.equal(hooked[0].url, HOOK_URL);
  assert.equal(hooked[0].headers.get("Authorization"), null);
  const { payload, text } = await payloadOf(hooked[0]);
  assert.match(payload.content, new RegExp(`^\\*\\*${id}\\*\\* · Controls`));
  assert.deepEqual(payload.allowed_mentions, { parse: [] });
  assert.equal(text, TEXT);
  assert.ok(!lines.join("\n").includes(HOOK_TOKEN));
  assert.equal((await (await w.request("GET", "/config")).json()).reports, true);
});

test("a webhook address that isn't Discord's turns reports off instead of falling back", async () => {
  for (const hook of ["https://example.com/api/webhooks/1582990000000000000/abcdefghijklmnopqrstuvwxyz",
    `https://discord.com/api/webhooks/${HOOK_ID}/${HOOK_TOKEN}?x=1`, "not a url"]) {
    const w = world({ REPORT_WEBHOOK_URL: hook });
    const response = await w.report();
    assert.equal(response.status, 503);
    assert.equal(w.posts().length, 0);
    assert.equal((await (await w.request("GET", "/config")).json()).reports, false);
  }
});

test("a failed webhook post gives the count back and answers unreachable", async () => {
  const w = world({ REPORT_WEBHOOK_URL: `https://discordapp.com/api/webhooks/${HOOK_ID}/${HOOK_TOKEN}` });
  let status = 500;
  w.web.on("POST", HOOK_URL, () => jsonResponse(status, {}));
  assert.equal((await w.report()).status, 502);
  status = 200;
  assert.equal((await w.report()).status, 200);
});
