"""Official promotion metadata filtering, including real twitter-cli parsing."""

from __future__ import annotations

import copy
import unittest
from unittest import mock

from twitter_cli.client import TwitterClient

from x_voice.ads import is_promoted_content, strip_promoted_items
from x_voice.twitter_cli import AdFilteringTwitterClient


def _item(tweet_id: str, promoted: bool = False) -> dict:
    item = {
        "tweet_results": {"result": {
            "rest_id": tweet_id,
            "legacy": {"full_text": "A post about advertising", "lang": "en"},
            "core": {"user_results": {"result": {
                "rest_id": "u1", "legacy": {"name": "Alice", "screen_name": "alice"},
            }}},
        }},
    }
    if promoted:
        item["promotedMetadata"] = {"advertiser_results": {"result": {"rest_id": "u1"}}}
    return item


def _entry(tweet_id: str, promoted: bool = False) -> dict:
    return {"entryId": f"tweet-{tweet_id}", "content": {"itemContent": _item(tweet_id, promoted)}}


class AdFilteringTests(unittest.TestCase):
    def test_official_markers_and_false_flags(self) -> None:
        for marker in (
            {"isPromoted": True}, {"is_promoted": True}, {"isPromoted": "true"},
            {"promotedMetadata": {}}, {"promoted_metadata": {"id": "ad1"}},
            {"entryId": "promoted-tweet-1"},
        ):
            with self.subTest(marker=marker):
                self.assertTrue(is_promoted_content(marker))
        for organic in (
            {"isPromoted": False}, {"isPromoted": "false"},
            {"promotedMetadata": None}, {"text": "广告、产品介绍、Sponsored, #ad"},
            {"author": {"screenName": "advertiser"}},
            {"quotedTweet": {"isPromoted": True}},
        ):
            with self.subTest(organic=organic):
                self.assertFalse(is_promoted_content(organic))

    def test_mixed_module_keeps_organic_items_cursors_and_original_response(self) -> None:
        organic = _entry("organic")
        module = {"entryId": "conversation-1", "content": {"items": [
            {"entryId": "ad-reply", "item": {"itemContent": _item("ad", True)}},
            {"entryId": "reply", "item": {"itemContent": _item("reply")}},
        ]}}
        cursor = {"entryId": "cursor-bottom", "content": {"cursorType": "Bottom", "value": "next"}}
        response = {"instructions": [{"entries": [_entry("ad", True), organic, module, cursor]}]}
        original = copy.deepcopy(response)
        cleaned, skipped = strip_promoted_items(response)
        self.assertEqual(skipped, 2)
        self.assertEqual(response, original)
        entries = cleaned["instructions"][0]["entries"]
        self.assertEqual(entries[0], organic)
        self.assertEqual(entries[-1], cursor)
        self.assertEqual([item["entryId"] for item in entries[1]["content"]["items"]], ["reply"])

    def test_ad_only_page_continues_pagination_and_disables_promoted_requests(self) -> None:
        first_page = {"instructions": [{"entries": [
            _entry("ad", True),
            {"content": {"cursorType": "Bottom", "value": "page2"}},
        ]}]}
        second_page = {"instructions": [{"entries": [_entry("organic")]}]}
        with (
            mock.patch.object(TwitterClient, "_ensure_client_transaction"),
            mock.patch.object(TwitterClient, "_graphql_get", side_effect=[first_page, second_page]) as request,
            self.assertLogs("x_voice.twitter_cli", level="WARNING") as logs,
        ):
            client = AdFilteringTwitterClient("unused", "unused", {"requestDelay": 0})
            tweets = client._fetch_timeline(
                "TweetDetail", 1, lambda data: data["instructions"],
                extra_variables={"includePromotedContent": True},
            )
        self.assertEqual([tweet.id for tweet in tweets], ["organic"])
        self.assertEqual(request.call_count, 2)
        for call in request.call_args_list:
            self.assertFalse(call.args[1]["includePromotedContent"])
        self.assertEqual(request.call_args_list[1].args[1]["cursor"], "page2")
        self.assertIn("Skipped 1 promoted items", logs.output[0])


if __name__ == "__main__":
    unittest.main()
