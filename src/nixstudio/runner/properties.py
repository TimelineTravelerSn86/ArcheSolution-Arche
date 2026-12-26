"""The runner's reserved settings, as descriptors (``RunnerConfig(None)`` gives the defaults).

Everything is read live except ``runner_concurrency``, which is read when the first cell runs
(a semaphore cannot be resized while in use).
"""

from __future__ import annotations

from arche.core import SettingRef, SettingsView
from arche.core.casts import (
    non_negative_float,
    non_negative_int,
    one_of,
    positive_float,
    positive_int,
    to_bool,
)


class RunnerConfig(SettingsView):
    mode = SettingRef(
        "runner_mode",
        "auto",
        one_of("auto", "simulated", "subprocess"),
        '"auto" uses real Nix when it is installed and the simulated runner otherwise; '
        '"simulated" never runs anything; "subprocess" requires real Nix.',
    )
    timeout = SettingRef(
        "runner_timeout",
        10.0,
        positive_float,
        "Seconds a cell may run unless the request says otherwise.",
    )
    max_timeout = SettingRef(
        "runner_max_timeout", 60.0, positive_float, "The most a request may ask for, in seconds."
    )
    max_code_bytes = SettingRef(
        "runner_max_code_bytes", 65_536, positive_int, "Largest cell accepted (UTF-8 bytes)."
    )
    max_output_bytes = SettingRef(
        "runner_max_output_bytes",
        262_144,
        positive_int,
        "Output kept per stream; the rest is dropped and the result is marked truncated.",
    )
    concurrency = SettingRef(
        "runner_concurrency",
        4,
        positive_int,
        "Cells running at once (read when the first cell runs).",
    )
    queue_size = SettingRef(
        "runner_queue_size",
        16,
        non_negative_int,
        "Cells allowed to wait for a free slot; beyond that callers are told to retry.",
    )
    memory_limit_mb = SettingRef(
        "runner_memory_limit_mb",
        2048,
        non_negative_int,
        "Address space one cell may use, in MiB (0 = no limit; Linux only). It caps virtual "
        "memory, not what is resident, so keep it well above what real evaluations need.",
    )
    cpu_factor = SettingRef(
        "runner_cpu_factor",
        4.0,
        non_negative_float,
        "CPU seconds a cell may use per second of its wall-clock timeout (0 = no limit; Linux "
        "only). Above 1 on purpose: Nix's garbage collector uses several threads. It is what "
        "stops a program that spins on every core from taking all of them for the timeout.",
    )
    file_limit_mb = SettingRef(
        "runner_file_limit_mb",
        64,
        non_negative_int,
        "Largest single file a cell may write, in MiB (0 = no limit; Linux only).",
    )
    nix_instantiate = SettingRef(
        "runner_nix_instantiate", "nix-instantiate", str, "The nix-instantiate executable."
    )
    nix_args = SettingRef(
        "runner_nix_args",
        "--option restrict-eval true",
        str,
        "Extra arguments for every nix-instantiate call (shell-style quoting). The default "
        "stops expressions from reading files outside the Nix search path.",
    )
    fetch_timeout = SettingRef(
        "runner_fetch_timeout",
        300.0,
        positive_float,
        "Seconds allowed to fetch a locked nixpkgs before its cell is evaluated. Only the first "
        "run on a machine downloads it; the cell's own time budget starts afterwards.",
    )
    nix_cache = SettingRef(
        "runner_nix_cache",
        "state/nix-cache",
        str,
        "Where Nix remembers what it fetched for locked cells, kept between runs.",
    )
    bash_enabled = SettingRef(
        "runner_bash_enabled",
        False,
        to_bool,
        "Run bash cells for real. Off by default: a bash cell can do anything the server "
        "user can. With this off, bash cells are only ever simulated.",
    )
    bash_binary = SettingRef("runner_bash_binary", "bash", str, "The bash executable.")
    sandbox = SettingRef(
        "runner_sandbox",
        "bubblewrap",
        one_of("bubblewrap", "none"),
        '"bubblewrap" runs bash cells in their own namespaces with a read-only view of the '
        "system and no network (Linux; the tool must be installed and permitted). If it cannot "
        'be had, bash cells do not run. "none" runs them as the server\'s own user, unconfined: '
        "only for a server whose every user is trusted.",
    )
    bwrap_binary = SettingRef("runner_bwrap_binary", "bwrap", str, "The bubblewrap executable.")
    sandbox_network = SettingRef(
        "runner_sandbox_network",
        False,
        to_bool,
        "Let sandboxed bash cells use the network. Off: they cannot reach anything, including "
        "this server's own ports.",
    )
