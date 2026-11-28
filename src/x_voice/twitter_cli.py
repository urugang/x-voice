"""Run twitter-cli with ad filtering before its parser discards promotion metadata.

The adapter runs in a child process, leaving the installed dependency untouched.
"""

from __future__ import annotations

import logging
from typing import Any

from twitter_cli.client import TwitterClient

from .ads import strip_promoted_items

logger = logging.getLogger(__name__)


class AdFilteringTwitterClient(TwitterClient):
    """Exclude official promotions from timeline and conversation responses."""

    def _graphql_get(
        self,
        operation_name: str,
        variables: dict[str, Any],
        features: dict[str, Any],
        field_toggles: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if "includePromotedContent" in variables:
            variables = {**variables, "includePromotedContent": False}
        data = super()._graphql_get(operation_name, variables, features, field_toggles=field_toggles)
        cleaned, skipped = strip_promoted_items(data)
        if skipped:
            logger.warning("Skipped %d promoted items in %s.", skipped, operation_name)
        return cleaned


def main() -> None:
    import twitter_cli.cli as cli_module

    cli_module.TwitterClient = AdFilteringTwitterClient
    cli_module.cli()


if __name__ == "__main__":
    main()
