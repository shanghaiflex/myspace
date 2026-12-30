"""Exercise the actual login handler without binding a port or using a site password."""
import io
import unittest
from unittest.mock import patch

import serve


class Request:
    def __init__(self, method, path, body):
        self.input = io.BytesIO(
            f"{method} {path} HTTP/1.0\r\nHost: localhost\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body
        )
        self.output = bytearray()

    def makefile(self, *args):
        return self.input

    def sendall(self, data):
        self.output.extend(data)


class LoginThemeTest(unittest.TestCase):
    def request(self, method, path, data=b""):
        req = Request(method, path, data)
        with patch.object(serve, "PASSWORD", "test"), patch.object(serve.Handler, "log_message"):
            serve.Handler(req, ("127.0.0.1", 1234), None)
        headers, body = bytes(req.output).split(b"\r\n\r\n", 1)
        return int(headers.split()[1]), headers, body

    def test_only_login_assets_public(self):
        for method in ("GET", "HEAD"):
            for path in ("/theme.css?v=1", "/assets/mitosis.svg", "/assets/cell.svg",
                         "/assets/tissue.svg", "/assets/optics.svg",
                         "/assets/manrope-latin.woff2", "/assets/manrope-cyrillic.woff2"):
                with self.subTest(method=method, path=path):
                    status, _, body = self.request(method, path)
                    self.assertEqual(status, 200)
                    self.assertEqual(bool(body), method == "GET")
            for path in ("/", "/films.html", "/movies.json", "/assets/", "/assets/mitosis.webp", "/assets/figures.webp",
                         "/assets/source-serif-4.woff2", "/app.js"):
                with self.subTest(method=method, path=path):
                    status, headers, _ = self.request(method, path)
                    self.assertEqual(status, 302)
                    self.assertIn(b"Location: /login?next=", headers)
            self.assertEqual(self.request(method, "/api/health")[0], 401)

    def test_login_preserves_destination(self):
        status, _, page = self.request("GET", "/login?next=%2Ffilms.html")
        self.assertEqual(status, 200)
        self.assertIn(f'/theme.css?v={serve.THEME_VERSION}'.encode(), page)
        self.assertIn(b'name="next" value="/films.html"', page)
        with patch.dict(serve.FAILS, clear=True), patch.object(serve.time, "sleep"):
            status, _, page = self.request("POST", "/login", b"password=wrong&next=%2Ffilms.html")
            self.assertEqual(status, 401)
            self.assertIn("Неверный пароль".encode(), page)
            self.assertIn(b'name="next" value="/films.html"', page)
            status, headers, _ = self.request("POST", "/login", b"password=test&next=%2Ffilms.html")
            self.assertEqual(status, 302)
            self.assertIn(b"Location: /films.html", headers)
            self.assertIn(b"Set-Cookie:", headers)
