"""Album photos: the first one leads, the rest count in, and a lost leader never blocks a later album."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from app.bot import album_batch

KEY = (1, 2, "g")


class AlbumBatchTests(unittest.IsolatedAsyncioTestCase):
    def tearDown(self) -> None:
        album_batch._albums.clear()

    async def test_the_first_photo_leads_and_the_count_includes_every_photo(self) -> None:
        self.assertEqual([album_batch.join_album(KEY) for _ in range(3)], [True, False, False])
        with patch.object(album_batch, "ALBUM_SETTLE_SECONDS", 0):
            self.assertEqual(await album_batch.settle_album(KEY), 3)
        self.assertTrue(album_batch.join_album(KEY))

    def test_a_stale_album_is_led_again(self) -> None:
        with patch.object(album_batch.time, "monotonic", return_value=100.0):
            album_batch.join_album(KEY)
        with patch.object(album_batch.time, "monotonic", return_value=100.0 + album_batch.ALBUM_ENTRY_TTL_SECONDS + 1):
            self.assertTrue(album_batch.join_album(KEY))

    def test_a_leader_that_failed_hands_the_album_to_the_next_photo(self) -> None:
        album_batch.join_album(KEY)
        album_batch.leave_album(KEY)
        self.assertTrue(album_batch.join_album(KEY))


if __name__ == "__main__":
    unittest.main()
