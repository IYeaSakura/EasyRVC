"""Streaming voice changer.

Layering, from cheapest to heaviest:

``config``    validated, immutable knobs (the only place user input is parsed)
``dsp``       pure numpy building blocks (ring buffer, SOLA, gate, resampler)
``devices``   PortAudio discovery, sample-rate planning and stream factories
``converter`` the shared RVC model, adapted to per-window inference
``session``   one live stream: callback + worker + telemetry
``manager``   lifecycle for the single session, used by the HTTP layer
"""

from .config import PRESETS, RECOMMENDED, RealtimeConfig, RealtimeError, recommended_payload
from .converter import ChunkConverter, SpeakerIndex
from .devices import DeviceCatalog
from .manager import RealtimeManager
from .session import RealtimeSession

__all__ = [
    "PRESETS",
    "RECOMMENDED",
    "ChunkConverter",
    "DeviceCatalog",
    "RealtimeConfig",
    "RealtimeError",
    "RealtimeManager",
    "RealtimeSession",
    "SpeakerIndex",
    "recommended_payload",
]
