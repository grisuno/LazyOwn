"""LazyFeeds: public vulnerability intelligence as YAML-declared feeds.

One feed is one lazyaddon YAML with a ``feed`` block; this package owns the
engine that turns those declarations into local, queryable intelligence:

- :mod:`~modules.lazy_feeds.spec` - schema and endpoint expansion
- :mod:`~modules.lazy_feeds.registry` - catalogue loading
- :mod:`~modules.lazy_feeds.http` - bounded cached downloads
- :mod:`~modules.lazy_feeds.store` - atomic on-disk artefacts
- :mod:`~modules.lazy_feeds.parsers` - one parser module per feed
- :mod:`~modules.lazy_feeds.sync` - sync orchestration
- :mod:`~modules.lazy_feeds.stock` - exploit stock for auto_pwn/apt_chain/auto_loop
- :mod:`~modules.lazy_feeds.intel` - CVE/CWE/technique/version fusion
- :mod:`~modules.lazy_feeds.playbook` - class-to-command recommendations
- :mod:`~modules.lazy_feeds.render` - plain-text reports

The operator surface is the ``lazyfeed`` shell command
(:mod:`cli.commands.feeds`) and the per-feed addons
(``lazyaddons/cve_<feed>.yaml``).
"""

from __future__ import annotations

from modules.lazy_feeds.registry import get, load_all, names
from modules.lazy_feeds.spec import FeedSpec, FeedSpecError, expand_endpoints
from modules.lazy_feeds.sync import FeedSyncError, SyncResult, sync_all
from modules.lazy_feeds.sync import sync as sync_feed

__all__ = [
    "FeedSpec",
    "FeedSpecError",
    "FeedSyncError",
    "SyncResult",
    "expand_endpoints",
    "get",
    "load_all",
    "names",
    "sync_all",
    "sync_feed",
]
