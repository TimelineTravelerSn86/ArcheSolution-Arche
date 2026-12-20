"""What a cookie the module sets looks like, independent of any web framework."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class CookieSpec:
    name: str
    value: str
    max_age: int
    path: str = "/"
    secure: bool = False
    samesite: str = "lax"
    httponly: bool = True

    def set_kwargs(self) -> dict[str, Any]:
        """The arguments of Starlette's ``Response.set_cookie``."""
        return {
            "key": self.name,
            "value": self.value,
            "max_age": self.max_age,
            "path": self.path,
            "secure": self.secure,
            "httponly": self.httponly,
            "samesite": self.samesite,
        }

    def delete_kwargs(self) -> dict[str, Any]:
        """The arguments of ``Response.delete_cookie``: a cookie is removed by sending it
        again with the same name, path and flags."""
        return {
            "key": self.name,
            "path": self.path,
            "secure": self.secure,
            "httponly": self.httponly,
            "samesite": self.samesite,
        }

    def expired(self) -> CookieSpec:
        """The same cookie, emptied and already out of date."""
        return CookieSpec(self.name, "", 0, self.path, self.secure, self.samesite, self.httponly)
