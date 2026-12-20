"""Replay of output recorded from real Nix (``scripts/capture_real_nix.py``).

The live tests need Nix. These do not: they parse what a real Nix printed, once, on a machine
that had it, so the evidence stays in the repository and runs in every CI job and on every
laptop. Each recorded Nix version gets its own directory.
"""

import json
from pathlib import Path

import pytest

from nixstudio.closure.serialization import parse_path_info

ROOT = Path(__file__).resolve().parents[1] / "fixtures" / "real_nix"


def recorded():
    return sorted(p for p in ROOT.glob("*/path-info.json") if p.is_file())


def entries(document):
    if isinstance(document, dict) and isinstance(document.get("info"), dict):
        store = document.get("storeDir", "/nix/store")
        items = {k if k.startswith("/") else f"{store}/{k}": v for k, v in document["info"].items()}
    elif isinstance(document, dict):
        items = document
    else:
        items = {e["path"]: e for e in document}
    return {k: v for k, v in items.items() if v}


def test_every_recorded_path_info_is_parsed_exactly():
    files = recorded()
    if not files:
        pytest.skip("nothing recorded yet: run scripts/capture_real_nix.py on a machine with Nix")
    for file in files:
        raw = file.read_text()
        expected = entries(json.loads(raw))
        closure = parse_path_info(raw)
        assert len(closure.packages) == len(expected), file
        assert sum(p.size for p in closure.packages.values()) == sum(
            i["narSize"] for i in expected.values()
        ), file
        assert not [w for w in closure.warnings if "not in the data" in w], file
