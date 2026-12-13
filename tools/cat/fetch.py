"""Downloads a submission's attachments from GitHub's own attachment addresses only, with size caps."""
import os
import urllib.error
import urllib.parse
import urllib.request

from .common import MiB, write_json
from .issue import FILE_URL_RE, SHOT_URL_RE
from .pictures import SHOT_MAX_SENT

TIMEOUT = 30
MAX_REDIRECTS = 5
PACKAGE_CAP = 8 * MiB
USER_AGENT = "scarlett-catalogue-intake"
REDIRECT_CODES = (301, 302, 303, 307, 308)
# Where github.com sends a request for a picture dragged into an issue (seen 2026-12): GitHub's own storage bucket.
# Only ever reached by a redirect, since the first address must be a github.com attachment address.
STORAGE_HOSTS = ("github-production-user-asset-6210df.s3.amazonaws.com",)


class FetchError(Exception):
    pass


def host_allowed(url):
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or parts.username or parts.password:
        return False
    if parts.port not in (None, 443):
        return False
    return host == "github.com" or host.endswith(".githubusercontent.com") or host in STORAGE_HOSTS


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Turns every redirect into an HTTPError, so the loop in get() decides where to go."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _opener():
    # No HTTP handler: plain http is never spoken. No cookie handler. Proxies from the environment are kept.
    opener = urllib.request.OpenerDirector()
    for handler in (urllib.request.ProxyHandler(), urllib.request.HTTPSHandler(), _NoRedirect(),
                    urllib.request.HTTPDefaultErrorHandler(), urllib.request.HTTPErrorProcessor()):
        opener.add_handler(handler)
    return opener


def get(url, cap, token=None, opener=None):
    """
    The body at url, following at most five redirects to GitHub hosts only, refusing more than cap bytes.
    The token goes only to a request whose host is exactly github.com.
    """
    opener = opener or _opener()
    for _ in range(MAX_REDIRECTS + 1):
        if not host_allowed(url):
            raise FetchError("the address isn't one of GitHub's")
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
        if token and urllib.parse.urlsplit(url).hostname.lower() == "github.com":
            request.add_unredirected_header("Authorization", f"Bearer {token}")
        try:
            response = opener.open(request, timeout=TIMEOUT)
        except urllib.error.HTTPError as error:
            location = error.headers.get("Location") if error.headers else None
            error.close()
            if error.code in REDIRECT_CODES and location:
                url = urllib.parse.urljoin(url, location)
                continue
            raise FetchError(f"GitHub answered {error.code}") from None
        except (urllib.error.URLError, OSError, ValueError) as error:
            raise FetchError(f"couldn't connect ({type(error).__name__})") from None
        with response:
            length = response.headers.get("Content-Length")
            if length and length.isdigit() and int(length) > cap:
                raise FetchError("too large")
            chunks, total = [], 0
            try:
                while True:
                    chunk = response.read(64 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > cap:
                        raise FetchError("too large")
                    chunks.append(chunk)
            except (OSError, ValueError) as error:
                raise FetchError(f"the download broke off ({type(error).__name__})") from None
            return b"".join(chunks)
    raise FetchError("too many redirects")


def fetch(submission, folder, opener=None):
    """Downloads the package and screenshots into folder; writes fetch.json. True when the package arrived."""
    os.makedirs(folder, exist_ok=True)
    token = os.environ.get("CATALOGUE_FETCH_TOKEN") or None
    record = {"package": None, "screenshots": []}

    def one(url, pattern, cap, name):
        if not isinstance(url, str) or not pattern.match(url):
            return {"ok": False, "size": None, "why": "not an attachment address"}
        try:
            data = get(url, cap, token, opener)
        except FetchError as error:
            return {"ok": False, "size": None, "why": str(error)}
        with open(os.path.join(folder, name), "wb") as file:
            file.write(data)
        return {"ok": True, "size": len(data), "why": None}

    url = submission.get("file_url") if isinstance(submission, dict) else None
    record["package"] = (one(url, FILE_URL_RE, PACKAGE_CAP, "package.zip") if url
                         else {"ok": False, "size": None, "why": "no file"})
    shots = submission.get("screenshot_urls") if isinstance(submission, dict) else None
    for number, shot in enumerate(shots if isinstance(shots, list) else [], start=1):
        if number > 5:
            break
        item = one(shot, SHOT_URL_RE, SHOT_MAX_SENT, f"shot-{number}")
        item["n"] = number
        record["screenshots"].append(item)
    write_json(os.path.join(folder, "fetch.json"), record)
    return record["package"]["ok"]
