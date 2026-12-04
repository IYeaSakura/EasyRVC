"""Song search and audio fetching from public music sources.

The compute node owns this package: Relay never imports it, it only forwards
``song_search`` / ``song_fetch`` tasks to an agent (see ``relay/tasks.py``).

Adding a platform means writing one :class:`~app.songfetch.base.Source`
subclass and registering it in ``registry.default_sources``; the queue, the
relay protocol and the UI stay untouched.
"""

from . import credentials, probe
from .base import (
    PLATFORMS,
    PLATFORM_LABELS,
    Candidate,
    DownloadTarget,
    DownloadedMedia,
    FetchCancelled,
    FetchResult,
    SongError,
    Source,
    SourceError,
)
from .registry import SourceRegistry, default_sources, registry
from .service import (
    FetchRequest,
    SongService,
    active_sources,
    enabled,
    fetch,
    search,
    service,
    sources_status,
)

__all__ = [
    "PLATFORMS",
    "credentials",
    "probe",
    "PLATFORM_LABELS",
    "Candidate",
    "DownloadTarget",
    "DownloadedMedia",
    "FetchCancelled",
    "FetchRequest",
    "FetchResult",
    "SongError",
    "SongService",
    "Source",
    "SourceError",
    "SourceRegistry",
    "active_sources",
    "default_sources",
    "enabled",
    "fetch",
    "registry",
    "search",
    "service",
    "sources_status",
]
