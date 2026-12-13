# Upload service

A Cloudflare Worker that lets a maker send a theme to the catalogue from Scarlett's website. The maker signs in with Discord, sends the theme file and its screenshots, and follows the checks on the same page.

The Worker holds the files for at most a day. It starts the catalogue's `upload.yml` workflow as a GitHub App, hands the files to that workflow only, and keeps what the workflow found. It never opens, unpacks or parses a file: files go from the request straight into KV and straight back out.

The whole service is one file, `worker.js`, with no dependencies and no build step.

## Endpoints

For the page (JSON, CORS for `SITE_ORIGIN` only, `Authorization: Bearer <session>` on all but the first three):

| Call | What |
| --- | --- |
| `GET /config` | Whether uploads are open, the limits and size caps. |
| `GET /login` | Sends the browser to Discord's sign-in. |
| `GET /callback` | Discord sends the browser back here; it goes on to the upload page with `#session=…` or `#error=…`. |
| `GET /me` | The signed-in name, uploads left today, and whether this account may upload. |
| `POST /submissions` | Starts a submission from its description; answers its ID. Counts against the daily limits. |
| `PUT /submissions/<id>/theme` | The theme file's bytes. |
| `PUT /submissions/<id>/shots/<n>` | Screenshot `n` (1 to 5). |
| `POST /submissions/<id>/send` | Starts the checks. |
| `GET /submissions/<id>` | Where the submission stands. |
| `GET /submissions` | The account's last ten submissions. |

For the catalogue's workflows (a GitHub Actions OIDC token as proof):

| Call | What |
| --- | --- |
| `GET /intake/<id>` | The submission's description, while it is being checked. |
| `GET /intake/<id>/theme`, `GET /intake/<id>/shots/<n>` | Its files. |
| `POST /intake/<id>/result` | What the checks found. The files are deleted. |
| `POST /published` | After a publish: marks what the published index now lists. |

The full shapes are in the contract the page, the Worker and the workflow share.

## What it stores

Submissions and their files are in one KV namespace, bound as `STORE`. The daily counts are in a D1 database, bound as `DB`, because a limit needs a count that two requests at the same moment can't both read as the same number; KV can't give that. The Worker makes its one table (`counters`) itself and clears days older than yesterday.

| Key | What | Kept for |
| --- | --- | --- |
| `sub/<id>` | The submission: an owner hash, the Discord ID (for the mention), the name, what was sent, the state and the result. | 30 days |
| `sub/<id>/theme`, `sub/<id>/shot/<n>` | The files. | 1 day, or until the result arrives |
| `own/<owner hash>/<time>-<id>` | The account's list of submissions. | 30 days |
| D1 `counters`: `new:…`, `sent:…`, `check:…`, `once:<id>` | Today's counts: uploads started, themes sent for review, full checks, and that a submission is sent once. By owner hash and for everyone. | 2 days |
| `wait/<entry>/<version>` | A submission waiting for its pull request to be merged. | 30 days |

The owner hash is an HMAC of the Discord ID. The raw Discord ID is kept only in the submission's own record. The Discord access token is revoked as soon as the account is known and is never stored. Nothing is logged but the kind of an unexpected error.

## Settings

Text variables:

- `DISCORD_CLIENT_ID`: the Discord application's ID.
- `GITHUB_APP_CLIENT_ID`: the GitHub App's client ID.
- `OPEN`: `"true"` lets everyone upload. Anything else lets only `TESTERS` upload.
- `TESTERS`: optional. Discord IDs, separated by commas, who may upload while it isn't open.
- Optional, with defaults in the code: `REPOSITORY`, `REPOSITORY_ID`, `WORKFLOW`, `PUBLISH_WORKFLOW`, `SITE_ORIGIN`, `UPLOAD_PAGE`, `INDEX_URL`, `DAILY_PER_ACCOUNT` (3 themes sent for review a day by one account), `DAILY_TOTAL` (50 by everyone), `DAILY_DRAFTS` (80 uploads started a day by everyone; see below).

The limits are counted when a theme is sent, not when an upload is started. A full check that submits nothing doesn't count against them: an account may have twice `DAILY_PER_ACCOUNT` of those a day, everyone together twice `DAILY_TOTAL`. An account may start three times `DAILY_PER_ACCOUNT` uploads a day. `DAILY_DRAFTS` is what keeps the service inside the free plan's 1,000 KV writes a day: an upload costs at most 8 writes before it is sent, 2 when it is sent and answered, 2 when it is listed, so 80 started and 50 listed is 80 × 8 + 80 × 2 + 50 × 2 = 900.

Secrets (set as encrypted variables, never in `wrangler.toml`):

- `DISCORD_CLIENT_SECRET`
- `GITHUB_APP_PRIVATE_KEY`: the PEM file as GitHub downloads it. PKCS#8 works too.
- `SESSION_KEY`: a long random string. Signs the sign-in sessions.
- `OWNER_KEY`: a long random string. Makes the owner hashes. Changing it orphans every existing submission and theme ownership, so set it once.
- `DISCORD_WEBHOOK_URL`: optional. Without it, nothing is posted to Discord.

`SESSION_KEY` and `OWNER_KEY` must be at least 16 characters; the service refuses to work otherwise.

The GitHub App needs the Actions: write permission on the catalogue repository, and nothing else. In the Discord application, add `<worker origin>/callback` as a redirect. Sign-in asks Discord for `identify` only; any Discord account may sign in.

## Tests

```
node --test upload/test/
```

Node 26 or later. No packages to install. The tests play Discord, GitHub and the catalogue's index with a fake `fetch`, KV with an in-memory copy, and D1 with Node's own SQLite.

## Deploying

Either paste `worker.js` as it is into the Worker's editor in Cloudflare's dashboard and set the bindings, variables and secrets there, or run `wrangler deploy` in this folder after putting the KV namespace's ID in `wrangler.toml` and setting the secrets with `wrangler secret put <NAME>`.

Then set the catalogue repository's variable `UPLOAD_SERVICE` to the Worker's origin (`https://…`, no trailing slash).
