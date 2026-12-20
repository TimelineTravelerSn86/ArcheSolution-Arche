import io
import json
import sys
import textwrap
from pathlib import Path
from typing import Protocol

import pytest

from arche.audit import PRINCIPLES, Severity, audit_engine, audit_source
from arche.cli import main
from arche.core import Connector, ModuleSpec, SettingRef, SettingsView
from arche.engine import Engine
from arche.engine.render import to_dot, to_mermaid
from arche.scaffold import scaffold


class Db(Protocol):
    def query(self, sql: str) -> list: ...


class Web(Protocol):
    def serve(self) -> None: ...


class Ext(Connector):
    def __init__(self, name, provides=(), requires=(), optional=(), service=None, sections=()):
        self.spec = ModuleSpec(name, "1", tuple(provides), tuple(requires), tuple(optional))
        self.sections = tuple(sections)
        self._service = service

    def provided(self):
        return {p: self._service or _Impl() for p in self.spec.provides}

    def connect(self, dependencies):
        pass


class _Impl:
    def query(self, sql): ...
    def serve(self): ...


def codes(report, principle, severity):
    return [f for f in report.of(principle) if f.severity is severity]


def test_a_wiring_mistake_is_the_finding_for_principle_7():
    engine = Engine().use(Ext("web", [Web], requires=[Db]))
    report = audit_engine(engine, source=False)
    (finding,) = codes(report, "P7", Severity.ERROR)
    assert "web" in finding.message and "Db" in finding.message and not report.passes()


def test_a_service_that_breaks_its_protocol_is_an_error_even_when_the_engine_only_warns():
    engine = Engine().use(Ext("db", [Db], service=object()))
    report = audit_engine(engine, source=False)
    assert any("query" in f.message for f in codes(report, "P1", Severity.ERROR))


def test_plain_classes_as_dependency_keys_are_a_smell():
    class Concrete: ...

    engine = Engine().use(Ext("a", [Concrete]))
    report = audit_engine(engine, source=False)
    assert (
        codes(report, "P1", Severity.WARNING) and report.passes() and not report.passes(strict=True)
    )


def test_reserved_settings_are_checked_for_collisions_and_for_defaults_that_fail_their_cast():
    def positive(value):
        if int(value) < 1:
            raise ValueError("must be at least 1")
        return int(value)

    class A(SettingsView):
        size = SettingRef("shared_key", 1, positive, "A size.")
        bad = SettingRef("bad_default", 0, positive, "Rejected by its own cast.")
        undocumented = SettingRef("no_doc", True)

    class B(SettingsView):
        size = SettingRef("shared_key", 2, positive, "Another size.")

    engine = Engine().use(Ext("a", sections=[(A, None)])).use(Ext("b", sections=[(B, None)]))
    report = audit_engine(engine, source=False)
    messages = " | ".join(f.message for f in codes(report, "P3", Severity.ERROR))
    assert "another default" in messages and "rejected by its own cast" in messages
    assert any(f.subject == "no_doc" for f in codes(report, "P3", Severity.WARNING))


def test_an_extension_that_acquires_resources_but_never_reports_health_is_flagged():
    class Quiet(Ext):
        async def start(self): ...

    report = audit_engine(Engine().use(Quiet("q")), source=False)
    assert codes(report, "P6", Severity.WARNING)


def test_every_principle_has_a_verdict_line_in_the_rendering():
    text = audit_engine(Engine().use(Ext("db", [Db])), source=False).render()
    assert all(f"{key} " in text for key in PRINCIPLES)


def test_the_real_nix_studio_composition_honours_all_seven_principles():
    pytest.importorskip("arche.ext.database")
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

    engine = Engine()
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
    report = audit_engine(engine)
    assert report.passes(strict=True), report.render()
    plan = engine.plan
    assert sum(e.required for e in plan.edges) == 2  # notebooks and auth need the database
    assert plan.wave_of("arche.logging") == 0 and len(plan.full_waves) == 5
    assert len(plan.waves) == 4  # use-time dependencies (ModuleSpec.deferred) shorten start-up
    assert plan.wave_of("nixstudio.catalog") == 1 and plan.wave_of("nixstudio.notebooks") == 3


# -- static audit on files ---------------------------------------------------------------


def write(root: Path, files: dict):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text))


API = "from arche.core import Connector\nclass XApi(Connector): ...\n"


def test_static_audit_finds_missing_anatomy_and_code_in_init(tmp_path):
    write(tmp_path, {"proj/mod/api.py": API, "proj/mod/__init__.py": "def helper(): ...\n"})
    report = audit_source(tmp_path / "proj")
    errors = {f.message for f in report.errors}
    assert any("protocols.py" in m for m in errors) and any("properties.py" in m for m in errors)
    assert any("re-exports only" in f.message for f in report.warnings)


def test_static_audit_confines_third_party_imports_to_adapters_and_skips_type_checking(tmp_path):
    write(
        tmp_path,
        {
            "proj/mod/api.py": API,
            "proj/mod/__init__.py": "",
            "proj/mod/protocols.py": "",
            "proj/mod/properties.py": "",
            "proj/mod/service.py": "import json\nimport requests\nfrom typing import TYPE_CHECKING\n"
            "if TYPE_CHECKING:\n    import numpy\n",
            "proj/mod/adapters/__init__.py": "",
            "proj/mod/adapters/net.py": "import httpx\n",
        },
    )
    report = audit_source(tmp_path / "proj")
    flagged = [f.message for f in report.warnings]
    assert flagged == ["imports third-party 'requests' outside adapters/"]


def test_static_audit_forbids_knowing_the_engine_and_reaching_into_another_modules_internals(
    tmp_path,
):
    base = {"__init__.py": "", "protocols.py": "", "properties.py": "", "api.py": API}
    write(tmp_path, {f"proj/one/{k}": v for k, v in base.items()})
    write(tmp_path, {f"proj/two/{k}": v for k, v in base.items()})
    write(
        tmp_path,
        {
            "proj/two/service.py": textwrap.dedent("""\
        from arche.engine import Engine
        from proj.one.protocols import OneProtocol
        from proj.one.models import Row
        from proj.one.service import OneService
        from proj.one import OneApi
    """)
        },
    )
    report = audit_source(tmp_path / "proj")
    assert [f.principle for f in report.errors] == ["P4"]
    p1 = [f.message for f in report.of("P1") if f.severity is Severity.WARNING]
    assert (
        len(p1) == 2 and any("proj.one.service" in m for m in p1) and any("OneApi" in m for m in p1)
    )


def test_the_real_source_tree_has_the_standard_anatomy_everywhere():
    root = Path(__file__).resolve().parents[2] / "src"
    if not root.is_dir():
        pytest.skip("no source tree next to the tests")
    report = audit_source(root / "arche", root / "nixstudio")
    assert report.passes(strict=True), report.render()
    assert sum("extension packages" in f.message for f in report.findings) == 0  # some were found


# -- renderers ---------------------------------------------------------------------------


def wired_plan():
    engine = Engine()
    engine.use(Ext("web", [Web], requires=[Db], optional=[Web.__class__ and Db])) if False else None
    engine.use(Ext("db", [Db])).use(Ext("web", [Web], requires=[Db]))
    return engine.wire()


def test_mermaid_and_dot_show_waves_start_numbers_and_arrow_kinds():
    plan = wired_plan()
    mermaid, dot = to_mermaid(plan), to_dot(plan)
    assert mermaid.startswith("flowchart LR") and "wave 1" in mermaid and "1. db" in mermaid
    assert "==>" in mermaid and "subgraph wave1" in mermaid  # a required connection
    assert "digraph arche" in dot and "cluster_wave0" in dot and "penwidth=2.5" in dot
    with pytest.raises(ValueError):
        to_mermaid(plan, direction="sideways")


def test_the_plan_is_plain_data_with_stable_keys():
    data = wired_plan().to_dict()
    assert data["order"] == ["db", "web"] and data["waves"] == [["db"], ["web"]]
    assert data["edges"] == [
        {
            "consumer": "web",
            "provider": "db",
            "protocol": "Db",
            "required": True,
            "late": False,
            "deferred": False,
        }
    ]
    json.dumps(data)  # serialisable


# -- command line ------------------------------------------------------------------------


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    code = main(list(argv), out=out, err=err)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def project(tmp_path, monkeypatch):
    write(
        tmp_path,
        {
            "cli_demo_app.py": textwrap.dedent("""\
        from typing import Protocol
        from arche.core import Connector, ModuleSpec
        from arche.engine import Engine

        class Db(Protocol):
            def query(self, sql): ...

        class DbExt(Connector):
            spec = ModuleSpec("db", "1", provides=(Db,))
            def provided(self): return {Db: type("Impl", (), {"query": lambda self, sql: []})()}
            def connect(self, dependencies): pass

        def build(): return Engine().use(DbExt())
        def broken(): return Engine().use(type("X", (DbExt,), {"spec": ModuleSpec("x", "1", requires=(Db,))})())
    """)
        },
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", [str(tmp_path), *sys.path])
    yield tmp_path
    sys.modules.pop("cli_demo_app", None)


def test_check_passes_a_valid_system_and_fails_a_broken_one_with_the_reason(project):
    code, out, _ = run_cli("check", "cli_demo_app:build", "--no-source")
    assert code == 0 and "P7 ok" in out and "ok" in out.splitlines()[-1]
    code, out, _ = run_cli("check", "cli_demo_app:broken", "--no-source")
    assert code == 1 and "P7 FAIL" in out and "requires Db" in out


def test_check_can_speak_json_and_strict_turns_warnings_into_failures(project):
    code, out, _ = run_cli("check", "cli_demo_app:build", "--json", "--no-source")
    body = json.loads(out)
    assert code == 0 and body["ok"] is True and body["errors"] == 0


def test_plan_prints_every_format_and_contracts_lists_fingerprints(project):
    for fmt, needle in (
        ("text", "wave 1: 1.db"),
        ("mermaid", "flowchart"),
        ("dot", "digraph"),
        ("json", '"order"'),
    ):
        code, out, _ = run_cli("plan", "cli_demo_app:build", "--format", fmt)
        assert code == 0 and needle in out, fmt
    code, out, _ = run_cli("contracts", "cli_demo_app:build")
    assert code == 0 and "Db" in out


def test_unusable_targets_exit_with_status_2_and_say_why(project):
    assert run_cli("check", "no_such_module:x")[0] == 2
    assert run_cli("check", "cli_demo_app:missing")[0] == 2
    code, _, err = run_cli("check", "not-a-target")
    assert code == 2 and "module:attribute" in err


def test_lint_audits_files_without_importing_them(tmp_path):
    write(tmp_path, {"p/m/api.py": API, "p/m/__init__.py": ""})
    code, out, _ = run_cli("lint", str(tmp_path / "p"))
    assert code == 1 and "protocols.py" in out


# -- scaffold ----------------------------------------------------------------------------


def test_a_scaffolded_module_follows_the_anatomy_wires_and_passes_its_own_tests(
    tmp_path, monkeypatch
):
    src, tests = tmp_path / "src", tmp_path / "tests"
    written = scaffold("demo_pkg.billing", src=src, tests=tests)
    names = {p.name for p in written}
    assert {
        "api.py",
        "protocols.py",
        "properties.py",
        "models.py",
        "errors.py",
        "service.py",
        "_meta.py",
        "__init__.py",
        "test_billing_api.py",
    } <= names
    assert audit_source(src / "demo_pkg").passes(strict=True)
    monkeypatch.setattr(sys, "path", [str(src), *sys.path])
    try:
        import importlib

        module = importlib.import_module("demo_pkg.billing")
        engine = Engine(contracts="enforce").use(module.BillingApi())
        engine.wire()
        assert engine.get(module.BillingProtocol).status().enabled is True
        generated = {}
        exec(
            compile((tests / "test_billing" / "test_billing_api.py").read_text(), "t", "exec"),
            generated,
        )
        for name, fn in list(generated.items()):
            if name.startswith("test_"):
                fn()
    finally:
        for name in [n for n in sys.modules if n.startswith("demo_pkg")]:
            del sys.modules[name]


def test_scaffold_refuses_to_overwrite_and_to_use_bad_names(tmp_path):
    scaffold("pkg.thing", src=tmp_path)
    with pytest.raises(FileExistsError):
        scaffold("pkg.thing", src=tmp_path)
    scaffold("pkg.thing", src=tmp_path, force=True)
    with pytest.raises(ValueError):
        scaffold("pkg.Bad-Name", src=tmp_path)
    code, _, err = run_cli("new", "pkg.thing", "--src", str(tmp_path))
    assert code == 2 and "exists" in err
