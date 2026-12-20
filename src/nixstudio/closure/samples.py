"""Built-in sample closures, so the closure view works with no nix installed.

They are made up (the packages and sizes are plausible, the hashes are fabricated), but they are
written in the exact shape ``nix path-info --recursive --json`` prints, so they go through the
same parser as real data. Each package's hash depends on its name, size and dependencies, so
the same package in two samples has the same path, and changing a dependency changes the paths
of everything that depends on it, just as in a real store.
"""

from __future__ import annotations

import hashlib
import json

from arche.core.nixhash import compress_hash, nix_base32

# name -> (size in bytes, dependencies); the first entry of a sample is its root.
_Spec = dict[str, tuple[int, list[str]]]

_HELLO: _Spec = {
    "hello-2.12.1": (226_552, ["glibc-2.38-27"]),
    "glibc-2.38-27": (31_005_712, ["libidn2-2.3.4", "libunistring-1.1", "xgcc-13.2.0-libgcc"]),
    "libidn2-2.3.4": (345_104, ["libunistring-1.1"]),
    "libunistring-1.1": (1_817_264, []),
    "xgcc-13.2.0-libgcc": (139_208, []),
}

_HELLO_PATCHED: _Spec = {
    "hello-2.12.1": (229_880, ["glibc-2.39-5", "libseccomp-2.5.5"]),
    "glibc-2.39-5": (32_540_912, ["libidn2-2.3.4", "libunistring-1.1", "xgcc-13.2.0-libgcc"]),
    "libseccomp-2.5.5": (412_776, ["glibc-2.39-5"]),
    "libidn2-2.3.4": (345_104, ["libunistring-1.1"]),
    "libunistring-1.1": (1_817_264, []),
    "xgcc-13.2.0-libgcc": (139_208, []),
}

_PYTHON: _Spec = {
    "python3-3.12.1": (
        104_612_880,
        [
            "bash-5.2p15",
            "bzip2-1.0.8",
            "expat-2.5.0",
            "gdbm-1.23",
            "libffi-3.4.4",
            "libxcrypt-4.4.36",
            "mpdecimal-2.5.1",
            "ncurses-6.4",
            "openssl-3.0.12",
            "readline-8.2p1",
            "sqlite-3.43.2",
            "tzdata-2023c",
            "xz-5.4.4",
            "zlib-1.3",
            "glibc-2.38-27",
        ],
    ),
    "bash-5.2p15": (1_593_368, ["glibc-2.38-27", "readline-8.2p1", "ncurses-6.4"]),
    "bzip2-1.0.8": (166_328, ["glibc-2.38-27"]),
    "expat-2.5.0": (410_432, ["glibc-2.38-27"]),
    "gdbm-1.23": (366_264, ["glibc-2.38-27", "readline-8.2p1"]),
    "libffi-3.4.4": (153_200, ["glibc-2.38-27"]),
    "libxcrypt-4.4.36": (293_016, ["glibc-2.38-27"]),
    "mpdecimal-2.5.1": (312_952, ["glibc-2.38-27"]),
    "ncurses-6.4": (1_065_648, ["glibc-2.38-27"]),
    "openssl-3.0.12": (6_398_192, ["glibc-2.38-27", "zlib-1.3"]),
    "readline-8.2p1": (453_240, ["glibc-2.38-27", "ncurses-6.4"]),
    "sqlite-3.43.2": (2_106_320, ["glibc-2.38-27", "readline-8.2p1", "ncurses-6.4", "zlib-1.3"]),
    "tzdata-2023c": (864_168, []),
    "xz-5.4.4": (1_258_480, ["glibc-2.38-27"]),
    "zlib-1.3": (123_736, ["glibc-2.38-27"]),
    "glibc-2.38-27": (31_005_712, ["libidn2-2.3.4", "libunistring-1.1", "xgcc-13.2.0-libgcc"]),
    "libidn2-2.3.4": (345_104, ["libunistring-1.1"]),
    "libunistring-1.1": (1_817_264, []),
    "xgcc-13.2.0-libgcc": (139_208, []),
}

SPECS: dict[str, _Spec] = {
    "hello": _HELLO,
    "hello-patched": _HELLO_PATCHED,
    "python": _PYTHON,
}

DESCRIPTIONS = {
    "hello": "GNU Hello and the C library it needs",
    "hello-patched": "the same, built against a newer glibc with an extra library",
    "python": "a Python 3.12 interpreter and its libraries (many shared dependencies)",
}

_SELF_REFERENCING = ("glibc", "hello")


def sample_names() -> tuple[str, ...]:
    return tuple(SPECS)


def hash_of(sample: str, name: str, memo: dict[str, str] | None = None) -> str:
    """The fabricated hash of ``name`` in ``sample``: its content and its dependencies' hashes."""
    spec = SPECS[sample]
    memo = {} if memo is None else memo
    if name not in memo:
        size, deps = spec[name]
        material = f"{name}\0{size}\0" + ",".join(hash_of(sample, d, memo) for d in sorted(deps))
        memo[name] = nix_base32(compress_hash(hashlib.sha256(material.encode()).digest(), 20))
    return memo[name]


def sample_path(sample: str, name: str, memo: dict[str, str] | None = None) -> str:
    return f"/nix/store/{hash_of(sample, name, memo)}-{name}"


def sample_json(sample: str) -> str:
    """The sample as ``nix path-info --recursive --json`` prints it (Nix 2.19+: an object keyed
    by store path)."""
    spec = SPECS[sample]
    memo: dict[str, str] = {}
    root = next(iter(spec))
    document: dict[str, object] = {}
    for name, (size, deps) in spec.items():
        refs = [sample_path(sample, d, memo) for d in deps]
        if name.split("-", 1)[0] in _SELF_REFERENCING:
            refs.append(sample_path(sample, name, memo))  # real glibc and hello refer to themselves
        document[sample_path(sample, name, memo)] = {
            "ca": None,
            "deriver": sample_path(sample, name, memo) + ".drv",
            "narHash": "sha256-" + hashlib.sha256(name.encode()).hexdigest()[:43],
            "narSize": size,
            "references": sorted(refs),
            "registrationTime": 1_700_000_000,
            "signatures": ["cache.nixos.org-1:" + hashlib.sha256(name.encode()).hexdigest()[:20]],
            "ultimate": name == root,
            "valid": True,
        }
    return json.dumps(document, indent=1)
