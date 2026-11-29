"""Main CLI runner, locking, and 10-minute scheduling loop."""

from __future__ import annotations

import argparse
import fcntl
import logging
import queue
import random
import signal
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .config import AppConfig, ConfigError, normalize_proxy_url
from .fetcher import (
    FetchError,
    TweetItem,
    check_auth_status,
    fetch_timeline,
    fetch_tweet_replies,
)
from .formatter import SpeechItem, build_speech_item, is_speakable_tweet
from .store import SeenStore
from .translator import DefaultTranslator, Translator
from .tts import (
    PreparedAudio,
    play_prepared_audio,
    prepare_audio,
    resolve_player_command,
    speak_batch,
    speak_item,
)

logger = logging.getLogger("x_voice")


@contextmanager
def acquire_run_lock(lock_path: Path) -> Iterator[bool]:
    """Acquire a non-blocking exclusive file lock to prevent overlapping runs."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "w", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield True
        except BlockingIOError:
            yield False
        finally:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass


_SENTINEL = object()


def _prepare_tweet_group(
    m_idx: int,
    total_main: int,
    tweet: TweetItem,
    config: AppConfig,
    store: SeenStore,
    db_lock: threading.Lock,
    seen_reply_ids: set[str],
    active_translator: Translator | None,
    effective_reply_fetcher,
    reply_limit: int,
    should_fetch_replies: bool,
    should_persist: bool,
    last_reply_fetch_at: float,
) -> tuple[list[tuple[SpeechItem, str]], float]:
    """Build SpeechItems for a main tweet and its replies together."""
    group: list[tuple[SpeechItem, str]] = []
    main_item = build_speech_item(tweet, config, translator=active_translator)
    if main_item is None:
        return group, last_reply_fetch_at
    group.append((main_item, f"{m_idx}/{total_main}"))

    if effective_reply_fetcher is None or not should_fetch_replies:
        return group, last_reply_fetch_at

    if last_reply_fetch_at > 0 and config.reply_fetch_delay_seconds > 0:
        elapsed = time.monotonic() - last_reply_fetch_at
        remaining = config.reply_fetch_delay_seconds - elapsed
        if remaining > 0:
            time.sleep(remaining)

    new_fetch_ts = time.monotonic()
    try:
        raw_replies = effective_reply_fetcher(
            config,
            tweet.id,
            count=max(5, reply_limit + 3),
        )
    except FetchError as exc:
        logger.warning("Failed to fetch replies for tweet %s: %s", tweet.id, exc)
        return group, new_fetch_ts

    with db_lock:
        unseen_replies = [
            r for r in store.filter_unseen(raw_replies) if r.id not in seen_reply_ids
        ]

    reply_candidates: list[TweetItem] = []
    ignored_replies: list[TweetItem] = []
    for reply in unseen_replies:
        seen_reply_ids.add(reply.id)
        if is_speakable_tweet(reply, config, is_reply=True):
            reply_candidates.append(reply)
        else:
            ignored_replies.append(reply)

    chosen_replies = reply_candidates[:reply_limit]
    ignored_replies.extend(reply_candidates[reply_limit:])
    if should_persist and ignored_replies:
        with db_lock:
            store.mark_seen(ignored_replies, spoken=False)

    for r_idx, reply in enumerate(chosen_replies, start=1):
        reply_item = build_speech_item(
            reply,
            config,
            translator=active_translator,
            is_reply=True,
            reply_index=r_idx,
            parent_tweet_id=tweet.id,
        )
        if reply_item is not None:
            group.append((reply_item, f"{m_idx}.{r_idx}"))

    return group, new_fetch_ts


def _put_with_stop(
    audio_queue: queue.Queue,
    value: object,
    stop_event: threading.Event,
) -> bool:
    while not stop_event.is_set():
        try:
            audio_queue.put(value, timeout=0.3)
            return True
        except queue.Full:
            continue
    return False


def run_once(
    config: AppConfig,
    feed_type: str | None = None,
    fetch_count: int | None = None,
    max_speak: int | None = None,
    max_replies: int | None = None,
    input_json: Path | None = None,
    dry_run: bool = False,
    mark_seen_on_dry_run: bool = False,
    speaker=speak_batch,
    translator: Translator | None = None,
    reply_fetcher=None,
) -> int:
    """Execute one pipelined fetch -> translate -> pre-synthesize -> gapless play cycle.

    Each main tweet and its replies are prepared as a group and pre-synthesized
    ahead of playback so consecutive items play smoothly without network pauses.
    Returns the total number of items spoken (main tweets + replies).
    """
    with acquire_run_lock(config.lock_path) as acquired:
        if not acquired:
            logger.info("Another x-voice run is already in progress; skipping this cycle.")
            return 0

        tweets = fetch_timeline(
            config,
            feed_type=feed_type,
            count=fetch_count,
            input_json=input_json,
        )
        if not tweets:
            logger.info("Timeline returned 0 tweets.")
            return 0

        store = SeenStore(config.db_path)
        db_lock = threading.Lock()
        unseen = store.filter_unseen(tweets)
        if not unseen:
            logger.info("Fetched %d tweets; no new tweets to speak.", len(tweets))
            return 0

        candidates: list[TweetItem] = []
        skipped_tweets: list[TweetItem] = []
        for tweet in unseen:
            if is_speakable_tweet(tweet, config):
                candidates.append(tweet)
            else:
                skipped_tweets.append(tweet)

        promoted_count = sum(tweet.is_promoted for tweet in skipped_tweets)
        if promoted_count:
            logger.info("Skipped %d promoted tweets.", promoted_count)

        speak_limit = max_speak if max_speak is not None else config.max_speak_per_run
        selected_tweets = candidates[:speak_limit]
        overflow_tweets = candidates[speak_limit:]
        should_persist = not dry_run or mark_seen_on_dry_run

        if should_persist:
            store.mark_seen(skipped_tweets + overflow_tweets, spoken=False)

        active_translator = translator
        if active_translator is None and config.translate_enabled:
            active_translator = DefaultTranslator(config)

        reply_limit = max_replies if max_replies is not None else config.max_replies_per_tweet
        should_fetch_replies = config.include_replies and reply_limit > 0
        effective_reply_fetcher = reply_fetcher
        if effective_reply_fetcher is None and should_fetch_replies and input_json is None:
            effective_reply_fetcher = fetch_tweet_replies

        total_main = len(selected_tweets)
        logger.info(
            "Fetched %d tweets (%d unseen, preparing %d main tweets).",
            len(tweets),
            len(unseen),
            total_main,
        )

        use_builtin_speaker = speaker is speak_batch
        if use_builtin_speaker and not dry_run and total_main > 0:
            resolve_player_command(Path("/dev/null"))

        spoken_count = 0
        seen_reply_ids: set[str] = {t.id for t in selected_tweets}

        # Pipelined pre-synthesis mode for real audio playback:
        # prepares each main tweet + its replies as a group in the background
        # while the main thread plays prepared MP3s continuously without gaps.
        if use_builtin_speaker and not dry_run and total_main > 0:
            audio_queue: queue.Queue = queue.Queue(maxsize=16)
            stop_event = threading.Event()

            def _producer(tmp_root: Path) -> None:
                last_reply_fetch_at = 0.0
                try:
                    for m_idx, tweet in enumerate(selected_tweets, start=1):
                        if stop_event.is_set():
                            break
                        group, last_reply_fetch_at = _prepare_tweet_group(
                            m_idx=m_idx,
                            total_main=total_main,
                            tweet=tweet,
                            config=config,
                            store=store,
                            db_lock=db_lock,
                            seen_reply_ids=seen_reply_ids,
                            active_translator=active_translator,
                            effective_reply_fetcher=effective_reply_fetcher,
                            reply_limit=reply_limit,
                            should_fetch_replies=should_fetch_replies,
                            should_persist=should_persist,
                            last_reply_fetch_at=last_reply_fetch_at,
                        )
                        prepared_group: list[PreparedAudio] = []
                        for item, label in group:
                            if stop_event.is_set():
                                break
                            prepared = prepare_audio(item, config, label=label, out_dir=tmp_root)
                            if prepared is not None:
                                prepared_group.append(prepared)

                        for prepared in prepared_group:
                            if not _put_with_stop(audio_queue, prepared, stop_event):
                                prepared.audio_path.unlink(missing_ok=True)
                                break
                except Exception as exc:  # noqa: BLE001
                    logger.exception("Unexpected error in pre-synthesis worker: %s", exc)
                finally:
                    while True:
                        try:
                            audio_queue.put(_SENTINEL, timeout=0.3)
                            break
                        except queue.Full:
                            if stop_event.is_set():
                                break

            with tempfile.TemporaryDirectory(prefix="x-voice-") as tmp_dir:
                worker = threading.Thread(
                    target=_producer,
                    args=(Path(tmp_dir),),
                    name="x-voice-prep",
                    daemon=True,
                )
                worker.start()
                try:
                    while True:
                        item_or_sentinel = audio_queue.get()
                        if item_or_sentinel is _SENTINEL:
                            break
                        prepared = item_or_sentinel
                        assert isinstance(prepared, PreparedAudio)
                        if play_prepared_audio(prepared):
                            spoken_count += 1
                            if should_persist:
                                with db_lock:
                                    store.mark_seen([prepared.item.tweet], spoken=True)
                finally:
                    stop_event.set()
                    while not audio_queue.empty():
                        try:
                            leftover = audio_queue.get_nowait()
                            if isinstance(leftover, PreparedAudio):
                                leftover.audio_path.unlink(missing_ok=True)
                        except queue.Empty:
                            break
                    worker.join(timeout=2.0)

            if should_persist:
                store.prune()
            return spoken_count

        # Synchronous group-then-play mode for --dry-run or injected test speakers.
        last_reply_fetch_at = 0.0
        for m_idx, tweet in enumerate(selected_tweets, start=1):
            group, last_reply_fetch_at = _prepare_tweet_group(
                m_idx=m_idx,
                total_main=total_main,
                tweet=tweet,
                config=config,
                store=store,
                db_lock=db_lock,
                seen_reply_ids=seen_reply_ids,
                active_translator=active_translator,
                effective_reply_fetcher=effective_reply_fetcher,
                reply_limit=reply_limit,
                should_fetch_replies=should_fetch_replies,
                should_persist=should_persist,
                last_reply_fetch_at=last_reply_fetch_at,
            )
            for item, label in group:
                if use_builtin_speaker:
                    ok = speak_item(item, config, label=label, dry_run=dry_run)
                else:
                    ok = bool(speaker([item], config, dry_run=dry_run))
                if ok:
                    spoken_count += 1
                    if should_persist:
                        store.mark_seen([item.tweet], spoken=True)

        if should_persist:
            store.prune()

        return spoken_count


def run_daemon(
    config: AppConfig,
    feed_type: str | None = None,
    fetch_count: int | None = None,
    max_speak: int | None = None,
    max_replies: int | None = None,
    dry_run: bool = False,
) -> None:
    """Run continuously on the configured interval (default 10 minutes)."""
    running = True

    def _stop_handler(signum: int, _frame) -> None:
        nonlocal running
        logger.info("Received signal %d, shutting down after current cycle.", signum)
        running = False

    signal.signal(signal.SIGINT, _stop_handler)
    signal.signal(signal.SIGTERM, _stop_handler)

    while running:
        try:
            run_once(
                config,
                feed_type=feed_type,
                fetch_count=fetch_count,
                max_speak=max_speak,
                max_replies=max_replies,
                dry_run=dry_run,
            )
        except FetchError as exc:
            logger.error("Timeline fetch failed: %s", exc)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Unexpected error during run cycle: %s", exc)

        if not running:
            break

        jitter = random.uniform(0, config.jitter_seconds) if config.jitter_seconds > 0 else 0.0
        sleep_seconds = config.interval_seconds + jitter
        logger.info("Sleeping %.1f seconds until next cycle.", sleep_seconds)
        end_time = time.monotonic() + sleep_seconds
        while running and time.monotonic() < end_time:
            time.sleep(min(1.0, max(0.0, end_time - time.monotonic())))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="x-voice",
        description="Fetch X/Twitter For You timeline and read new tweets aloud.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help="Path to TOML configuration (default: x-voice.toml or XDG config).",
    )
    parser.add_argument(
        "--daemon",
        action="store_true",
        help="Run continuously at schedule.interval_seconds (default 600s).",
    )
    parser.add_argument(
        "--feed-type",
        choices=["for-you", "following"],
        default=None,
        help="Override timeline feed type (default from config: for-you).",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=None,
        help="Override number of tweets to fetch per run.",
    )
    parser.add_argument(
        "--max-speak",
        type=int,
        default=None,
        help="Override max number of new main tweets spoken per run.",
    )
    parser.add_argument(
        "--max-replies",
        type=int,
        default=None,
        help="Override max number of replies spoken per tweet (0 disables replies).",
    )
    parser.add_argument(
        "--no-replies",
        action="store_true",
        help="Skip fetching and speaking replies under timeline tweets.",
    )
    parser.add_argument(
        "--input-json",
        type=Path,
        default=None,
        help="Read tweets from a local JSON file instead of calling twitter-cli.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print formatted speech lines instead of synthesizing/playing audio.",
    )
    parser.add_argument(
        "--no-translate",
        action="store_true",
        help="Disable automatic Chinese translation for non-Chinese tweets.",
    )
    parser.add_argument(
        "--proxy",
        type=str,
        default=None,
        help="Override network.proxy from config (use 'none' to disable).",
    )
    parser.add_argument(
        "--mark-seen",
        action="store_true",
        help="When combined with --dry-run, still record tweets as seen in SQLite.",
    )
    parser.add_argument(
        "--check-auth",
        action="store_true",
        help="Check twitter-cli authentication status and exit.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    try:
        config = AppConfig.load(args.config)
    except ConfigError as exc:
        logger.error("%s", exc)
        return 1
    if args.no_translate:
        config.translate_enabled = False
    if args.no_replies:
        config.include_replies = False
    if args.proxy is not None:
        config.proxy_url = normalize_proxy_url(args.proxy)

    if args.check_auth:
        ok, message = check_auth_status(config)
        print(message or ("Authenticated" if ok else "Not authenticated"))
        return 0 if ok else 1

    if args.daemon:
        run_daemon(
            config,
            feed_type=args.feed_type,
            fetch_count=args.count,
            max_speak=args.max_speak,
            max_replies=args.max_replies,
            dry_run=args.dry_run,
        )
        return 0

    try:
        run_once(
            config,
            feed_type=args.feed_type,
            fetch_count=args.count,
            max_speak=args.max_speak,
            max_replies=args.max_replies,
            input_json=args.input_json,
            dry_run=args.dry_run,
            mark_seen_on_dry_run=args.mark_seen,
        )
        return 0
    except FetchError as exc:
        logger.error("%s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
