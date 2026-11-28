"""Tests for SQLite SeenStore deduplication and pruning."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from x_voice.fetcher import TweetItem
from x_voice.store import SeenStore


def _tweet(tweet_id: str) -> TweetItem:
    return TweetItem(
        id=tweet_id,
        text=f"tweet {tweet_id}",
        author_name="Tester",
        author_screen_name="tester",
        created_at="",
        created_at_iso="2026-11-28T04:00:00Z",
    )


class StoreTests(unittest.TestCase):
    def test_filter_and_mark_seen(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SeenStore(Path(tmp) / "state.db")
            batch = [_tweet("101"), _tweet("102"), _tweet("101")]
            unseen = store.filter_unseen(batch)
            self.assertEqual([t.id for t in unseen], ["101", "102"])

            store.mark_seen([_tweet("101")], spoken=True)
            unseen_after = store.filter_unseen(batch)
            self.assertEqual([t.id for t in unseen_after], ["102"])

    def test_prune_keeps_latest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SeenStore(Path(tmp) / "state.db")
            tweets = [_tweet(str(i)) for i in range(10)]
            store.mark_seen(tweets, spoken=False)
            deleted = store.prune(keep_latest=4)
            self.assertEqual(deleted, 6)
            remaining = store.get_seen_ids([str(i) for i in range(10)])
            self.assertEqual(len(remaining), 4)


if __name__ == "__main__":
    unittest.main()
