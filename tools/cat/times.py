"""
times: IGDB's times to beat as the one file every Scarlett downloads, /v1/time-to-beat.json.

The file's shape and the rules are Scarlett's docs/time-to-beat.md. Written against IGDB's documentation
(https://api-docs.igdb.com, read 2026-12-22); no answer of the live service has been read yet. What the documentation
doesn't settle (the slugs of game modes and systems) is looked up by name at each run and reported when missing.
"""
import datetime
import http.client
import json
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

from .common import MiB, InternalError

FORMAT = 1
FEWEST_PLAYERS = 3
TOKEN_URL = "https://id.twitch.tv/oauth2/token"
API = "https://api.igdb.com/v4/"
USER_AGENT = "scarlett-catalogue-times"
PAGE = 500          # the most rows one answer holds
PAUSE = 0.3         # four requests a second are allowed
TIMEOUT = 60
TRIES = 4
MAX_ANSWER = 16 * MiB
MAX_FILE = 8 * MiB  # Scarlett takes no more
MAX_REQUESTS = 1000

# IGDB's external_game_source for the stores Scarlett knows a game's ID in, and what an ID there looks like.
STORES = {
    1: ("steam", re.compile(r"[1-9][0-9]{0,9}", re.ASCII)),
    5: ("gog", re.compile(r"[1-9][0-9]{0,11}", re.ASCII)),
    11: ("xbox", re.compile(r"[0-9A-Z]{12}", re.ASCII)),
}

# A game counts only with one of these: a time to beat says nothing about one that is only played against others.
MODES = ("single-player", "co-operative")

# IGDB's slug for each system, by the ID Scarlett gives an emulated game's (EmuPlatforms). Several are one system there.
SYSTEMS = {
    "nes": "nes", "famicom": "nes", "snes": "snes", "sfam": "snes", "n64": "n64", "gb": "gb", "gbc": "gbc", "gba": "gba",
    "nds": "nds", "3ds": "n3ds", "new-nintendo-3ds": "n3ds", "ngc": "gc", "wii": "wii", "wiiu": "wiiu", "switch": "switch",
    "virtualboy": "virtualboy", "ps": "psx", "ps2": "ps2", "ps3": "ps3", "psp": "psp",
    "genesis-slash-megadrive": "genesis", "sms": "mastersystem", "gamegear": "gamegear", "sega32": "sega32x",
    "sega-cd": "segacd", "saturn": "saturn", "dc": "dreamcast", "xbox": "xbox", "xbox360": "xbox360", "arcade": "arcade",
    "neogeoaes": "neogeo", "neogeomvs": "neogeo", "neo-geo-pocket": "ngp", "neo-geo-pocket-color": "ngp",
    "turbografx16--1": "pcengine", "turbografx-16-slash-pc-engine-cd": "pcenginecd", "atari2600": "atari2600",
    "atari7800": "atari7800", "lynx": "atarilynx", "wonderswan": "wonderswan", "wonderswan-color": "wonderswan", "3do": "3do",
}


class TimesError(InternalError):
    """The file can't be made today. The one published stays as it is."""


# ── IGDB ─────────────────────────────────────────────────────────────


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Igdb:
    """Asks IGDB, one request at a time and no faster than it allows. Never puts the key or the token in a message."""

    def __init__(self, client_id, secret, opener=None, sleep=time.sleep):
        if not client_id or not secret:
            raise TimesError("the client ID and secret aren't set")
        self._id, self._secret = client_id, secret
        self._opener = opener or urllib.request.build_opener(_NoRedirect())
        self._sleep = sleep
        self._token = None
        self.requests = 0

    def _post(self, what, url, body, headers):
        for attempt in range(1, TRIES + 1):
            self.requests += 1
            if self.requests > MAX_REQUESTS:
                raise TimesError(f"more than {MAX_REQUESTS} requests: something is asking in circles")
            self._sleep(PAUSE)
            request = urllib.request.Request(url, data=body.encode("utf-8"), method="POST",
                                             headers={"User-Agent": USER_AGENT, "Accept": "application/json", **headers})
            try:
                with self._opener.open(request, timeout=TIMEOUT) as response:
                    data = response.read(MAX_ANSWER + 1)
            except urllib.error.HTTPError as error:
                error.close()
                why, again = f"answered {error.code}", error.code == 429 or error.code >= 500
            except (OSError, http.client.HTTPException) as error:
                why, again = f"didn't answer ({type(error).__name__})", True
            else:
                if len(data) > MAX_ANSWER:
                    raise TimesError(f"{what}: the answer is too large")
                try:
                    return json.loads(data)
                except ValueError:
                    why, again = "the answer isn't JSON", True  # cut off, maybe
            if not again or attempt == TRIES:
                raise TimesError(f"{what}: {why}")
            self._sleep(2 ** attempt)

    def _sign_in(self):
        answer = self._post("the sign-in", TOKEN_URL, urllib.parse.urlencode(
            {"client_id": self._id, "client_secret": self._secret, "grant_type": "client_credentials"}),
            {"Content-Type": "application/x-www-form-urlencoded"})
        token = answer.get("access_token") if isinstance(answer, dict) else None
        if not isinstance(token, str) or not token:
            raise TimesError("the sign-in: no token in the answer")
        self._token = token

    def ask(self, endpoint, query):
        if self._token is None:
            self._sign_in()
        rows = self._post(endpoint, API + endpoint, query,
                          {"Client-ID": self._id, "Authorization": f"Bearer {self._token}", "Content-Type": "text/plain"})
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise TimesError(f"{endpoint}: the answer isn't a list of rows")
        return rows

    def all(self, endpoint, fields, where=None):
        """Every row, in order of ID, so rows added meanwhile can't shift a page."""
        last, rows = 0, []
        while True:
            conditions = f"id > {last}" + (f" & {where}" if where else "")
            page = self.ask(endpoint, f"fields {fields}; where {conditions}; sort id asc; limit {PAGE};")
            rows.extend(page)
            if len(page) < PAGE:
                return rows
            following = _whole(page[-1].get("id"))
            if following <= last:
                raise TimesError(f"{endpoint}: the pages don't go on")
            last = following

    def of(self, endpoint, fields, key, ids, where=None):
        """Every row whose key is one of these IDs."""
        rows = []
        for start in range(0, len(ids), PAGE):
            some = ",".join(str(i) for i in ids[start:start + PAGE])
            rows.extend(self.all(endpoint, fields, f"{key} = ({some})" + (f" & {where}" if where else "")))
        return rows


def _whole(value):
    """A whole number, or 0 for anything else."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


# ── The rules ────────────────────────────────────────────────────────


def minutes(row):
    """A row's times in minutes, [story, extras, everything] with 0 for one that isn't known; None when not to be shown."""
    if _whole(row.get("count")) < FEWEST_PLAYERS:
        return None
    seconds = [_whole(row.get(name)) for name in ("hastily", "normally", "completely")]
    known = [value for value in seconds if value]
    if not known or known != sorted(known):
        return None
    return [max(1, (value + 30) // 60) if value else 0 for value in seconds]


def name_key(name):
    """A name as Scarlett compares it (LaunchBoxMetadataIndex.NormalizeKey), near enough to tell which two are one."""
    kept = "".join(c for c in name.replace("&", "and") if c.isalnum())
    plain = unicodedata.normalize("NFKD", kept).casefold()
    return "".join(c for c in plain if c.isalnum())


def build(times, games, copies, modes, platforms, say=print):
    """The file's games from IGDB's rows."""
    wanted_modes = {row.get("id") for row in modes if row.get("slug") in MODES}
    if len(wanted_modes) != len(MODES):
        raise TimesError("game_modes: single-player and co-operative aren't both in it; were they renamed?")
    systems = {row.get("id"): SYSTEMS[row["slug"]] for row in platforms if row.get("slug") in SYSTEMS}
    missing = sorted(set(SYSTEMS) - {row.get("slug") for row in platforms})
    if missing:
        say(f"systems IGDB doesn't name (their games won't match): {', '.join(missing)}")

    known = {}
    for row in times:
        its = minutes(row)
        game = _whole(row.get("game_id"))
        # The row with more players, should a game have two.
        if game and its and (game not in known or known[game][1] < row["count"]):
            known[game] = (its, row["count"])
    about = {row.get("id"): row for row in games}
    ids = {}
    for row in copies:
        store, shape = STORES.get(row.get("external_game_source"), (None, None))
        uid = row.get("uid")
        if store is None or not isinstance(uid, str):
            continue
        uid = uid.strip().upper()
        if shape.fullmatch(uid):
            ids.setdefault(row.get("game"), {}).setdefault(store, set()).add(uid)

    # What two games with a time share says neither: found out before any is left out, or the one left out would lend its
    # name or ID to the other.
    def keys(game):
        row = about.get(game, {})
        name = " ".join(row["name"].split()) if isinstance(row.get("name"), str) else ""
        on = {systems[p] for p in row.get("platforms") or [] if p in systems}
        return ([("id", store, uid) for store, uids in ids.get(game, {}).items() for uid in uids]
                + [("name", s, name_key(name)) for s in on if name])

    seen = {}
    for game in {_whole(row.get("game_id")) for row in times}:
        for key in keys(game):
            seen.setdefault(key, set()).add(game)
    shared = {key for key, those in seen.items() if len(those) > 1}

    made, online, unmatched = [], 0, 0
    for game in sorted(known):
        its, players = known[game]
        row = about.get(game)
        if row is None:
            unmatched += 1
            continue
        if not wanted_modes & set(row.get("game_modes") or []):
            online += 1
            continue
        item = {}
        mine = [key for key in keys(game) if key not in shared]
        name = " ".join(row["name"].split()) if isinstance(row.get("name"), str) else ""
        on = sorted(key[1] for key in mine if key[0] == "name")
        if on:
            item["name"] = name
        item["times"], item["players"] = its, players
        for store, _ in STORES.values():
            uids = sorted(key[2] for key in mine if key[:2] == ("id", store))
            if uids:
                item[store] = uids
        if "name" in item:
            item["systems"] = on
        if len(item) == 2:
            unmatched += 1
            continue
        made.append(item)
    say(f"{len(times)} rows, {len(known)} worth showing, {online} without a single-player or co-op mode, "
        f"{unmatched} with nothing to match them by, {len(made)} in the file")
    return made


# ── The file ─────────────────────────────────────────────────────────


def text(games, made):
    """The file: a line for each game, so that a day's changes are a few lines."""
    lines = ",\n".join(json.dumps(game, ensure_ascii=False, separators=(",", ":")) for game in games)
    return f'{{"format":{FORMAT},"source":"IGDB","made":"{made}","games":[\n{lines}\n]}}\n'


def games_in(data):
    """The games in a published file, or None when it isn't one."""
    try:
        value = json.loads(data)
    except ValueError:
        return None
    games = value.get("games") if isinstance(value, dict) else None
    return games if isinstance(games, list) and value.get("format") == FORMAT else None


def collect(igdb, say=print):
    # Those not worth showing too: they can share a name or an ID with one that is.
    times = igdb.all("game_time_to_beats", "game_id,hastily,normally,completely,count")
    wanted = sorted({_whole(row.get("game_id")) for row in times} - {0})
    games = igdb.of("games", "name,platforms,game_modes", "id", wanted)
    sources = ",".join(str(source) for source in STORES)
    copies = igdb.of("external_games", "game,uid,external_game_source", "game", wanted, f"external_game_source = ({sources})")
    made = build(times, games, copies, igdb.all("game_modes", "slug"), igdb.all("platforms", "slug"), say)
    say(f"{igdb.requests} requests")
    return made


def write(igdb, out, published=None, least=1000, now=None, say=print):
    """
    Writes the file. False, and nothing written, when it would say what the published one does. Refuses a file that has
    fewer than `least` games, or lost more than a third of the published one's games or of those with an ID in one store:
    a bad day at IGDB mustn't empty every page.
    """
    games = collect(igdb, say)
    if len(games) < least:
        raise TimesError(f"only {len(games)} games, fewer than {least}")
    if published is not None:
        before = games_in(published)
        if before == games:
            say("Nothing changed.")
            return False
        for key in ("times", "systems", *(store for store, _ in STORES.values())):
            has, had = (sum(1 for game in some if key in game) for some in (games, before or []))
            if has * 3 < had * 2:
                raise TimesError(f"only {has} games with {key}, where {had} are published")
    made = (now or datetime.datetime.now(datetime.timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    data = text(games, made).encode("utf-8")
    if len(data) > MAX_FILE:
        raise TimesError("the file is larger than Scarlett takes")
    with open(out, "wb") as file:
        file.write(data)
    say(f"{len(data)} bytes")
    return True
