import asyncio
import contextlib
import importlib
import io
import sys
import textwrap
from collections.abc import Iterator
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING, ClassVar, Protocol

import pytest

from arche.audit import Severity, audit_engine, audit_source
from arche.cli import main
from arche.core import Connector, ModuleSpec, check_laws, conformance, law
from arche.engine import Engine, EngineStateError
from arche.testing import assert_honours, shake

if TYPE_CHECKING:
    from not_installed_anywhere import Mystery


def make(body):
    return type(Protocol)("Store", (Protocol,), body)


# -- limit 1: annotations and laws ----------------------------------------------------------


def kinds(problems):
    return {(p.member, p.kind) for p in problems}


def test_parameter_types_must_be_accepted_and_result_types_must_be_promised():
    def get(self, key: int) -> float: ...

    Store = make({"get": get})

    class Wider:
        def get(self, key: float) -> int: ...  # accepts more, returns less: fine

    class NarrowerParam:
        def get(self, key: bool) -> float: ...

    class WiderResult:
        def get(self, key: int) -> float | str: ...

    assert conformance(Store, Wider(), annotations=True) == ()
    assert kinds(conformance(Store, NarrowerParam(), annotations=True)) == {("get", "annotation")}
    assert kinds(conformance(Store, WiderResult(), annotations=True)) == {("get", "annotation")}
    assert conformance(Store, NarrowerParam()) == ()  # off by default: shape only


def test_what_cannot_be_resolved_or_judged_is_never_reported():
    def a(self, x: Mystery) -> Mystery: ...
    def b(self, x: list[int]) -> int | None: ...
    def c(self, x) -> None: ...

    Store = make({"a": a, "b": b, "c": c})

    class Impl:
        def a(self, x: int) -> str: ...  # names only a checker could see: skipped
        def b(self, x: list[str]) -> int: ...  # generic arguments are not compared; Optional ok
        def c(self, x: int) -> None: ...

    assert conformance(Store, Impl(), annotations=True) == ()


def test_a_decorator_that_changes_the_result_type_does_not_cause_a_false_alarm():
    def read(self) -> AbstractContextManager[int]: ...

    Store = make({"read": read})

    class Impl:
        @contextlib.contextmanager
        def read(self) -> Iterator[int]:  # really returns a context manager
            yield 1

    assert conformance(Store, Impl(), annotations=True) == ()


class Counter(Protocol):
    def bump(self) -> int: ...


@law(Counter)
def bumping_increases(service):
    assert service.bump() < service.bump(), "bump must increase"


@law(Counter)
def crashing_law(service):
    raise RuntimeError("boom")


class Good:
    n = 0

    def bump(self):
        Good.n += 1
        return Good.n


class Stuck:
    def bump(self):
        return 1


def test_laws_check_behaviour_and_report_a_broken_promise_by_name():
    broken = {v.member: v for v in check_laws(Counter, Stuck())}
    assert (
        broken["bumping_increases"].kind == "law"
        and "must increase" in broken["bumping_increases"].problem
    )
    assert "raised" in broken["crashing_law"].problem
    with pytest.raises(AssertionError, match=r"(?s)Stuck does not honour Counter.*\[law\]"):
        assert_honours(Counter, Stuck())
    assert_honours(Counter, Good(), laws=False)


def test_the_real_logger_honours_its_laws_shape_and_types():
    from arche.logging import LogApi, LoggerProtocol

    api = LogApi()
    try:
        assert_honours(LoggerProtocol, api.logger())
    finally:
        api.close()


class Ext(Connector):
    def __init__(self, name, provides=(), requires=(), optional=(), service=None):
        self.spec = ModuleSpec(name, "1", tuple(provides), tuple(requires), tuple(optional))
        self._service = service

    def provided(self):
        return {p: self._service for p in self.spec.provides}

    def connect(self, dependencies):
        pass


def test_the_audit_treats_annotations_as_a_smell_and_a_broken_law_as_an_error():
    def get(self, key: int) -> float: ...

    Store = make({"get": get})

    class NarrowerParam:
        def get(self, key: bool) -> float: ...

    report = audit_engine(Engine().use(Ext("s", [Store], service=NarrowerParam())), source=False)
    assert [f.severity for f in report.of("P1") if "[annotation]" in f.message] == [
        Severity.WARNING
    ]
    assert report.passes() and not report.passes(strict=True)
    engine = Engine().use(Ext("c", [Counter], service=Stuck()))
    assert audit_engine(engine, source=False).passes()
    assert not audit_engine(engine, source=False, laws=True).passes()  # laws run only when asked


# -- limit 2: dynamic imports ------------------------------------------------------------------

API = "from arche.core import Connector\nclass XApi(Connector): ...\n"


def write(root, files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text))


def test_dynamic_imports_are_audited_when_literal_and_reported_when_computed(tmp_path):
    write(
        tmp_path,
        {
            "p/m/__init__.py": "",
            "p/m/protocols.py": "",
            "p/m/properties.py": "",
            "p/m/api.py": API,
            "p/m/service.py": """\
            import importlib
            engine = importlib.import_module("arche.engine.service")
            other = __import__("requests")
            relative = importlib.import_module(".sibling", "p.m")
            def load(name):
                return importlib.import_module(name)
        """,
        },
    )
    report = audit_source(tmp_path / "p")
    text = {
        (f.principle, f.severity.value, f.message.split(":")[0].split(" ", 1)[-1])
        for f in report.findings
        if f.severity is not Severity.INFO
    }
    assert any(
        f.principle == "P4"
        and f.severity is Severity.ERROR
        and "dynamically imports arche.engine" in f.message
        for f in report.findings
    )
    assert any("dynamically imports third-party 'requests'" in f.message for f in report.findings)
    assert sum("computed name cannot be audited" in f.message for f in report.findings) == 1
    assert not any("sibling" in f.message for f in report.findings)  # relative literals are ignored


@pytest.fixture
def on_path(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "path", [str(tmp_path), *sys.path])
    yield tmp_path
    for name in [n for n in sys.modules if n.split(".")[0] in {"hold", "up", "ns_demo"}]:
        del sys.modules[name]


def test_a_loaded_extension_holding_the_engine_is_found_whatever_way_it_got_there(on_path):
    write(
        on_path,
        {
            "hold/__init__.py": "",
            "hold/protocols.py": "",
            "hold/properties.py": "",
            "hold/api.py": "from arche.core import Connector, ModuleSpec\n"
            "from hold import service\n"
            "class HoldApi(Connector):\n    spec = ModuleSpec('hold', '1')\n"
            "    def provided(self): return {}\n    def connect(self, d): pass\n",
            "hold/service.py": "import importlib\nEngine = importlib.import_module('arche.engine').Engine\n",
        },
    )
    api = importlib.import_module("hold.api").HoldApi()
    report = audit_engine(Engine().use(api), source=False)
    assert any(
        f.principle == "P4" and f.severity is Severity.ERROR and f.subject == "hold.service.Engine"
        for f in report.findings
    )


# -- limit 3: undeclared dependencies ------------------------------------------------------------


def two_modules(root, declare):
    base = {"__init__.py": "", "properties.py": ""}
    write(root, {f"up/{k}": v for k, v in {"__init__.py": ""}.items()})
    write(root, {f"up/one/{k}": v for k, v in base.items()})
    write(root, {f"up/two/{k}": v for k, v in base.items()})
    write(
        root,
        {
            "up/one/protocols.py": "from typing import Protocol\nclass OneProtocol(Protocol):\n    def ping(self): ...\n",
            "up/one/api.py": "from arche.core import Connector, ModuleSpec\nfrom up.one.protocols import OneProtocol\n"
            "class OneApi(Connector):\n    spec = ModuleSpec('up.one', '1', provides=(OneProtocol,))\n"
            "    def provided(self):\n        class S:\n            def ping(self): ...\n"
            "        return {OneProtocol: S()}\n    def connect(self, d): pass\n",
            "up/two/protocols.py": "",
            "up/two/service.py": "from up.one.protocols import OneProtocol\n\ndef use(one: OneProtocol): return one\n",
            "up/two/api.py": "from arche.core import Connector, ModuleSpec\nfrom up.one.protocols import OneProtocol\n"
            "class TwoApi(Connector):\n    spec = ModuleSpec('up.two', '1'"
            + (", optional=(OneProtocol,)" if declare else "")
            + ")\n"
            "    def provided(self): return {}\n    def connect(self, d): pass\n",
        },
    )


def test_a_protocol_imported_from_another_module_must_be_declared(on_path):
    two_modules(on_path, declare=False)
    engine = Engine().use(importlib.import_module("up.one.api").OneApi())
    engine.use(importlib.import_module("up.two.api").TwoApi())
    report = audit_engine(engine)
    mine = [f for f in report.of("P7") if f.severity is Severity.WARNING]
    assert len(mine) == 1 and mine[0].subject == "up.two" and "OneProtocol" in mine[0].message


def test_declaring_the_dependency_silences_it(on_path):
    two_modules(on_path, declare=True)
    engine = Engine().use(importlib.import_module("up.one.api").OneApi())
    engine.use(importlib.import_module("up.two.api").TwoApi())
    assert not [f for f in audit_engine(engine).of("P7") if f.severity is Severity.WARNING]


class Db: ...


class Cache: ...


class Hidden(Connector):
    """Uses another extension at start-up without declaring it."""

    started: ClassVar[set[str]] = set()

    def __init__(self, name, provides=(), requires=(), needs=None):
        self.spec = ModuleSpec(name, "1", tuple(provides), tuple(requires))
        self.needs = needs
        self.services = {p: object() for p in provides}

    def provided(self):
        return self.services

    def connect(self, dependencies):
        pass

    async def start(self):
        if self.needs and self.needs not in Hidden.started:
            raise RuntimeError(f"{self.spec.name} used {self.needs} before it had started")
        Hidden.started.add(self.spec.name)

    async def stop(self):
        Hidden.started.discard(self.spec.name)


def hidden_factory(declare):
    def build():
        Hidden.started.clear()
        engine = Engine()
        engine.use(Hidden("db", [Db]))
        engine.use(Hidden("app", [Cache], requires=[Db] if declare else [], needs="db"))
        return engine

    return build


def test_shake_catches_an_undeclared_dependency_that_static_analysis_cannot_see():
    report = asyncio.run(shake(hidden_factory(declare=False), runs=24, seed=3))
    assert not report.ok and len(report.failures) >= 3
    assert "used db before it had started" in report.failures[0].error
    assert "registration order" in report.render()


def test_shake_is_clean_when_the_dependency_is_declared():
    report = asyncio.run(shake(hidden_factory(declare=True), runs=24, seed=3))
    assert report.ok and report.runs == 24 and "ok" in report.statuses


def test_registration_order_can_only_change_before_wiring_and_only_by_permutation():
    engine = hidden_factory(True)()
    with pytest.raises(ValueError):
        engine.reorder(["db"])  # not a permutation
    engine.reorder(["app", "db"])
    assert engine.names == ("app", "db") and engine.wire().order == ("db", "app")
    with pytest.raises(EngineStateError):
        engine.reorder(["db", "app"])
    with pytest.raises(EngineStateError):
        engine.startup = "sequential"


def test_the_real_composition_survives_shuffled_concurrent_starts_and_declares_its_use_time_dependencies(
    tmp_path, monkeypatch
):
    from arche.ext.database import DatabaseApi
    from arche.logging import LogApi
    from arche.pool import PoolApi
    from nixstudio.auth import AuthApi
    from nixstudio.catalog import CatalogApi, curated_scripts
    from nixstudio.closure import ClosureApi
    from nixstudio.diff import DiffApi
    from nixstudio.nix import NixApi
    from nixstudio.notebooks import NotebooksApi
    from nixstudio.runner import RunnerApi
    from nixstudio.terminal import TerminalApi

    monkeypatch.chdir(tmp_path)  # the database file goes in here

    def build():
        engine = Engine(contracts="enforce")
        for ext in (
            LogApi(),
            PoolApi(),
            DatabaseApi(),
            RunnerApi(scripts=curated_scripts()),
            NotebooksApi(),
            NixApi(),
            ClosureApi(),
            DiffApi(),
            CatalogApi(),
            TerminalApi(),
            AuthApi(),
        ):
            engine.use(ext)
        return engine

    report = asyncio.run(shake(build, runs=6, seed=11))
    assert report.ok, report.render()
    audit = audit_engine(build(), laws=True)
    assert audit.passes(strict=True), audit.render()


def test_the_command_line_can_shake_a_factory(tmp_path, monkeypatch):
    write(
        tmp_path,
        {
            "ns_demo.py": textwrap.dedent("""\
        from arche.engine import Engine
        def build(): return Engine()
        engine = Engine()
    """)
        },
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", [str(tmp_path), *sys.path])
    out, err = io.StringIO(), io.StringIO()
    assert main(["shake", "ns_demo:build", "--runs", "3"], out=out, err=err) == 0
    assert "3 shuffled starts" in out.getvalue()
    assert main(["shake", "ns_demo:engine"], out=io.StringIO(), err=err) == 2
    assert "builds a new Engine" in err.getvalue() or "must be a function" in err.getvalue()
    sys.modules.pop("ns_demo", None)


def test_a_protocol_an_extension_serves_dynamically_is_not_an_undeclared_dependency(on_path):
    """``arche.settings`` serves LoggingSettings (owned by arche.logging) through ``offers()``,
    not through its static spec; importing that protocol is providing it, not depending on it."""
    base = {"__init__.py": "", "properties.py": ""}
    write(on_path, {"up/__init__.py": ""})
    write(on_path, {f"up/one/{k}": v for k, v in base.items()})
    write(on_path, {f"up/two/{k}": v for k, v in base.items()})
    write(
        on_path,
        {
            "up/one/protocols.py": "from typing import Protocol\nclass OneProtocol(Protocol):\n    def ping(self): ...\n",
            "up/one/api.py": "from arche.core import Connector, ModuleSpec\n"
            "class OneApi(Connector):\n    spec = ModuleSpec('up.one', '1')\n"
            "    def provided(self): return {}\n    def connect(self, d): pass\n",
            "up/two/protocols.py": "",
            "up/two/service.py": "from up.one.protocols import OneProtocol\nSERVES = OneProtocol\n",
            "up/two/api.py": "from arche.core import Connector, ModuleSpec\nfrom up.one.protocols import OneProtocol\n"
            "class TwoApi(Connector):\n    spec = ModuleSpec('up.two', '1')\n"
            "    def offers(self): return (OneProtocol,)\n"
            "    def provided(self):\n        class S:\n            def ping(self): ...\n"
            "        return {OneProtocol: S()}\n    def connect(self, d): pass\n",
        },
    )
    engine = Engine().use(importlib.import_module("up.one.api").OneApi())
    engine.use(importlib.import_module("up.two.api").TwoApi())
    assert not [f for f in audit_engine(engine).of("P7") if f.severity is Severity.WARNING]


def test_settings_report_which_configuration_is_live():
    pytest.importorskip("pydantic")  # the settings extension needs it; the project's CI has it
    from arche.core import Status
    from arche.settings import SettingsApi

    api = SettingsApi()
    assert api.health().status is Status.OK and api.health().data == {"built": False}
    api.provided()  # builds the service, as wiring does
    report = api.health()
    assert report.status is Status.OK
    assert set(report.data) == {"revision", "layers", "settings"}
    assert report.data["layers"][0] == "default"
    # a standalone connector knows only the sections it starts with; the engine adds the rest
    assert report.data["settings"] == len(api.settings.specs()) > 0
    api.close()
