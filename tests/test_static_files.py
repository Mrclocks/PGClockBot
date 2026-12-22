"""Static files: one compressed copy per file, cached for a week; guide pages are asked again after an update."""

from __future__ import annotations

import gzip
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.applications import Starlette
from starlette.middleware.gzip import GZipMiddleware
from starlette.testclient import TestClient

from app.api import static_files
from app.api.static_files import REVALIDATE, WEEK, GuideStatic, PanelStatic

CSS = "a { color: red }\n" * 400


class StaticFileTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(folder)
        (self.root / "app.css").write_text(CSS)
        (self.root / "small.css").write_text("a{}")
        (self.root / "logo.png").write_bytes(b"p" * 5000)
        (self.root / "page").mkdir()
        (self.root / "page" / "index.html").write_text("<p>guide</p>")
        self.enterContext(patch.dict(static_files._copies, clear=True))
        app = Starlette()
        app.mount("/static", PanelStatic(directory=folder))
        app.mount("/help", GuideStatic(directory=folder, html=True))
        app.add_middleware(GZipMiddleware, minimum_size=400)
        self.client = TestClient(app)

    def test_a_stylesheet_is_compressed_once_and_reads_the_same(self) -> None:
        with patch.object(static_files, "_compress", wraps=static_files._compress) as compress:
            answers = [self.client.get("/static/app.css") for _ in range(3)]
        self.assertEqual(compress.call_count, 1)
        for answer in answers:
            self.assertEqual(answer.text, CSS)
            self.assertEqual(answer.headers["content-encoding"], "gzip")
            self.assertEqual(answer.headers["cache-control"], WEEK)
            self.assertIn("Accept-Encoding", answer.headers["vary"])
            self.assertLess(int(answer.headers["content-length"]), len(CSS))

    def test_a_changed_file_is_compressed_again(self) -> None:
        self.client.get("/static/app.css")
        (self.root / "app.css").write_text(CSS + "b {}")
        os.utime(self.root / "app.css", ns=(1, 1))
        self.assertTrue(self.client.get("/static/app.css").text.endswith("b {}"))

    def test_a_visitor_without_gzip_or_with_a_range_gets_the_file_itself(self) -> None:
        plain = self.client.get("/static/app.css", headers={"accept-encoding": "identity"})
        self.assertNotIn("content-encoding", plain.headers)
        self.assertEqual(plain.text, CSS)
        part = self.client.get("/static/app.css", headers={"range": "bytes=0-3"})
        self.assertEqual((part.status_code, part.content), (206, b"a { "))

    def test_an_unchanged_file_is_answered_without_a_body(self) -> None:
        etag = self.client.get("/static/app.css").headers["etag"]
        again = self.client.get("/static/app.css", headers={"if-none-match": etag})
        self.assertEqual((again.status_code, again.content), (304, b""))

    def test_pictures_and_tiny_files_keep_no_copy(self) -> None:
        self.assertEqual(self.client.get("/static/logo.png").content, b"p" * 5000)
        self.assertEqual(self.client.get("/static/small.css").text, "a{}")
        self.assertEqual(static_files._copies, {})

    def test_guide_pages_are_asked_again_but_their_pictures_are_kept(self) -> None:
        for path in ("/help/page/", "/help/app.css"):
            self.assertEqual(self.client.get(path).headers["cache-control"], REVALIDATE, path)
        self.assertEqual(self.client.get("/help/logo.png").headers["cache-control"], WEEK)

    def test_the_copies_have_a_limit(self) -> None:
        self.enterContext(patch.object(static_files, "COPIES_KEPT", 2))
        for number in range(4):
            (self.root / f"{number}.js").write_text(f"/* {number} */" * 300)
            self.client.get(f"/static/{number}.js")
        self.assertEqual(len(static_files._copies), 2)

    def test_the_kept_copy_is_the_file(self) -> None:
        self.assertEqual(gzip.decompress(static_files._compress(str(self.root / "app.css"))).decode(), CSS)
