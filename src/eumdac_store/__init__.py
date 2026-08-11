"""eumdac-store — robust EUMDAC downloader with a ducat-backed on-disk catalog.

Public API::

    from eumdac_store import EumdacStore, StoreConfig
    store = EumdacStore(StoreConfig.from_yaml("examples/ascat_szf.yaml"))
    result = store.download(days=1)              # or start=, end=, specific_dates=

See the CLI (``eumdac-store download|list|sync|status``) for the same
capabilities from a shell.
"""

from __future__ import annotations

from .config import MAX_PARALLEL_CONNECTIONS, StoreConfig
from .integrity import CorruptDownloadError, CorruptKind
from .service import DownloadResult, EumdacStore

__all__ = [
    "EumdacStore",
    "StoreConfig",
    "DownloadResult",
    "CorruptKind",
    "CorruptDownloadError",
    "MAX_PARALLEL_CONNECTIONS",
]
