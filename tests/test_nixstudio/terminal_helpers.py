"""Shared harness for the terminal tests: one session, typed into like a person would.

``@terminal(...)`` runs an async test body against a fresh session; the body gets a ``Shell``
that is awaited with a command line and answers with the ``Turn``. Settings given to the
decorator become ``terminal_*`` settings, and by default ``nix eval`` reaches the simulated
runner taught the catalog's examples, so evaluating needs no Nix on the machine running the tests.
"""

import asyncio
from types import SimpleNamespace

from nixstudio.catalog import curated_scripts
from nixstudio.runner import RunnerConfig, RunnerService, SimulatedRunner
from nixstudio.terminal import TerminalConfig, TerminalService, Turn

OWNER = "demo"


def simulated_runner(scripts=None):
    """A runner that executes nothing: prepared answers only, so tests are deterministic."""
    config = RunnerConfig(SimpleNamespace(runner_mode="simulated"))
    adapter = SimulatedRunner(scripts if scripts is not None else curated_scripts())
    return RunnerService(config, {"simulated": adapter})


class Shell:
    """One open session, awaited with a command line."""

    def __init__(self, service: TerminalService, owner: str, session_id: str) -> None:
        self.service, self.owner, self.id = service, owner, session_id

    async def __call__(self, line: str) -> Turn:
        return await self.service.execute(self.owner, self.id, line)

    async def out(self, line: str) -> str:
        """The standard output of a line that is expected to succeed."""
        turn = await self(line)
        assert turn.exit_code == 0, f"{line!r} failed ({turn.exit_code}): {turn.stderr!r}"
        return turn.stdout

    async def err(self, line: str, code: int | None = None) -> str:
        """The standard error of a line that is expected to fail (with ``code`` if given)."""
        turn = await self(line)
        assert turn.exit_code != 0, f"{line!r} unexpectedly succeeded: {turn.stdout!r}"
        if code is not None:
            assert turn.exit_code == code, f"{line!r} exited {turn.exit_code}, not {code}"
        return turn.stderr

    async def lines(self, *lines: str) -> list[Turn]:
        return [await self(line) for line in lines]

    @property
    def machine(self):
        """The machine behind the session, for checks no command can make."""
        return self.service._sessions[self.id].machine

    @property
    def info(self):
        return self.service.get(self.owner, self.id)


def terminal(runner="simulated", hostname=None, **settings):
    """Run ``body(shell)`` on a fresh session. ``runner`` is ``"simulated"``, ``None`` (no
    runner connected) or any object with the runner's methods."""

    def decorate(body):
        def test():
            config = TerminalConfig(
                SimpleNamespace(**{f"terminal_{k}": v for k, v in settings.items()}) or None
            )
            connected = simulated_runner() if runner == "simulated" else runner
            service = TerminalService(config, runner=connected)

            async def main():
                info = service.open(OWNER, hostname=hostname)
                return await body(Shell(service, OWNER, info.id))

            return asyncio.run(main())

        test.__name__, test.__doc__ = body.__name__, body.__doc__
        return test

    return decorate
