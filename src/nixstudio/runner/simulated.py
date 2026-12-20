"""A runner that executes nothing. It answers from a table of prepared examples.

This is not a Nix evaluator. It exists so the notebook works with no Nix installed (CI, a public
demo) and so tests are deterministic. Anything it does not know gets a clear error saying so.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections.abc import Mapping

from arche.core.nixhash import compress_hash, nix_base32
from nixstudio.runner.events import Emit
from nixstudio.runner.models import CellKind, EvalMode, Execution, Limits, RunRequest

#: ``(kind, normalised code) -> (stdout, stderr, exit code)``
Scripts = Mapping[tuple[CellKind, str], tuple[str, str, int]]

PREPARED: Scripts = {
    (CellKind.NIX, "1 + 1"): ("2\n", "", 0),
    (CellKind.NIX, '"hello"'): ('"hello"\n', "", 0),
    (CellKind.NIX, "builtins.length [ 1 2 3 ]"): ("3\n", "", 0),
    (CellKind.NIX, "let x = 2; in x * 21"): ("42\n", "", 0),
    (CellKind.NIX, "{ a = 1; b = 2; }"): ("{ a = 1; b = 2; }\n", "", 0),
    (CellKind.NIX, "builtins.attrNames { a = 1; b = 2; }"): ('[ "a" "b" ]\n', "", 0),
    (CellKind.BASH, "echo hello"): ("hello\n", "", 0),
}


def normalise(code: str) -> str:
    """Collapse whitespace so ``1  +\\n1`` finds ``1 + 1``."""
    return " ".join(code.split())


def fake_store_path(code: str, name: str = "simulated") -> str:
    """A realistic-looking ``/nix/store/<32 chars>-<name>.drv``, stable for the same code."""
    digest = hashlib.sha256(code.encode()).digest()
    return f"/nix/store/{nix_base32(compress_hash(digest, 20))}-{name}.drv"


class SimulatedRunner:
    name = "simulated"

    def __init__(
        self, scripts: Scripts | None = None, *, delay: float = 0.0, line_delay: float = 0.0
    ) -> None:
        """``delay`` waits before answering; ``line_delay`` pauses between the lines of a
        streamed answer (to watch output arrive)."""
        self._scripts = {**PREPARED, **(scripts or {})}
        self._delay = delay
        self._line_delay = line_delay

    def available(self, kind: CellKind) -> bool:
        return True

    async def run(self, request: RunRequest, limits: Limits) -> Execution:
        return await self._go(request, limits, None)

    async def run_live(self, request: RunRequest, limits: Limits, emit: Emit) -> Execution:
        return await self._go(request, limits, emit)

    async def _go(self, request: RunRequest, limits: Limits, emit: Emit | None) -> Execution:
        started = time.perf_counter()
        command = self._command(request)
        if self._delay:
            await asyncio.sleep(min(self._delay, limits.timeout))
        elapsed = (time.perf_counter() - started) * 1000
        if self._delay > limits.timeout:
            return Execution(self.name, command, "", "", None, elapsed, timed_out=True)
        stdout, stderr, code = self._answer(request)
        stdout, stderr = stdout[: limits.max_output_bytes], stderr[: limits.max_output_bytes]
        if emit is not None:
            for stream, text in (("stdout", stdout), ("stderr", stderr)):
                for line in text.splitlines(keepends=True):
                    emit(stream, line)
                    if self._line_delay:
                        await asyncio.sleep(self._line_delay)
        elapsed = (time.perf_counter() - started) * 1000
        return Execution(self.name, command, stdout, stderr, code, elapsed)

    def _command(self, request: RunRequest) -> str:
        if request.kind is CellKind.BASH:
            return "bash -c <code>  (simulated)"
        flags = "--eval --strict" if request.mode is EvalMode.EVAL else ""
        return f"nix-instantiate {flags} --expr <code>  (simulated)".replace("  ", " ")

    def _answer(self, request: RunRequest) -> tuple[str, str, int]:
        known = self._scripts.get((request.kind, normalise(request.code)))
        if known is not None:
            return known
        if request.kind is CellKind.NIX and request.mode is EvalMode.INSTANTIATE:
            return fake_store_path(request.code) + "\n", "", 0
        return (
            "",
            "error: the simulated runner only knows a few prepared examples and cannot "
            "evaluate this. Install Nix (or set runner_mode to auto/subprocess) to run it.\n",
            1,
        )
