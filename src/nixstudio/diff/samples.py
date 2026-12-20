"""Built-in sample derivations, so the diff view works with no nix installed.

Made up (the names are real packages, the hashes and most fields are fabricated) but written in
the exact shape ``nix derivation show --recursive`` prints, so they go through the same parser as
real data. ``hello`` and ``hello-patched`` differ the way a security-patched rebuild does: a newer
glibc, a patch, hardened compiler flags and one extra library, which makes every derivation above
glibc a rebuild.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any

from arche.core.nixhash import compress_hash, nix_base32

DESCRIPTIONS = {
    "hello": "GNU Hello built from the standard recipe",
    "hello-patched": "the same, security-patched: newer glibc, a patch, hardened flags, libseccomp",
}


def sample_names() -> tuple[str, ...]:
    return tuple(DESCRIPTIONS)


def _hash(*parts: str) -> str:
    material = "\0".join(parts).encode()
    return nix_base32(compress_hash(hashlib.sha256(material).digest(), 20))


def _source(name: str) -> str:
    """A source file copied into the store (its hash depends on its name only)."""
    return f"/nix/store/{_hash('src', name)}-{name}"


class _Store:
    def __init__(self) -> None:
        self.docs: dict[str, dict[str, Any]] = {}
        self.drv: dict[str, str] = {}
        self.out: dict[str, str] = {}
        self.builder = ""

    def add(
        self,
        name: str,
        *,
        env: Mapping[str, str] | None = None,
        inputs: Mapping[str, Sequence[str]] | None = None,
        srcs: Sequence[str] = (),
        outputs: Sequence[str] = ("out",),
    ) -> str:
        wanted = {self.drv[dep]: list(outs) for dep, outs in (inputs or {}).items()}
        shape = json.dumps([name, dict(env or {}), wanted, list(srcs)], sort_keys=True)
        paths = {
            o: f"/nix/store/{_hash('out', o, shape)}-{name}" + ("" if o == "out" else f"-{o}")
            for o in outputs
        }
        full_env = {"name": name, "outputs": " ".join(outputs), **paths, **(env or {})}
        digest = _hash(
            "drv", json.dumps(full_env, sort_keys=True), json.dumps(wanted, sort_keys=True)
        )
        path = f"/nix/store/{digest}-{name}.drv"
        self.docs[path] = {
            "args": ["-e", _source("default-builder.sh")],
            "builder": self.builder or "/nix/store/bootstrap/bash",
            "env": full_env,
            "inputDrvs": wanted,
            "inputSrcs": list(srcs),
            "outputs": {o: {"path": p} for o, p in paths.items()},
            "system": "x86_64-linux",
        }
        self.drv[name] = path
        self.out[name] = paths["out"]
        return path


def derivation_json(sample: str) -> str:
    """The sample as ``nix derivation show --recursive`` prints it."""
    patched = sample == "hello-patched"
    glibc = "glibc-2.39-5" if patched else "glibc-2.38-27"
    store = _Store()
    store.add(
        "bash-5.2p15",
        env={"pname": "bash", "version": "5.2p15", "src": _source("bash-5.2p15.tar.gz")},
        srcs=[_source("bash-5.2p15.tar.gz")],
    )
    store.builder = store.out["bash-5.2p15"] + "/bin/bash"
    store.add(
        "hello-2.12.1.tar.gz",
        env={
            "urls": "mirror://gnu/hello/hello-2.12.1.tar.gz",
            "outputHash": "sha256-jZkUKv2SV28wsM18tCqNxoCZmLxdYH2Idh9RLibH2yA=",
            "outputHashMode": "flat",
        },
    )
    glibc_env = {
        "pname": "glibc",
        "version": glibc.removeprefix("glibc-"),
        "src": _source(f"{glibc}.tar.xz"),
        "configureFlags": "--enable-kernel=4.19 --disable-werror",
        "NIX_CFLAGS_COMPILE": "-O2",
        "patches": _source("glibc-CVE-2024-2961.patch") if patched else "",
    }
    store.add(
        glibc,
        env=glibc_env,
        inputs={"bash-5.2p15": ["out"]},
        srcs=[
            _source(f"{glibc}.tar.xz"),
            *([_source("glibc-CVE-2024-2961.patch")] if patched else []),
        ],
        outputs=("out", "dev"),
    )
    store.add(
        "gcc-wrapper-13.2.0",
        env={"pname": "gcc-wrapper", "version": "13.2.0"},
        inputs={glibc: ["out"], "bash-5.2p15": ["out"]},
    )
    store.add(
        "stdenv-linux",
        env={"pname": "stdenv-linux"},
        inputs={"bash-5.2p15": ["out"], "gcc-wrapper-13.2.0": ["out"]},
    )
    hello_inputs = {
        "bash-5.2p15": ["out"],
        "gcc-wrapper-13.2.0": ["out"],
        glibc: ["out", "dev"],
        "hello-2.12.1.tar.gz": ["out"],
        "stdenv-linux": ["out"],
    }
    hello_srcs: list[str] = []
    if patched:
        store.add(
            "libseccomp-2.5.5",
            env={"pname": "libseccomp", "version": "2.5.5"},
            inputs={glibc: ["out"], "bash-5.2p15": ["out"]},
        )
        hello_inputs["libseccomp-2.5.5"] = ["out"]
        hello_srcs.append(_source("hello-fix-format-string.patch"))
    store.add(
        "hello-2.12.1",
        env={
            "pname": "hello",
            "version": "2.12.1",
            "src": store.out["hello-2.12.1.tar.gz"],
            "CFLAGS": "-O2 -fstack-protector-strong -D_FORTIFY_SOURCE=2" if patched else "-O2",
            "configureFlags": "--enable-hardening" if patched else "",
            "patches": hello_srcs[0] if patched else "",
            "doCheck": "1",
            "stdenv": store.out["stdenv-linux"],
        },
        inputs=hello_inputs,
        srcs=hello_srcs,
    )
    return json.dumps(store.docs, indent=1)
