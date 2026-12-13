import io
import os
import unittest
import urllib.error
from email.message import Message

from helpers import TempCase

from cat import fetch as fetch_module
from cat.fetch import FetchError, get, host_allowed


class FakeResponse(io.BytesIO):
    def __init__(self, data, length=None):
        super().__init__(data)
        self.headers = Message()
        if length is not None:
            self.headers["Content-Length"] = str(length)


class FakeOpener:
    """Answers from a table {url: data or ("redirect", location)}; records the requests."""

    def __init__(self, table):
        self.table = table
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append(request)
        answer = self.table.get(request.full_url)
        if answer is None:
            raise urllib.error.HTTPError(request.full_url, 404, "Not Found", Message(), None)
        if isinstance(answer, tuple):
            headers = Message()
            headers["Location"] = answer[1]
            raise urllib.error.HTTPError(request.full_url, 302, "Found", headers, None)
        return FakeResponse(answer)


FILE = "https://github.com/user-attachments/files/1/m.zip"
STORAGE = "https://objects.githubusercontent.com/x/m.zip"


def auth(request):
    return request.get_header("Authorization") or request.unredirected_hdrs.get("Authorization")


class FetchTest(TempCase):
    def test_hosts(self):
        self.assertTrue(host_allowed("https://github.com/x"))
        self.assertTrue(host_allowed("https://objects.githubusercontent.com/x"))
        self.assertFalse(host_allowed("http://github.com/x"))
        self.assertFalse(host_allowed("https://github.com.evil.com/x"))
        self.assertFalse(host_allowed("https://evilgithubusercontent.com/x"))
        self.assertTrue(host_allowed("https://github-production-user-asset-6210df.s3.amazonaws.com/1/2.png?X=1"))
        self.assertFalse(host_allowed("https://other-bucket.s3.amazonaws.com/1/2.png"))
        self.assertFalse(host_allowed("https://user:pw@github.com/x"))
        self.assertFalse(host_allowed("https://github.com:8443/x"))

    def test_token_only_to_github_com(self):
        opener = FakeOpener({FILE: ("redirect", STORAGE), STORAGE: b"zipdata"})
        self.assertEqual(get(FILE, 100, token="secret", opener=opener), b"zipdata")
        self.assertEqual(auth(opener.requests[0]), "Bearer secret")
        self.assertIsNone(auth(opener.requests[1]))

    def test_redirect_elsewhere_refused(self):
        opener = FakeOpener({FILE: ("redirect", "https://example.com/m.zip")})
        with self.assertRaises(FetchError):
            get(FILE, 100, opener=opener)
        self.assertEqual(len(opener.requests), 1)

    def test_too_many_redirects(self):
        table = {f"https://github.com/r{n}": ("redirect", f"https://github.com/r{n + 1}") for n in range(10)}
        with self.assertRaises(FetchError):
            get("https://github.com/r0", 100, opener=FakeOpener(table))

    def test_cap(self):
        with self.assertRaises(FetchError):
            get(FILE, 5, opener=FakeOpener({FILE: b"123456"}))
        self.assertEqual(get(FILE, 6, opener=FakeOpener({FILE: b"123456"})), b"123456")

    def test_fetch_writes_record(self):
        shot = "https://github.com/user-attachments/assets/0f1e2d3c-4b5a-6978-8a9b-000000000001"
        opener = FakeOpener({FILE: b"zip"})
        ok = fetch_module.fetch({"file_url": FILE, "screenshot_urls": [shot, "https://evil.com/x"]},
                                self.path("in"), opener=opener)
        self.assertTrue(ok)
        with open(self.path("in", "package.zip"), "rb") as file:
            self.assertEqual(file.read(), b"zip")
        self.assertFalse(os.path.exists(self.path("in", "shot-1")))
        import json
        with open(self.path("in", "fetch.json")) as file:
            record = json.load(file)
        self.assertEqual(record["package"]["size"], 3)
        self.assertEqual([s["ok"] for s in record["screenshots"]], [False, False])


if __name__ == "__main__":
    unittest.main()
