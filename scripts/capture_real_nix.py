#!/usr/bin/env python3
"""Record real Nix output as test fixtures.

    python scripts/capture_real_nix.py

Run it on a machine that has Nix. It writes ``tests/fixtures/real_nix/nix-<version>/`` with
what this Nix prints for the closure of its own binary (``nix path-info --json -r``) and for
two derivations that differ in one variable (``nix derivation show``). Commit the result:
``tests/real_nix/test_recorded_fixtures.py`` then checks Nix Studio against it everywhere,
with no Nix installed, and a newer Nix gets a directory of its own.
"""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

NIX = ["nix", "--extra-experimental-features", "nix-command flakes"]


def out(*command):
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout


def main() -> int:
    if shutil.which("nix") is None:
        print("no nix on the PATH", file=sys.stderr)
        return 1
    version = re.search(r"\d+\.\d+(\.\d+)?", out("nix", "--version")).group(0)
    target = (
        Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "real_nix" / f"nix-{version}"
    )
    target.mkdir(parents=True, exist_ok=True)
    parts = os.path.realpath(shutil.which("nix")).split(os.sep)
    if parts[1:3] != ["nix", "store"]:
        print("nix is not in the Nix store; cannot record its closure", file=sys.stderr)
        return 1
    store_path = os.sep.join(parts[:4])
    (target / "version.txt").write_text(out("nix", "--version"))
    (target / "path-info.json").write_text(
        out(*NIX, "path-info", "--json", "--recursive", "--closure-size", store_path)
    )
    for label, marker in (("a", "first-value"), ("b", "second-value")):
        expression = (
            'derivation { name = "arche-validation"; system = builtins.currentSystem; '
            f'builder = "/bin/sh"; args = [ "-c" "echo > $out" ]; MARKER = "{marker}"; }}'
        )
        drv = out("nix-instantiate", "--expr", expression).strip()
        (target / f"derivation-{label}.json").write_text(out(*NIX, "derivation", "show", drv))
    print(f"recorded {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
