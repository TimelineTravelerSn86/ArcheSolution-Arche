"""The Engine: the one object that knows what the system is made of.

It is a composition root, not a global. You build one, ``use()`` extensions on it, and it
reserves their settings, works out an order from their declared dependencies, connects them,
and starts and stops them in that order::

    engine = Engine()
    engine.use(SettingsApi()).use(LogApi()).use(PoolApi()).use(RedisApi())
    async with engine:                      # wire + start ... stop in reverse
        redis = engine.get(RedisProtocol)

Nothing in here imports a web framework or any concrete extension. Hosts plug in through a
thin adapter (``engine.lifespan`` is all FastAPI/Starlette need).

Three choices are made when the engine is built, and each has a safe default:

* ``contracts``: whether a service that does not have the shape of its protocol is ignored
  (``"off"``), logged and kept in ``engine.violations`` (``"warn"``, the default) or refused
  while wiring (``"enforce"``).
* ``startup``: ``"sequential"`` (the default) starts one extension at a time in plan order;
  ``"concurrent"`` starts each *wave* of the plan together, since the extensions of one wave
  do not need each other, and stops them the same way in reverse.
* the three ``*_timeout`` values, which bound every hook.

Four guarantees hold whatever order the calls arrive in (``tests/test_engine/
test_engine_lifecycle_guarantees.py``):

* ``start`` and ``stop`` never interleave: a ``stop`` during a ``start`` waits, then stops
  what was started, and a second caller of either waits for the first;
* a start that fails or is cancelled stops what it had started, consumers first;
* a stop that has begun runs to its end even if its caller is cancelled (every hook is
  bounded by ``stop_timeout``), so nothing is left half open;
* ``start`` and ``stop`` called from inside one of this engine's own hooks are refused
  rather than left waiting for themselves.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import threading
import time
from collections.abc import Callable, Coroutine, Iterator, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, AbstractContextManager
from contextvars import ContextVar
from typing import Any, Literal, Self

from arche.core import DeferredLogger, Health, LogTarget, Status, worst
from arche.core.contracts import conformance
from arche.engine.analysis import critical_path, propagate, serial_time
from arche.engine.errors import (
    ContractViolationError,
    DuplicateExtensionError,
    EngineError,
    EngineStateError,
    LifecycleError,
)
from arche.engine.models import (
    ContractIssue,
    EngineState,
    EventKind,
    ExtensionInfo,
    ExtensionState,
    HealthReport,
    LifecycleEvent,
    Node,
    Plan,
    StartupProfile,
)
from arche.engine.protocols import ExtensionProtocol, LifecycleListener, SectionSink
from arche.engine.registry import Registry
from arche.engine.resolver import resolve


class _Record:
    __slots__ = ("bind", "ext", "name", "state")

    def __init__(self, name: str, ext: ExtensionProtocol, bind: Mapping[type, str]) -> None:
        self.name = name
        self.ext = ext
        self.bind = dict(bind)
        self.state = ExtensionState.REGISTERED


class _HookScope:
    """Marks "a lifecycle hook of ``engine`` is running here". It is switched off when the
    hook returns, so a task the hook spawned may later stop the engine."""

    __slots__ = ("active", "engine", "parent")

    def __init__(self, engine: Engine, parent: _HookScope | None) -> None:
        self.active = True
        self.engine = engine
        self.parent = parent


_HOOK: ContextVar[_HookScope | None] = ContextVar("arche_engine_hook", default=None)


async def _run_to_completion[T](work: Coroutine[Any, Any, T]) -> T:
    """Await ``work`` to its end even if the caller is cancelled meanwhile, and only then
    honour the cancellation. For releasing resources: a half-done shutdown is worse than a
    late one."""
    task = asyncio.ensure_future(work)
    cancelled = False
    while True:
        try:
            result = await asyncio.shield(task)
            break
        except asyncio.CancelledError:
            if task.cancelled():
                raise
            cancelled = True
    if cancelled:
        raise asyncio.CancelledError
    return result


def _offers(ext: ExtensionProtocol) -> tuple[type, ...]:
    offers = getattr(ext, "offers", None)
    return tuple(offers()) if callable(offers) else tuple(ext.spec.provides)


class _Lifespan(AbstractAsyncContextManager[None]):
    """What ``FastAPI(lifespan=engine.lifespan)`` calls. Yields ``None`` on purpose: Starlette
    treats a non-``None`` value as request state and expects a mapping."""

    def __init__(self, engine: Engine, app: object | None) -> None:
        self._engine = engine
        self._app = app

    async def __aenter__(self) -> None:
        await self._engine.start()
        state = getattr(self._app, "state", None)
        if state is not None:
            state.arche = self._engine  # reachable as request.app.state.arche
        return None

    async def __aexit__(self, *exc_info: object) -> None:
        await self._engine.stop()


class Engine:
    def __init__(
        self,
        *,
        start_timeout: float = 30.0,
        stop_timeout: float = 10.0,
        health_timeout: float = 5.0,
        log_protocol: type | None = None,
        logger: LogTarget | None = None,
        contracts: Literal["off", "warn", "enforce"] = "warn",
        startup: Literal["sequential", "concurrent"] = "sequential",
    ) -> None:
        """``*_timeout`` bound each extension's hook (0 = no limit). ``log_protocol`` is the
        protocol under which a logger is registered; when one is found the engine logs through
        it (``arche.engine``). ``contracts`` and ``startup`` are described in the module
        docstring."""
        if contracts not in ("off", "warn", "enforce"):
            raise ValueError(f"contracts must be 'off', 'warn' or 'enforce', not {contracts!r}")
        if startup not in ("sequential", "concurrent"):
            raise ValueError(f"startup must be 'sequential' or 'concurrent', not {startup!r}")
        self._contracts = contracts
        self._startup = startup
        self._issues: list[ContractIssue] = []
        self._durations: dict[str, float] = {}
        self._start_wall: float | None = None
        self._lock = threading.RLock()
        self._guard: tuple[asyncio.AbstractEventLoop, asyncio.Lock] | None = None
        self._start_timeout = start_timeout
        self._stop_timeout = stop_timeout
        self._health_timeout = health_timeout
        self._log_protocol = log_protocol
        self._log = DeferredLogger()
        if logger is not None:
            self._log.attach(logger)
        self._records: dict[str, _Record] = {}
        self._registry = Registry()
        self._state = EngineState.NEW
        self._plan: Plan | None = None
        self._started: list[str] = []
        self._listeners: tuple[LifecycleListener, ...] = ()

    # -- registration ---------------------------------------------------------------
    def use(
        self,
        extension: ExtensionProtocol,
        *,
        name: str | None = None,
        bind: Mapping[type, str] | None = None,
    ) -> Self:
        """Register an extension. ``name`` (default: its own ``name`` attribute, else its
        module name) identifies it, so two extensions of one kind can coexist. ``bind`` says
        which named extension supplies a protocol when several provide it."""
        if not isinstance(extension, ExtensionProtocol):
            raise TypeError(f"{extension!r} is not an extension (needs spec, provided, connect)")
        with self._lock:
            if self._state is not EngineState.NEW:
                raise EngineStateError("extensions can only be added before the engine is wired")
            label = name or getattr(extension, "name", None) or extension.spec.name
            if label in self._records:
                raise DuplicateExtensionError(label)
            for other in self._records.values():
                if other.ext is extension:
                    raise DuplicateExtensionError(label, registered_as=other.name)
            self._records[label] = _Record(label, extension, bind or {})
        return self

    # -- introspection --------------------------------------------------------------
    @property
    def state(self) -> EngineState:
        return self._state

    @property
    def names(self) -> tuple[str, ...]:
        """Extension names in registration order."""
        with self._lock:
            return tuple(self._records)

    @property
    def plan(self) -> Plan | None:
        """The wiring plan, once ``wire()`` has run."""
        return self._plan

    @property
    def registry(self) -> Registry:
        return self._registry

    @property
    def startup(self) -> str:
        """``"sequential"`` or ``"concurrent"`` (see the module docstring)."""
        return self._startup

    @startup.setter
    def startup(self, mode: str) -> None:
        if mode not in ("sequential", "concurrent"):
            raise ValueError(f"startup must be 'sequential' or 'concurrent', not {mode!r}")
        with self._lock:
            if self._state is not EngineState.NEW:
                raise EngineStateError("startup can only be changed before the engine is wired")
        self._startup = "concurrent" if mode == "concurrent" else "sequential"

    def reorder(self, names: Sequence[str]) -> None:
        """Change the registration order (before wiring). The start order is computed, so this
        may only change ties between extensions that do not depend on each other; tests use it
        to prove that (``arche.testing.shake``)."""
        with self._lock:
            if self._state is not EngineState.NEW:
                raise EngineStateError(
                    "registration order can only change before the engine is wired"
                )
            if sorted(names) != sorted(self._records):
                raise ValueError("reorder needs exactly the registered extensions, each once")
            self._records = {name: self._records[name] for name in names}

    @property
    def violations(self) -> tuple[ContractIssue, ...]:
        """Services found, while wiring, not to honour their protocol (empty when ``contracts``
        is ``"off"`` or ``"enforce"``: the first never looks, the second refuses to wire)."""
        return tuple(self._issues)

    def startup_profile(self) -> StartupProfile | None:
        """Where start-up time went, once ``start()`` has succeeded (``None`` before)."""
        if self._start_wall is None or self._plan is None:
            return None
        durations = dict(self._durations)
        chain, critical = critical_path(self._plan, durations)
        return StartupProfile(
            self._start_wall,
            serial_time(durations, self._plan.order),
            durations,
            chain,
            critical,
        )

    def extension(self, name: str) -> ExtensionProtocol:
        with self._lock:
            try:
                return self._records[name].ext
            except KeyError:
                raise KeyError(f"no extension named {name!r}") from None

    def describe(self) -> tuple[ExtensionInfo, ...]:
        """One row per extension: what it provides and needs, and where it is in its life."""

        def labels(protocols: tuple[type, ...]) -> tuple[str, ...]:
            return tuple(getattr(p, "__qualname__", repr(p)) for p in protocols)

        with self._lock:
            return tuple(
                ExtensionInfo(
                    rec.name,
                    rec.ext.spec.name,
                    rec.ext.spec.version,
                    rec.state,
                    labels(_offers(rec.ext)),
                    labels(rec.ext.spec.requires),
                    labels(rec.ext.spec.optional),
                )
                for rec in self._records.values()
            )

    def subscribe(self, listener: LifecycleListener) -> Callable[[], None]:
        """Call ``listener(event)`` for every wiring, start and stop step. Returns unsubscribe."""
        with self._lock:
            self._listeners = (*self._listeners, listener)

        def unsubscribe() -> None:
            with self._lock:
                self._listeners = tuple(x for x in self._listeners if x is not listener)

        return unsubscribe

    # -- services -------------------------------------------------------------------
    def get[T](self, protocol: type[T], name: str | None = None) -> T:
        """The service for ``protocol`` (by extension ``name`` if several offer it)."""
        self._require_wired()
        return self._registry.get(protocol, name)

    def get_optional[T](self, protocol: type[T], name: str | None = None) -> T | None:
        self._require_wired()
        return self._registry.get_optional(protocol, name)

    def override(
        self, protocol: type, instance: object, name: str | None = None
    ) -> AbstractContextManager[None]:
        """Answer ``get(protocol)`` with ``instance`` inside a ``with`` block (see Registry)."""
        return self._registry.override(protocol, instance, name)

    def _require_wired(self) -> None:
        if self._state is EngineState.NEW:
            raise EngineStateError("services exist only after wire() or start()")

    # -- wiring ---------------------------------------------------------------------
    def wire(self) -> Plan:
        """Reserve settings, resolve dependencies and connect every extension. Idempotent.

        ``start()`` does this for you; call it directly when you only want the services (no
        lifecycle), e.g. in a script or a test.
        """
        with self._lock:
            if self._plan is not None:
                return self._plan
            if self._state is not EngineState.NEW:
                raise EngineStateError(f"cannot wire an engine that is {self._state}")
            try:
                self._plan = self._wire()
            except Exception:
                self._state = EngineState.FAILED
                raise
            self._state = EngineState.WIRED
            return self._plan

    def _wire(self) -> Plan:
        records = list(self._records.values())

        sections = [pair for rec in records for pair in getattr(rec.ext, "sections", ())]
        if sections:
            for rec in records:
                if isinstance(rec.ext, SectionSink):
                    rec.ext.add_sections(sections)

        nodes = [
            Node(
                rec.name,
                provides=_offers(rec.ext),
                requires=rec.ext.spec.requires,
                optional=rec.ext.spec.optional,
                bind=rec.bind,
                deferred=getattr(rec.ext.spec, "deferred", ()),
            )
            for rec in records
        ]
        plan = resolve(nodes)
        late = set(plan.late)

        for name in plan.order:
            rec = self._records[name]
            deps: dict[type, object] = {
                edge.protocol: self._registry.get(edge.protocol, edge.provider)
                for edge in plan.edges
                if edge.consumer == name and edge not in late
            }
            try:
                rec.ext.connect(deps)
                published = rec.ext.provided()
            except Exception as exc:
                rec.state = ExtensionState.FAILED
                raise LifecycleError("wire", [(name, exc)]) from exc
            promised = [p for p in _offers(rec.ext) if p not in published]
            if promised:
                names = ", ".join(getattr(p, "__qualname__", repr(p)) for p in promised)
                raise EngineError(f"{name!r} says it provides {names} but provided() omits it")
            for protocol, instance in published.items():
                self._verify(name, protocol, instance)
                self._registry.add(name, protocol, instance)
            rec.state = ExtensionState.WIRED
            self._emit(EventKind.WIRED, name)

        for edge in plan.late:
            self._log.debug("late connection", consumer=edge.consumer, provider=edge.provider)
            try:
                self._records[edge.consumer].ext.connect(
                    {edge.protocol: self._registry.get(edge.protocol, edge.provider)}
                )
            except Exception as exc:
                raise LifecycleError("wire", [(edge.consumer, exc)]) from exc

        self._attach_engine_logger()
        self._log.info("engine wired", order=list(plan.order), late=len(plan.late))
        return plan

    def _verify(self, name: str, protocol: type, instance: object) -> None:
        """Check that ``instance`` has the shape of ``protocol`` (principles P1 and P7)."""
        if self._contracts == "off":
            return
        violations = conformance(protocol, instance)
        if not violations:
            return
        if self._contracts == "enforce":
            self._records[name].state = ExtensionState.FAILED
            raise ContractViolationError(name, protocol, violations)
        self._issues.append(ContractIssue(name, protocol, violations))
        self._log.warning(
            "service does not honour its contract",
            extension=name,
            protocol=getattr(protocol, "__qualname__", repr(protocol)),
            problems=[str(v) for v in violations],
        )

    def _attach_engine_logger(self) -> None:
        if self._log_protocol is None:
            return
        service = self._registry.get_optional(self._log_protocol)
        child = getattr(service, "child", None)
        if callable(child):
            self._log.attach(child("engine"))

    # -- lifecycle ------------------------------------------------------------------
    def _groups(self, plan: Plan) -> list[tuple[str, ...]]:
        """What starts together: one extension at a time, or one wave at a time."""
        if self._startup == "concurrent" and plan.waves:
            return [tuple(wave) for wave in plan.waves]
        return [(name,) for name in plan.order]

    def _lifecycle_lock(self) -> asyncio.Lock:
        """Serialises ``start`` and ``stop``. An asyncio lock belongs to the loop that uses it,
        so there is one per event loop."""
        loop = asyncio.get_running_loop()
        with self._lock:
            if self._guard is None or self._guard[0] is not loop:
                self._guard = (loop, asyncio.Lock())
            return self._guard[1]

    def _refuse_reentry(self, action: str) -> None:
        scope = _HOOK.get()
        while scope is not None:
            if scope.active and scope.engine is self:
                raise EngineStateError(
                    f"{action}() was called from inside one of this engine's own lifecycle "
                    "hooks, which would wait for itself"
                )
            scope = scope.parent

    @contextlib.contextmanager
    def _inside_hook(self) -> Iterator[None]:
        scope = _HookScope(self, _HOOK.get())
        token = _HOOK.set(scope)
        try:
            yield
        finally:
            scope.active = False
            _HOOK.reset(token)

    async def start(self) -> None:
        """Wire (if needed), then start extensions providers-first. If one fails, the ones
        already started are stopped again and ``LifecycleError`` is raised. Calling it on a
        started engine does nothing."""
        self._refuse_reentry("start")
        async with self._lifecycle_lock():
            await self._start()

    async def _start(self) -> None:
        with self._lock:
            if self._state is EngineState.STARTED:
                return
            if self._state not in (EngineState.NEW, EngineState.WIRED):
                raise EngineStateError(
                    f"cannot start an engine that is {self._state}; build a new Engine"
                )
        plan = self.wire()
        self._state = EngineState.STARTING
        self._log.info("engine starting", extensions=list(plan.order), startup=self._startup)
        began = time.perf_counter()
        for group in self._groups(plan):
            await self._start_group(group)
        self._start_wall = time.perf_counter() - began
        self._state = EngineState.STARTED
        self._log.info("engine started", seconds=round(self._start_wall, 6))

    async def _start_group(self, group: tuple[str, ...]) -> None:
        """Start ``group`` (extensions that do not need each other) and settle the outcome.

        Every member of a group is allowed to finish before the outcome is judged, so the
        members that did start can be stopped again in an orderly way if another one failed.
        """
        if len(group) == 1:
            try:
                outcomes = [await self._attempt(group[0], "start", self._start_timeout)]
            except asyncio.CancelledError:
                await _run_to_completion(self._abort_start(group))
                raise
        else:
            tasks = [
                asyncio.ensure_future(self._attempt(name, "start", self._start_timeout))
                for name in group
            ]
            try:
                outcomes = list(await asyncio.gather(*tasks))
            except asyncio.CancelledError:
                await _run_to_completion(self._abort_start(group, tasks))
                raise
        failed = self._settle_start(group, outcomes)
        if failed:
            await _run_to_completion(self._abort_start())
            raise LifecycleError("start", failed)

    async def _abort_start(
        self,
        group: tuple[str, ...] = (),
        tasks: Sequence[asyncio.Task[tuple[str, float, BaseException | None]]] = (),
    ) -> None:
        """Undo a start that will not finish: settle the interrupted ``group``, then stop
        everything that did start."""
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        done = [t.result() for t in tasks if not t.cancelled() and t.exception() is None]
        if done:
            self._settle_start(group, done)
        for name in group:
            if self._records[name].state is not ExtensionState.STARTED:
                self._records[name].state = ExtensionState.FAILED
        await self._stop_started()
        self._state = EngineState.FAILED

    def _settle_start(
        self,
        group: tuple[str, ...],
        outcomes: list[tuple[str, float, BaseException | None]],
    ) -> list[tuple[str, BaseException]]:
        """Record what happened to each member of ``group``; return the failures."""
        by_name = {name: (seconds, error) for name, seconds, error in outcomes}
        failed: list[tuple[str, BaseException]] = []
        started: list[str] = []
        for name in group:  # plan order, so the later stop order is reproducible
            if name not in by_name:
                continue
            seconds, error = by_name[name]
            rec = self._records[name]
            self._durations[name] = seconds
            if error is None:
                rec.state = ExtensionState.STARTED
                started.append(name)
                self._started.append(name)
                self._emit(EventKind.STARTED, name, duration=seconds)
            else:
                rec.state = ExtensionState.FAILED
                failed.append((name, error))
                self._emit(EventKind.FAILED, name, error, duration=seconds)
                self._log.error("extension failed to start", extension=name, error=repr(error))
        return failed

    async def _attempt(
        self, name: str, hook: str, timeout: float
    ) -> tuple[str, float, BaseException | None]:
        """Run one hook of one extension. A failure is returned, not raised, so that a group
        of hooks running together can all be accounted for; cancellation still propagates."""
        rec = self._records[name]
        self._emit(EventKind.STARTING if hook == "start" else EventKind.STOPPING, name)
        began = time.perf_counter()
        try:
            with self._inside_hook():
                await self._call(rec, hook, timeout)
        except asyncio.CancelledError as exc:
            task = asyncio.current_task()
            if task is None or task.cancelling():
                raise  # the caller cancelled us
            return name, time.perf_counter() - began, exc  # the hook cancelled itself
        except Exception as exc:
            return name, time.perf_counter() - began, exc
        return name, time.perf_counter() - began, None

    async def stop(self) -> None:
        """Stop extensions consumers-first. Every one is attempted; failures are collected and
        raised together afterwards. Stop hooks therefore must cope with never having started
        (an engine that was only ``wire()``d still releases what it lazily built).

        A stop called during a start waits for the start to finish; to abandon a start, cancel
        its task instead. Once begun, a stop is completed even if this call is cancelled."""
        self._refuse_reentry("stop")
        errors = await _run_to_completion(self._stop())
        if errors:
            raise LifecycleError("stop", errors)

    async def _stop(self) -> list[tuple[str, BaseException]]:
        async with self._lifecycle_lock():
            with self._lock:
                if self._state is EngineState.STOPPED:
                    return []
                if self._state is EngineState.NEW:
                    self._state = EngineState.STOPPED
                    return []
                if self._state is EngineState.WIRED and self._plan is not None:
                    # wired but never started (script-style use): lazily built resources such
                    # as the pool's threads may still exist, so every stop hook gets its turn
                    self._started = list(self._plan.order)
            self._state = EngineState.STOPPING
            self._log.info("engine stopping")
            errors = await self._stop_started()
            self._state = EngineState.STOPPED
            self._log.info("engine stopped", errors=len(errors))
            return errors

    async def _stop_started(self) -> list[tuple[str, BaseException]]:
        """Stop what was started, last group first. Within a group the stops run together;
        whatever fails, every extension gets its turn."""
        errors: list[tuple[str, BaseException]] = []
        for group in self._stop_groups():
            outcomes = await asyncio.gather(
                *(self._attempt(name, "stop", self._stop_timeout) for name in reversed(group))
            )
            for name, seconds, error in outcomes:
                rec = self._records[name]
                if error is None:
                    rec.state = ExtensionState.STOPPED
                    self._emit(EventKind.STOPPED, name, duration=seconds)
                else:
                    rec.state = ExtensionState.FAILED
                    errors.append((name, error))
                    self._emit(EventKind.FAILED, name, error, duration=seconds)
                    self._log.error("extension failed to stop", extension=name, error=repr(error))
        self._started.clear()
        return errors

    def _stop_groups(self) -> list[tuple[str, ...]]:
        """What stops together, consumers first. Sequentially: the reverse of the start order.
        Concurrently: the reverse of the *full* layering, so a consumer still stops before every
        provider it was connected to, including those it only used after start-up."""
        started = set(self._started)
        if self._startup == "concurrent" and self._plan is not None:
            layers = self._plan.full_waves or self._plan.waves
            groups = [tuple(n for n in wave if n in started) for wave in reversed(layers)]
            return [g for g in groups if g]
        return [(name,) for name in reversed(self._started)]

    async def _call(self, rec: _Record, hook: str, timeout: float) -> Any:
        """Run one lifecycle hook, awaiting it if it is async, within ``timeout`` seconds."""
        function = getattr(rec.ext, hook, None)
        if not callable(function):
            return None
        result = function()
        if not inspect.isawaitable(result):
            return result
        if timeout <= 0:
            return await result
        deadline = asyncio.timeout(timeout)
        try:
            async with deadline:
                return await result
        except TimeoutError:
            if deadline.expired():
                raise TimeoutError(
                    f"{rec.name!r} did not finish {hook} within {timeout:g}s"
                ) from None
            raise

    async def health(self) -> HealthReport:
        """Ask every started extension how it is doing (concurrently, each time-limited).

        ``status`` is the worst one reported. ``impact`` adds what that cannot show: which
        extensions work but depend on one that does not (see ``arche.engine.analysis``).
        """
        names = list(self._started)

        async def check(name: str) -> Health:
            rec = self._records[name]
            try:
                result = await self._call(rec, "health", self._health_timeout)
            except Exception as exc:
                return Health.down(f"health check failed: {exc!r}")
            return result if isinstance(result, Health) else Health.ok()

        results = await asyncio.gather(*(check(name) for name in names))
        components = dict(zip(names, results, strict=True))
        status = worst(health.status for health in components.values())
        if self._state is not EngineState.STARTED:
            status = Status.DOWN
        impact = propagate(self._plan, components) if self._plan is not None else {}
        return HealthReport(status, self._state, components, impact)

    def lifespan(self, app: object | None = None) -> AbstractAsyncContextManager[None]:
        """An ASGI lifespan, for ``FastAPI(lifespan=engine.lifespan)``. Also sets
        ``app.state.arche`` so handlers can reach the engine."""
        return _Lifespan(self, app)

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.stop()

    # -- events ---------------------------------------------------------------------
    def _emit(
        self,
        kind: EventKind,
        extension: str | None,
        error: BaseException | None = None,
        *,
        duration: float | None = None,
    ) -> None:
        event = LifecycleEvent(kind, extension, time.time(), error, duration)
        for listener in self._listeners:
            try:
                listener(event)
            except Exception as exc:  # a listener must never break the engine
                self._log.error("engine listener failed", error=repr(exc))

    def __repr__(self) -> str:
        return f"<Engine {self._state} extensions={list(self._records)}>"
