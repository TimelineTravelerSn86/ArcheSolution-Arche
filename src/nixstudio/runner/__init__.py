"""nixstudio.runner: run one notebook cell, safely and with telemetry.

This file is only the module's public surface; everything is implemented elsewhere.
"""

from nixstudio.runner._meta import NAME, VERSION
from nixstudio.runner.api import RunnerApi
from nixstudio.runner.errors import (
    RunnerBusyError,
    RunnerDisabledError,
    RunnerError,
    RunnerUnavailableError,
    RunRejectedError,
)
from nixstudio.runner.events import (
    Emit,
    RunEvent,
    RunFinished,
    RunOutput,
    RunStarted,
    replay,
)
from nixstudio.runner.models import (
    CellKind,
    EvalMode,
    Execution,
    Limits,
    RunnerStatus,
    RunRequest,
)
from nixstudio.runner.properties import RunnerConfig
from nixstudio.runner.protocols import (
    HoldingRunner,
    Runner,
    RunnerProtocol,
    RunnerSettings,
    StreamingRunner,
)
from nixstudio.runner.service import RunnerService
from nixstudio.runner.simulated import Scripts, SimulatedRunner, fake_store_path, normalise
from nixstudio.runner.subprocess_runner import SubprocessRunner, clean_environment

__version__ = VERSION

__all__ = [
    "NAME",
    "CellKind",
    "Emit",
    "EvalMode",
    "Execution",
    "HoldingRunner",
    "Limits",
    "RunEvent",
    "RunFinished",
    "RunOutput",
    "RunRejectedError",
    "RunRequest",
    "RunStarted",
    "Runner",
    "RunnerApi",
    "RunnerBusyError",
    "RunnerConfig",
    "RunnerDisabledError",
    "RunnerError",
    "RunnerProtocol",
    "RunnerService",
    "RunnerSettings",
    "RunnerStatus",
    "RunnerUnavailableError",
    "Scripts",
    "SimulatedRunner",
    "StreamingRunner",
    "SubprocessRunner",
    "clean_environment",
    "fake_store_path",
    "normalise",
    "replay",
]
