"""After an action the panel answers on the page it was sent from, and only ever on a page of the panel."""

from __future__ import annotations

import unittest
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi import FastAPI
from fastapi.responses import RedirectResponse

from app.api.keep_place import KeepPlaceMiddleware, place_after_action


class PlaceAfterActionTests(unittest.TestCase):
    def test_the_same_list_keeps_its_filter_and_order(self) -> None:
        place = place_after_action("/users/57/staff-note", "/users?edit=57&ok=done", "/users?sort=e&page=2")
        self.assertEqual(place, "/users?sort=e&page=2&ok=done")

    def test_an_edit_sent_from_another_section_returns_there(self) -> None:
        self.assertEqual(place_after_action("/users/57/block", "/users?edit=57&err=no", "/finance?tab=orders"), "/finance?tab=orders&err=no")

    def test_an_old_message_and_the_open_window_are_not_carried_along(self) -> None:
        self.assertEqual(place_after_action("/users/57/block", "/users?edit=57&ok=new", "/users?edit=57&ok=old&sort=e"), "/users?sort=e&ok=new")

    def test_a_repeated_filter_is_kept_whole(self) -> None:
        self.assertEqual(place_after_action("/plans/1/save", "/plans?ok=x", "/plans?s=a&s=b"), "/plans?s=a&s=b&ok=x")

    def test_an_answer_that_leads_somewhere_is_left_alone(self) -> None:
        for action, location, came_from in (
            ("/plans/create", "/plans?tab=addons&ok=x", "/plans"),
            ("/orders/1/approve", "/orders?ok=x", "/finance"),
            ("/users/5/block", "/users?edit=5", "/finance"),
            ("/users/5/block", "https://elsewhere.test/?ok=x", "/users"),
            ("/users/5/delete", "/users?ok=x", "/users/5/edit"),
        ):
            with self.subTest(location=location, came_from=came_from):
                self.assertIsNone(place_after_action(action, location, came_from))


class KeepPlaceMiddlewareTests(unittest.IsolatedAsyncioTestCase):
    async def send(self, referer: str) -> str:
        app = FastAPI()
        app.add_middleware(KeepPlaceMiddleware)

        @app.post("/users/57/block")
        async def block() -> RedirectResponse:
            return RedirectResponse("/users?edit=57&ok=done", status_code=303)

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://panel.test") as client:
            response = await client.post("/users/57/block", headers={"referer": referer})
        return response.headers["location"]

    async def test_the_page_named_by_the_browser_is_used(self) -> None:
        location = urlsplit(await self.send("http://panel.test/finance?tab=orders"))
        self.assertEqual((location.path, parse_qs(location.query)), ("/finance", {"tab": ["orders"], "ok": ["done"]}))

    async def test_another_host_never_decides_where_the_answer_goes(self) -> None:
        for referer in ("http://evil.test/finance", "http://panel.test//evil.test/x", "not a url", ""):
            with self.subTest(referer=referer):
                location = await self.send(referer)
                self.assertFalse(location.startswith("//"))
                self.assertEqual(urlsplit(location).netloc, "")
                self.assertTrue(location.startswith("/users?edit=57"))


if __name__ == "__main__":
    unittest.main()
