"""Lifecycle owner for the single realtime session."""

from __future__ import annotations

import threading
from typing import Any

from .config import PRESETS, RealtimeConfig, RealtimeError, recommended_payload
from .converter import ChunkConverter
from .devices import DeviceCatalog
from .session import RealtimeSession


class RealtimeManager:
    """Creates, exposes and tears down the one live session.

    The manager is the only object the HTTP layer touches, so the API keeps
    working when the streaming internals change.
    """

    def __init__(self, engine) -> None:
        self.engine = engine
        self._lock = threading.RLock()
        self._catalog: DeviceCatalog | None = None
        self.session: RealtimeSession | None = None

    # -------------------------------------------------------------- discovery
    def _devices(self) -> DeviceCatalog:
        if self._catalog is None:
            self._catalog = DeviceCatalog()
        return self._catalog

    def devices(self) -> dict[str, Any]:
        try:
            return self._devices().snapshot()
        except RealtimeError as exc:
            return {"available": False, "inputs": [], "outputs": [], "error": str(exc)}

    @staticmethod
    def presets() -> dict[str, Any]:
        return {"presets": PRESETS, "recommended": recommended_payload()}

    # ------------------------------------------------------------------ state
    @property
    def active(self) -> bool:
        with self._lock:
            return bool(self.session and self.session.running)

    def status(self) -> dict[str, Any]:
        with self._lock:
            if self.session is None:
                return {"running": False, "available": True}
            return self.session.status()

    # ----------------------------------------------------------- start / stop
    def start(self, payload: dict[str, Any]) -> dict[str, Any]:
        config = RealtimeConfig.from_payload(payload)
        with self._lock:
            self._stop_locked()
            loaded, _ = self.engine.ensure_loaded(
                config.model_id, config.device, config.f0_device
            )
            converter = ChunkConverter(self.engine, loaded, config)
            session = RealtimeSession(converter, config, self._devices())
            try:
                session.start()
            except Exception:
                session.stop()
                raise
            self.session = session
            return session.status()

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()

    def _stop_locked(self) -> None:
        if self.session is not None:
            self.session.stop()
            self.session = None
