# Upload service

A Cloudflare Worker that lets a maker send a theme to the catalogue from Scarlett's website. The maker signs in with Discord, sends the theme file and its screenshots, and follows the checks on the same page.

The Worker holds the files for at most a day. It starts the catalogue's `upload.yml` workflow as a GitHub App, hands the files to that workflow only, and keeps what the workflow found. It never opens, unpacks or parses a file: files go from the request straight into KV and straight back out.

It also takes problem reports from the Scarlett app (see [Problem reports](#problem-reports)) and posts each to a private Discord channel. A report is never stored.

The whole service is one file, `worker.js`, with no dependencies and no build step.

## Endpoints

For the page (JSON, CORS for `SITE_ORIGIN` only, `Authorization: Bearer <session>` on all but the first three):

| Call | What |
| --- | --- |
| `GET /config` | Whether uploads are open, the limits and size caps, and whether the Creator role is on. |
| `GET /login` | Sends the browser to Discord's sign-in. |
| `GET /callback` | Discord sends the browser back here; it goes on to the upload page with `#session=…` or `#error=…`. |
| `GET /me` | The signed-in name, themes left to send today, and whether this account may upload (if not, why). |
| `POST /submissions` | Starts a submission from its description; answers its ID. Counts as an upload started. |
| `PUT /submissions/<id>/theme` | The theme file's bytes. |
| `PUT /submissions/<id>/shots/<n>` | Screenshot `n` (1 to 5). |
| `POST /submissions/<id>/send` | Starts the checks. Counts against the daily limits. |
| `GET /submissions/<id>` | Where the submission stands. |
| `GET /submissions` | The account's last ten submissions, and where it stands with the Creator role (see below). |

For the catalogue's workflows (a GitHub Actions OIDC token as proof):

| Call | What |
| --- | --- |
| `GET /intake/<id>` | The submission's description, while it is being checked. |
| `GET /intake/<id>/theme`, `GET /intake/<id>/shots/<n>` | Its files. |
| `POST /intake/<id>/result` | What the checks found. The files are deleted. |
| `POST /published` | After a publish: marks what the published index now lists. |
| `POST /declined` | After a theme's pull request was closed without a merge (`declined.yml`): `{ "entry", "version", "pull" }`. The uploads waiting on exactly that pull request read as `declined`. Nothing is posted. |

For the Scarlett app (JSON, no session, no CORS):

| Call | What |
| --- | --- |
| `POST /report` | A problem report from Settings → Updates and about → Report a problem. Posted to the reports channel with the report attached; answers `{ "id": "SR-XXXXX" }`. See [Problem reports](#problem-reports). |

The full shapes are in the contract the page, the Worker and the workflow share.

## What it stores

The files wait in one KV namespace, bound as `STORE`. The submissions' records and the day's counts are in a D1 database, bound as `DB`: a limit needs a count that two requests at the same moment can't both read as the same number, and a submission's state must read the same for every request, and KV gives neither. The Worker makes its four tables itself and clears what is past its time on the first request of each day.

| Where | What | Kept for |
| --- | --- | --- |
| KV `sub/<id>/theme`, `sub/<id>/shot/<n>` | The files. | 1 day, or until the result arrives |
| D1 `submissions` | One row a submission: an owner hash, what was sent (file name and sizes, tags, source link), the state and the result. | 30 days |
| D1 `pieces` | One row for each file of a submission that was taken in: the submission's ID and which file. Nothing about the maker. | 2 days |
| D1 `roles` | One row an owner hash that qualified for the Creator role: how the last try to give it ended (`given`, `absent`, `failed`, `misconfigured`) and when. | Always |
| D1 `counters`: `new:…`, `bytes:…`, `sent:…`, `check:…` | Today's counts: uploads started and their announced bytes, themes sent for review, full checks. By owner hash and for everyone. | 2 days |
| D1 `counters`: `rmin:…`, `rminnet:…`, `report:…`, `reportnet:…` | Problem reports this minute and today, by a keyed hash of the install's random key and of the network address, and for everyone. Nothing else of a report. | 2 days |

Three things happen once however many requests ask at the same moment, each because one guarded statement in D1 lets one of them through. A file is written once: its row in `pieces` is claimed before the bytes go to KV, and the bytes are held to the announced length on the way. A request that is cut off while it writes can't let its claim go, so a claim that has stood for five minutes with nothing in storage can be taken again; that is the only way a file is written a second time. A submission is sent once: its row goes from `draft` to `sending` before the workflow is started, and to `checking` after; if the service is cut off in between, the row stays `sending`, reads as failed after two minutes, and the theme is uploaded again. A result is taken once: the row leaves `checking` with it.

Who owns a theme ID is not decided here. The key of `submissions` is the random ID of one upload, not the theme's ID, and no table holds theme IDs: nothing in D1 stops two accounts from sending the same theme ID. The catalogue decides. A listed ID belongs to the owner hashes in its `entry.json` on `main`, and the checks refuse an upload of it from anyone else. An ID that isn't listed yet belongs to nobody until a pull request with it is merged. Until then the workflow only keeps one branch, `submit/theme/<id>/<version>`, from being handed to another owner while its pull request is open or while it was pushed in the last 15 minutes. Two accounts that send the same new ID under different versions end as two pull requests, for the catalogue's owner to choose between; after one is merged, the other would change the entry's owners, which the catalogue's checks refuse.

A run of the upload workflow can read and answer only the submission it was started for: GitHub names the run when the Worker starts it (`return_run_details`), and the run's token must carry that run's ID. The field is part of GitHub's REST API version 2022-11-28, the version the Worker sends (the 2026-03-10 version drops it and always names the run). Should GitHub refuse the request with 422, the Worker sends it once more without the field: the checks start all the same, no run number is stored and the run isn't held to its ID (see Known limits).

The owner hash is an HMAC of the Discord ID. The Discord ID and the Discord name are stored nowhere; they are in the signed session the browser holds for an hour. The Discord access token is revoked as soon as the account is known and is never stored. The Creator role doesn't change this: the Discord ID is used to give the role only inside the signed-in request that reads the account's list, and what is stored is whether the role was given, by owner hash. The log never holds an account: it gets the kind of an unexpected error, the ID of a submission whose checks started, and how a try to give the role ended.

The posts in the results channel never mention an account. When a theme is sent for review the post holds its ID, its version and the pull request's link, and nothing the maker wrote. When it is listed the post holds its name and its author's name as the catalogue lists them.

### Removing someone's data

A maker who asks to have their data removed gives a theme ID they sent, or signs in on the upload page and gives a submission's ID. In the dashboard, D1 → the database → Console:

```sql
SELECT DISTINCT owner FROM submissions WHERE body LIKE '%"entry":"maker.theme-id"%';
DELETE FROM submissions WHERE owner = 'the hash from the line above';
```

Their files are gone within a day by themselves. What stays is what is public by design: a listed theme in the catalogue, with the owner hash in its `entry.json`, until the entry itself is removed there.

### One origin for every page on the site

The browser's rule for who may call the service is the origin, `https://eltarras.github.io`, and the session is kept in `sessionStorage` for that origin. Every GitHub Pages site under that name shares it (the app's site and the catalogue's own pages do). A page with a script injection anywhere under that origin could use a signed-in maker's session for the hour it lasts. Nothing to build now; a domain of the site's own would narrow it.

## Settings

Text variables:

- `DISCORD_CLIENT_ID`: the Discord application's ID.
- `GITHUB_APP_CLIENT_ID`: the GitHub App's client ID.
- `OPEN`: `"true"` lets everyone upload. Anything else lets only `TESTERS` upload.
- `TESTERS`: optional. Discord IDs, separated by commas, who may upload while it isn't open.
- Optional, with defaults in the code: `REPOSITORY`, `REPOSITORY_ID`, `WORKFLOW`, `PUBLISH_WORKFLOW`, `DECLINED_WORKFLOW` (`declined.yml`), `SITE_ORIGIN`, `UPLOAD_PAGE`, `INDEX_URL`, `DAILY_PER_ACCOUNT` (3 themes sent for review a day by one account), `DAILY_TOTAL` (50 by everyone), `DAILY_DRAFTS` (150 uploads started a day by everyone), `MIN_ACCOUNT_AGE_DAYS` (0, which is off; with 7, a Discord account must be a week old to upload; testers are never held back).

The limits are counted when a theme is sent, not when an upload is started. A full check that submits nothing doesn't count against them: an account may have twice `DAILY_PER_ACCOUNT` of those a day, everyone together twice `DAILY_TOTAL`. An account may start three times `DAILY_PER_ACCOUNT` uploads a day.

What keeps the service inside Cloudflare's free plan:

- KV writes and deletes (1,000 a day each): an upload writes at most 6 keys, the theme and five screenshots, and they are deleted when its result arrives. `DAILY_DRAFTS` of 150 makes that at most 900 of each.
- KV storage (1 GB): a theme is at most 1 MiB and a screenshot 2 MiB, so one upload is at most 11 MiB. One account may announce 24 MiB a day and everyone together 440 MiB; files are kept a day at most, so KV never holds more than 880 MiB.
- D1 (100,000 rows written and 5 million read a day): an upload from start to listed writes about 25 rows, and reading a submission or the account's list reads at most ten.
- Reading isn't limited for a signed-in account, on purpose: Workers' own 100,000 requests a day is reached long before D1's reads are, and a count for every read would cost a D1 write each, which runs out sooner. An account that isn't allowed to upload costs no storage call at all.

What the free plan can't stop: anyone can use up the 100,000 requests a day with requests that need no sign-in, and enough accounts together (17 at the limits above) can use up a day's uploads started. `MIN_ACCOUNT_AGE_DAYS` makes the second one harder.

Secrets (set as encrypted variables, never in `wrangler.toml`):

- `DISCORD_CLIENT_SECRET`
- `GITHUB_APP_PRIVATE_KEY`: the PEM file as GitHub downloads it. PKCS#8 works too.
- `SESSION_KEY`: a long random string. Signs the sign-in sessions.
- `OWNER_KEY`: a long random string. Makes the owner hashes. Changing it orphans every existing submission and theme ownership, so set it once.
- `DISCORD_WEBHOOK_URL`: optional. Without it, nothing is posted to Discord.
- `DISCORD_BOT_TOKEN`: optional. The token of the Discord bot that gives the Creator role and posts problem reports (`wrangler secret put DISCORD_BOT_TOKEN`). Without it the role and reports are off.

`SESSION_KEY` and `OWNER_KEY` must be at least 16 characters; the service refuses to work otherwise.

The Creator role (optional):

- `DISCORD_GUILD_ID`: the Scarlett server's ID. With it and `DISCORD_BOT_TOKEN` the role is on; without either, the service behaves as if it didn't exist and `/config` says `creator_role: false`.
- `CREATOR_ROLE_ID`: the role's ID. Without it the role is found by its name, `CREATOR_ROLE_NAME` (`Creator`), looked up once an hour; no role or two roles with that name counts as set up wrong.
- `CREATOR_ROLE_AT`: `review` (the default: a theme sent for review earns the role) or `listed` (only a listed one). A check-only upload, one with problems or a declined one never does.

Problem reports (optional):

- `REPORT_WEBHOOK_URL` (secret): the private channel's webhook. When set, reports are posted through it, under the webhook's own name, and the bot isn't used for them.
- `REPORT_CHANNEL_ID`: without the webhook, the private channel the bot posts reports to. With it and `DISCORD_BOT_TOKEN`, reports are on.
- `REPORTS_PER_INSTALL` (10), `REPORTS_PER_NETWORK` (30), `REPORTS_TOTAL` (300): the daily limits (see [Problem reports](#problem-reports)).

The bot needs to be in the server with the Manage Roles permission, and its own role must be above Creator in the server's role list. The role is given when the maker's upload page reads their list (`GET /submissions`), the one request that has the signed-in Discord ID. The answer's `creator` is `"given"`, `"join"` (it is earned but the account isn't in the server yet) or `null`. Once given, Discord isn't asked again for that account; otherwise it is asked again after a minute for an account that isn't in the server, ten minutes when Discord was down and an hour when the bot or the role is set up wrong. Each try writes one line to the Worker's log with its outcome and Discord's status, nothing else. The role is never taken away.

The GitHub App needs the Actions: write permission on the catalogue repository, and nothing else. In the Discord application, add `<worker origin>/callback` as a redirect. Sign-in asks Discord for `identify` only; any Discord account may sign in.

## Problem reports

`POST /report` takes one report from the app: `{ "v": 1, "install", "category", "line", "version", "channel", "device", "windows", "report" }`. `install` is a random key the app made for itself (32 hex digits), used only for the limits. `category` is one of `crash`, `controls`, `power`, `library`, `display`, `other`; `line` is the player's own line (at most 200 characters, may be empty); `report` is the whole report as the player saw it before pressing Send, starting `Scarlett problem report`, at most 600 KiB. The app scrubs it before it is shown: profile paths and the Windows user name, email addresses, and anything that looks like a token or key are taken out on the device. The service doesn't read the report; it only checks its size and first line.

The report is posted at once, through `REPORT_WEBHOOK_URL` (or by the bot to `REPORT_CHANNEL_ID`): one message with the ID, the kind of problem, the player's line and the version, channel, device and Windows build, and the report attached as `SR-XXXXX.txt`. The player's text is escaped so Discord shows it as typed, mentions never ping, and links get no preview. The answer is `{ "id": "SR-XXXXX" }` (SR- and five of `23456789ABCDEFGHJKLMNPQRSTUVWXYZ`).

Nothing of a report is kept: not in KV, not in D1, not in the log. The log line is `upload service: report <id> <Discord's status>`. What is written is the counts below, named by an HMAC (with `OWNER_KEY`) of the install key and of `CF-Connecting-IP`, cleared with the other counts after two days.

Limits, counted before the post and given back when Discord doesn't take it (so a report that failed can be sent again at once):

- One a minute from an install, three a minute from a network: `429` `limit-minute`.
- `REPORTS_PER_INSTALL` (10) a UTC day from an install, `REPORTS_PER_NETWORK` (30) from a network: `429` `limit-day`.
- `REPORTS_TOTAL` (300) a day from everyone: `429` `limit-total`.

Each `429` carries `Retry-After`. Other answers: `400` `invalid` (not what the app sends), `413` `too-large`, `502` `unreachable` (Discord refused or didn't answer in eight seconds), `503` `not-configured` (no bot token or no channel).

Reports are on when `REPORT_WEBHOOK_URL` is a Discord webhook address, or else when `DISCORD_BOT_TOKEN` (the Creator role's bot) and `REPORT_CHANNEL_ID` are both set; a webhook address that isn't Discord's turns them off; `/config` says `reports: true`. The bot needs View Channel, Send Messages and Attach Files in that channel, and nothing more for this.

Anyone can call `POST /report`; the app has no secret to prove itself with. The limits are what hold it: at most `REPORTS_TOTAL` posts a day reach the channel, each a few hundred KiB, and a burst from one network is held to three a minute. D1 writes for a report are about ten rows, so 300 reports are 3,000 of the 100,000 a day.

## Known limits

Five small ones, accepted as they are. None lets a theme into the catalogue that the checks would refuse; they are written down so a trial knows what to watch.

- **A run that GitHub didn't name isn't held to its submission.** The per-run check needs the run's number, which GitHub gives only when it answers the start request with the run's details. When it starts the checks without them (it answers 204, or it refuses the request with 422 and takes the one sent again without `return_run_details`), no number is stored and the check is skipped: any run of the upload workflow on `main` that knows the submission's ID may then fetch and answer it. The run is not found another way. Each send writes one line to the Worker's log saying which way it went, with the submission's ID and nothing else: `upload service: checks started for <id>, run named`, `… run no-details` or `… run refused-details`. In Cloudflare: the Worker → Logs. The first real send shows which one GitHub takes; `named` is the one where the check is on.
- **A file still being written after five minutes could be written twice.** A claim on a file that has stood for five minutes with nothing stored can be taken again, so that a request that was cut off doesn't hold the file for good. A first request that is in fact still writing at that point (a very slow connection) and a second one would both write; they carry the same announced length, the last write is the one kept, and the checks run on whatever is there when the submission is sent.
- **A passing upload that is then refused as taken stays in its run's artifact until the run ends.** The check job hands the theme and its report to the next job as an artifact. When that job finds the branch is another owner's, it answers the upload and deletes the artifact as its last step; until then (seconds to a minute) the files can be downloaded by anyone signed in to GitHub, the repository being public. If the job dies before that step, the artifact goes after one day.
- **A closed pull request that is opened again still reads as not accepted.** Closing an upload's pull request tells the maker's page it wasn't accepted, and nothing tells it otherwise afterwards: if the pull request is reopened and merged, the theme is listed but that upload's card keeps saying "Not accepted" until its record goes after 30 days. Ask the maker to send the theme again instead of reopening.
- **The Creator role is given once.** After Discord said yes for an account it is never asked again, so a member who leaves the server and comes back, or whose role was taken away by hand, doesn't get it a second time from the service. An account whose qualifying upload is no longer among its last ten, and which wasn't in the server when it was first tried, isn't tried again until a newer upload qualifies.

## Tests

```
node --test upload/test/
```

Node 26 or later. No packages to install. The tests play Discord, GitHub and the catalogue's index with a fake `fetch`, KV with an in-memory copy, and D1 with Node's own SQLite.

## Deploying

Either paste `worker.js` as it is into the Worker's editor in Cloudflare's dashboard and set the bindings, variables and secrets there, or run `wrangler deploy` in this folder after putting the KV namespace's ID in `wrangler.toml` and setting the secrets with `wrangler secret put <NAME>`.

Then set the catalogue repository's variable `UPLOAD_SERVICE` to the Worker's origin (`https://…`, no trailing slash). The upload, publish and declined workflows all read it, and each proves itself to the service with its own OIDC token.
