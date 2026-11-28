"""SQLite persistence for deduplicating already-seen and spoken tweets."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Sequence

from .fetcher import TweetItem


class SeenStore:
    """Tracks processed tweet IDs so each tweet is spoken at most once."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS seen_tweets (
                    tweet_id TEXT PRIMARY KEY,
                    author_screen_name TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT '',
                    spoken INTEGER NOT NULL DEFAULT 0,
                    recorded_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_seen_recorded_at ON seen_tweets(recorded_at)"
            )

    def get_seen_ids(self, tweet_ids: Sequence[str]) -> set[str]:
        """Return the subset of tweet_ids already stored."""
        if not tweet_ids:
            return set()
        placeholders = ",".join("?" for _ in tweet_ids)
        query = f"SELECT tweet_id FROM seen_tweets WHERE tweet_id IN ({placeholders})"
        with self._connect() as conn:
            rows = conn.execute(query, list(tweet_ids)).fetchall()
        return {row[0] for row in rows}

    def filter_unseen(self, tweets: Sequence[TweetItem]) -> list[TweetItem]:
        """Return tweets whose IDs have not been recorded yet, preserving order."""
        seen = self.get_seen_ids([t.id for t in tweets if t.id])
        result: list[TweetItem] = []
        batch_seen: set[str] = set()
        for tweet in tweets:
            if not tweet.id or tweet.id in seen or tweet.id in batch_seen:
                continue
            batch_seen.add(tweet.id)
            result.append(tweet)
        return result

    def mark_seen(self, tweets: Sequence[TweetItem], spoken: bool) -> None:
        """Record tweets as seen (and optionally spoken)."""
        if not tweets:
            return
        now = datetime.now(timezone.utc).isoformat()
        spoken_val = 1 if spoken else 0
        rows = [
            (
                t.id,
                t.author_screen_name,
                t.created_at_iso or t.created_at,
                spoken_val,
                now,
            )
            for t in tweets
            if t.id
        ]
        if not rows:
            return
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO seen_tweets (tweet_id, author_screen_name, created_at, spoken, recorded_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(tweet_id) DO UPDATE SET
                    spoken = CASE WHEN excluded.spoken = 1 THEN 1 ELSE seen_tweets.spoken END
                """,
                rows,
            )

    def prune(self, keep_latest: int = 5000) -> int:
        """Delete oldest rows beyond `keep_latest` to bound DB size."""
        with self._connect() as conn:
            cur = conn.execute(
                """
                DELETE FROM seen_tweets
                WHERE tweet_id NOT IN (
                    SELECT tweet_id FROM seen_tweets
                    ORDER BY recorded_at DESC
                    LIMIT ?
                )
                """,
                (max(1, keep_latest),),
            )
            return cur.rowcount
