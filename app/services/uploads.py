"""Streaming upload handling: size caps, format checks, audio probing."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path

from fastapi import UploadFile

from ..audio import AudioError, AudioInfo, probe_audio
from ..config import SUPPORTED_EXTENSIONS
from .errors import ServiceError

CHUNK = 1024 * 1024


@dataclass
class StoredUpload:
    """A validated upload on disk, ready to be moved into a job directory."""

    path: Path
    name: str
    info: AudioInfo


class UploadService:
    """Saves an uploaded audio file inside the size and duration policy."""

    def __init__(
        self,
        directory: Path,
        *,
        max_bytes: int,
        max_duration: float = 600.0,
        min_duration: float = 0.6,
        extensions: dict[str, str] | None = None,
    ):
        self.directory = Path(directory)
        self.max_bytes = int(max_bytes)
        self.max_duration = float(max_duration)
        self.min_duration = float(min_duration)
        self.extensions = extensions or SUPPORTED_EXTENSIONS

    async def save(self, upload: UploadFile) -> StoredUpload:
        name = Path(upload.filename or "audio.wav").name
        suffix = Path(name).suffix.lower()
        if suffix not in self.extensions:
            raise ServiceError(
                f"不支持的格式 {suffix or '(无扩展名)'}；支持 "
                + "、".join(sorted(self.extensions)),
                415,
            )
        self.directory.mkdir(parents=True, exist_ok=True)
        target = self.directory / f"{uuid.uuid4().hex}{suffix}"
        total = 0
        try:
            with target.open("wb") as handle:
                while True:
                    chunk = await upload.read(CHUNK)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > self.max_bytes:
                        raise ServiceError(
                            f"文件超过 {self.max_bytes // CHUNK}MB 上限", 413
                        )
                    handle.write(chunk)
            if total < 1024:
                raise ServiceError("上传文件为空或过小", 422)
            info = self._probe(target)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        return StoredUpload(path=target, name=name, info=info)

    def _probe(self, path: Path) -> AudioInfo:
        try:
            info = probe_audio(path)
        except AudioError as exc:
            raise ServiceError(f"无法识别音频：{exc}", 422) from exc
        self._check_duration(info.duration)
        return info

    def _check_duration(self, duration: float) -> None:
        if duration < self.min_duration:
            raise ServiceError(
                f"音频太短，至少需要 {self.min_duration:g} 秒", 422
            )
        if duration > self.max_duration:
            minutes = int(self.max_duration // 60) or 1
            raise ServiceError(f"音频超过 {minutes} 分钟上限", 422)
