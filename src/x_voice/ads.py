"""Recognize X promotion metadata without guessing from a post's wording."""

from __future__ import annotations

from typing import Any


def is_promoted_content(value: Any) -> bool:
    """Check a tweet or timeline item and its structural wrappers for ad markers."""
    if not isinstance(value, dict):
        return False
    for key in ("isPromoted", "is_promoted"):
        flag = value.get(key)
        if flag is True or flag == 1 or (isinstance(flag, str) and flag.lower() == "true"):
            return True
    for key in ("promotedMetadata", "promoted_metadata"):
        metadata = value.get(key)
        if isinstance(metadata, dict) or bool(metadata):
            return True
    for key in ("entryId", "entry_id"):
        if str(value.get(key, "")).startswith("promoted-tweet-"):
            return True
    # A module may contain both organic and promoted items. Inspect each child
    # separately rather than treating the entire module as an advertisement.
    return any(is_promoted_content(value.get(key)) for key in ("content", "item", "itemContent"))


def strip_promoted_items(value: Any) -> tuple[Any, int]:
    """Copy a GraphQL response, dropping promoted list items and retaining cursors."""
    skipped = 0
    if isinstance(value, list):
        result = []
        for item in value:
            if is_promoted_content(item):
                skipped += 1
                continue
            cleaned, count = strip_promoted_items(item)
            result.append(cleaned)
            skipped += count
        return result, skipped
    if isinstance(value, dict):
        result_dict = {}
        for key, item in value.items():
            cleaned, count = strip_promoted_items(item)
            result_dict[key] = cleaned
            skipped += count
        return result_dict, skipped
    return value, 0
