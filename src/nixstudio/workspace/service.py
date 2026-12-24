"""One sandboxed Nix container per user, and the cell runner that uses it."""

from __future__ import annotations

import asyncio
import hashlib
import secrets
import shutil
import time
from contextvars import ContextVar

from nixstudio.runner.models import CellKind, EvalMode, Execution
from nixstudio.workspace.properties import WorkspaceConfig

#: (owner, account kind) of the request being served; set where sign-in is resolved.
acting_user: ContextVar[tuple[str, str] | None] = ContextVar("acting_user", default=None)


class DockerSandbox:
    """Secure by default: gVisor, few capabilities, hard limits, own /nix and home volumes."""

    def __init__(self, config=None) -> None:
        self.config = config or WorkspaceConfig(None)

    def available(self) -> bool:
        return shutil.which("docker") is not None

    def exec_argv(self, owner: str) -> list[str]:
        return ["docker", "exec", "-i", "-w", "/root", self.name(owner)]

    def name(self, owner: str) -> str:
        return "nixws-" + hashlib.sha256(owner.encode()).hexdigest()[:16]

    async def _docker(self, *args: str) -> tuple[int, str]:
        p = await asyncio.create_subprocess_exec(
            "docker", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
        )
        out, _ = await p.communicate()
        return p.returncode or 0, out.decode(errors="replace").strip()

    def run_args(self, owner: str) -> list[str]:
        n = self.name(owner)
        caps = [
            a
            for c in ("CHOWN", "DAC_OVERRIDE", "FOWNER", "SETUID", "SETGID", "KILL")
            for a in ("--cap-add", c)
        ]
        nix = "experimental-features = nix-command flakes\nsandbox = false\nfilter-syscalls = false"
        return [
            "run",
            "-d",
            "--init",
            "--name",
            n,
            "--runtime",
            self.config.runtime,
            "--network",
            self.config.network,
            "--cap-drop",
            "ALL",
            *caps,
            "--security-opt",
            "no-new-privileges",
            "--memory",
            self.config.memory,
            "--cpus",
            self.config.cpus,
            "--pids-limit",
            "512",
            "-v",
            f"{n}-nix:/nix",
            "-v",
            f"{n}-home:/root",
            "-w",
            "/root",
            "-e",
            f"NIX_CONFIG={nix}",
            self.config.image,
            "sleep",
            "infinity",
        ]

    async def start(self, owner: str) -> list[str]:
        n = self.name(owner)
        code, state = await self._docker("inspect", "-f", "{{.State.Running}}", n)
        if code or state != "true":
            code, out = await self._docker(*(self.run_args(owner) if code else ["start", n]))
            if code:
                raise RuntimeError(out[-500:])
        return ["docker", "exec", "-it", "-e", "TERM=xterm-256color", n, "bash", "-l"]

    async def stop(self, owner: str) -> None:
        await self._docker("stop", "-t", "3", self.name(owner))  # files and packages persist


class WorkspaceService:
    def __init__(self, config, sandbox=None) -> None:
        self.config = config
        self.sandbox = sandbox or DockerSandbox(config)
        self.tickets: dict[str, tuple[str, float]] = {}
        self.open: dict[str, int] = {}
        self.lock = asyncio.Lock()

    def ticket(self, owner: str) -> str:
        now = time.monotonic()
        self.tickets = {k: v for k, v in self.tickets.items() if v[1] > now}
        key = secrets.token_urlsafe(32)
        self.tickets[key] = (owner, now + 30)
        return key

    def redeem(self, key: str) -> str | None:
        owner, expires = self.tickets.pop(key, ("", 0.0))
        return owner if expires > time.monotonic() else None

    async def enter(self, owner: str) -> list[str]:
        async with self.lock:
            if self.open.get(owner, 0) >= 3:
                raise RuntimeError("you already have 3 terminals open")
            if owner not in self.open and len(self.open) >= self.config.max_active:
                raise RuntimeError("the server is full, try again later")
            argv = await self.sandbox.start(owner)
            self.open[owner] = self.open.get(owner, 0) + 1
            return argv

    async def leave(self, owner: str) -> None:
        async with self.lock:
            self.open[owner] -= 1
            if not self.open[owner]:
                del self.open[owner]
                await self.sandbox.stop(owner)

    def allows(self, kind: str) -> bool:
        return kind in self.config.allow.split(",")

    def bind(self) -> CellRunner | None:
        who = acting_user.get()
        if who and self.allows(who[1]) and self.sandbox.available():
            return CellRunner(self, who[0])
        return None


async def _capped(stream, limit: int) -> tuple[str, bool]:
    kept, cut = bytearray(), False
    while chunk := await stream.read(65536):
        cut = cut or len(kept) + len(chunk) > limit
        kept += chunk[: max(0, limit - len(kept))]
    return kept.decode(errors="replace"), cut


class CellRunner:
    """A ``Runner`` that executes a notebook cell in its owner's workspace."""

    name = "workspace"

    def __init__(self, service: WorkspaceService, owner: str) -> None:
        self.service, self.owner = service, owner

    def available(self, kind) -> bool:
        return True

    async def run(self, request, limits) -> Execution:
        if request.kind is CellKind.BASH:
            command = ["bash", "-lc", request.code]
        else:
            flags = ["--eval", "--strict"] if request.mode is EvalMode.EVAL else []
            flags += ["--json"] if request.json_output and flags else []
            command = ["nix-instantiate", *flags, "-E", request.code]
        await self.service.enter(self.owner)
        process, started = None, time.monotonic()
        try:
            process = await asyncio.create_subprocess_exec(
                *self.service.sandbox.exec_argv(self.owner),
                "timeout",
                "-s",
                "KILL",
                str(limits.timeout),
                *command,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out, err = await asyncio.gather(
                _capped(process.stdout, limits.max_output_bytes),
                _capped(process.stderr, limits.max_output_bytes),
            )
            code = await process.wait()
            spent = time.monotonic() - started
            return Execution(
                self.name,
                " ".join(command[:-1]),
                out[0],
                err[0],
                code,
                spent * 1000,
                code in (137, -9) and spent >= limits.timeout,
                out[1] or err[1],
            )
        finally:
            if process and process.returncode is None:
                process.kill()
            await self.service.leave(self.owner)
