# Scarlett catalogue

The themes and plugins listed for [Scarlett](https://github.com/Eltarras/scarlett), a controller-first game launcher for Windows. Every file here was checked by Scarlett's own checker and looked at by a person before it was listed.

Browse it at <https://eltarras.github.io/scarlett/themes/>. Entries marked as samples come from Scarlett's theme guide.

## What is here

| Path | What |
| --- | --- |
| `themes/<id>/entry.json` | Who owns the entry, its tags and its listed versions. |
| `themes/<id>/<version>/<id>-<version>.scarlett-theme` | The file as it was checked. It never changes once listed. |
| `themes/<id>/src/` | The newest version unpacked, so a change between versions can be read. |
| `themes/<id>/shots/` | Its screenshots. |
| `catalogue.json` | Featured entries, and the list of entries Scarlett is told to refuse. |
| `tools/` | The checks, and the program that builds the published index. |

Nothing is published from here by hand. When a pull request is merged, a workflow builds one index of everything listed and publishes it with the files:

`https://eltarras.github.io/scarlett-catalogue/v1/index.json`

Scarlett's website draws its gallery from that file.

## Times to beat (not switched on)

`times.yml` can make one more file, `/v1/time-to-beat.json`: how long games take, from [IGDB](https://www.igdb.com), for Scarlett's game pages. Every Scarlett downloads the same file and looks games up on the device. It waits for IGDB's written permission, and does nothing until all of this is there:

1. IGDB's yes, in writing.
2. A Twitch account with two-factor sign-in, and a confidential application of it at dev.twitch.tv.
3. Its client ID and secret as the secrets `IGDB_CLIENT_ID` and `IGDB_CLIENT_SECRET` of this repository's Actions.
4. The repository variable `TIMES_TO_BEAT` set to `trial`. Run **Times to beat** by hand, read its log (it names the systems IGDB calls by another name than `tools/cat/times.py` expects) and look at the file kept with the run. Nothing is published yet. If GitHub has switched the schedule off, as it does after 60 days without activity here, the Actions tab offers to switch it on again.
5. The variable set to `true`. From then on it runs and publishes once a day, about 70 to 120 requests, and commits when anything in the file changed, which will be most days.

To take the times away again: set the variable to anything else and replace the file on `gh-pages` with `{"format":1,"games":[]}`.

## Sending a theme

Themes are sent on Scarlett's website: <https://eltarras.github.io/scarlett/themes/upload.html>. Uploading there opens soon. Every theme is checked here with the same code Scarlett's import uses, and a person looks at it before it is listed.

The **Test a submission** form under Issues is the catalogue's own test road. Only the owner's issues are checked.

A theme's `id` belongs to the account that first sent it; only that account can send a new version.

## Licences

Each theme belongs to its maker and is shared under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The catalogue's own tools and workflows are under the MIT licence ([LICENSE](LICENSE)); that file doesn't cover the themes. What a maker agrees to is in [RULES.md](RULES.md).

## Uploads from the website

Makers send themes on Scarlett's website after signing in with a Discord account. The website's upload service holds the files and starts the **Upload** workflow here, which runs the same checks and opens the same kind of pull request as the catalogue's own test form. That road runs while the repository variable `UPLOAD_SERVICE` holds the upload service's address; the service's code is in `upload/`.

The catalogue never stores a Discord account. In its place `entry.json` holds a keyed hash (`{"discord": "<64 hex digits>"}`) that only the upload service can make, and a new version must come from the same Discord account.

A pull request opened by a workflow shows **Catalogue checks** as passed: that is the intake's own check, linked from it. The **Check** workflow waits for approval on such pull requests; approving it runs a second check and isn't needed.

Scarlett is an independent project. Not affiliated with Microsoft, ASUS or Lenovo.
