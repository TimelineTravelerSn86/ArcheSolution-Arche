"""Log file naming strategies, including Nix-store-style hashes."""

from __future__ import annotations

import glob
import hashlib
import os
import time
import uuid

from arche.core.nixhash import compress_hash, nix_base32

__all__ = ["HashedNameStrategy", "PlainNameStrategy", "compress_hash", "nix_base32"]


class PlainNameStrategy:
    """``app.log``, rotated as ``app.log.1``, ``app.log.2`` ..."""

    def filename(self, base: str) -> str:
        return base

    def pattern(self, base: str) -> str:
        return glob.escape(base) + "*"


class HashedNameStrategy:
    """``<32-char nix-style hash>app.log``: unique per process start, so runs never collide.

    The hash covers the base name, pid, start time and a random UUID (or an explicit
    ``salt``, which makes the name reproducible).
    """

    HASH_LENGTH = 32

    def __init__(self, salt: bytes | None = None) -> None:
        self._salt = (
            salt
            if salt is not None
            else b"|".join(
                [str(os.getpid()).encode(), str(time.time_ns()).encode(), uuid.uuid4().bytes]
            )
        )

    def filename(self, base: str) -> str:
        digest = hashlib.sha256(self._salt + b"\0" + base.encode()).digest()
        return nix_base32(compress_hash(digest, 20)) + base

    def pattern(self, base: str) -> str:
        return "?" * self.HASH_LENGTH + glob.escape(base) + "*"
