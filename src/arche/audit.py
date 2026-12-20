"""The seven principles, as checks.

``docs/arche/principles.md`` states what the design promises. This module is how those
promises are held to account: every rule here belongs to one principle and says so in its
findings, so a violation reads "P3: the key ``x`` is reserved twice" and not "lint error".

Two kinds of check:

* **Static** (``audit_source``): reads the source files of the extension packages with
  ``ast`` and imports nothing, so it can run on code that does not start yet, in a plain CI
  job. It checks P1 (an extension depends on another extension's contract, not on its
  implementation), P2 (every module has the same anatomy; third-party libraries are
  confined to ``adapters/``) and P4 (nobody but the composition root knows the Engine).
* **Live** (``audit_engine``): looks at a wired engine. It checks P1 (every service honours
  its protocol), P3 (reserved settings do not collide and each default survives its own
  cast), P5 (how much of the wiring is optional), P6 (extensions that hold resources report
  health) and P7 (the wiring is valid).

Severity follows consequence. ``error`` means a promise of the design is broken; ``warning``
means a smell worth a look; ``info`` is a measurement. ``AuditReport.passes`` is true when
there are no errors (and, with ``strict=True``, no warnings either).
"""

from __future__ import annotations

import ast
import enum
import importlib
import importlib.util
import sys
import types
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from arche.core import (
    Connector,
    SettingsView,
    check_laws,
    conformance,
    is_protocol,
    strict_contract_of,
)
from arche.engine import Engine, EngineError

PRINCIPLES: dict[str, str] = {
    "P1": "Depend on contracts, not on implementations",
    "P2": "Every module has the same anatomy",
    "P3": "Reserve, do not require",
    "P4": "Compose in one place",
    "P5": "Degrade, do not collapse",
    "P6": "Be inspectable",
    "P7": "Fail early and say why",
}


class Severity(enum.StrEnum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


@dataclass(frozen=True, slots=True)
class Finding:
    principle: str
    severity: Severity
    subject: str
    message: str

    def __str__(self) -> str:
        return f"{self.principle} {self.severity:<7} {self.subject}: {self.message}"

    def to_dict(self) -> dict[str, str]:
        return {
            "principle": self.principle,
            "severity": str(self.severity),
            "subject": self.subject,
            "message": self.message,
        }


@dataclass(frozen=True, slots=True)
class AuditReport:
    findings: tuple[Finding, ...]

    @property
    def errors(self) -> tuple[Finding, ...]:
        return tuple(f for f in self.findings if f.severity is Severity.ERROR)

    @property
    def warnings(self) -> tuple[Finding, ...]:
        return tuple(f for f in self.findings if f.severity is Severity.WARNING)

    def passes(self, *, strict: bool = False) -> bool:
        return not self.errors and not (strict and self.warnings)

    def of(self, principle: str) -> tuple[Finding, ...]:
        return tuple(f for f in self.findings if f.principle == principle)

    def to_dict(self) -> dict[str, Any]:
        return {
            "errors": len(self.errors),
            "warnings": len(self.warnings),
            "findings": [f.to_dict() for f in self.findings],
        }

    def render(self) -> str:
        """One block per principle: a verdict line, then its findings."""
        lines: list[str] = []
        for key, title in PRINCIPLES.items():
            here = self.of(key)
            worst = (
                "FAIL"
                if any(f.severity is Severity.ERROR for f in here)
                else "WARN"
                if any(f.severity is Severity.WARNING for f in here)
                else "ok  "
            )
            lines.append(f"{key} {worst} {title}")
            lines.extend(f"      {f.severity:<7} {f.subject}: {f.message}" for f in here)
        return "\n".join(lines)


# =============================================================================== static


#: The files a module must have (principle P2). Others (models, errors, service, ...) are
#: present when the module needs them, so their absence is not a defect.
REQUIRED_FILES = ("__init__.py", "api.py", "protocols.py", "properties.py")

#: Modules of an extension that are part of its contract vocabulary: its protocols, the data
#: and errors that protocols mention, and the settings it reserves (``properties``, which the
#: settings module collects by design). Everything else is implementation.
CONTRACT_MODULES = frozenset({"protocols", "models", "errors", "properties", "_meta"})


def discover_modules(root: Path) -> list[Path]:
    """Directories under ``root`` that are extension packages: they hold an ``api.py`` with a
    class derived from ``Connector``."""
    found: list[Path] = []
    for api in sorted(root.rglob("api.py")):
        if any(part in {"__pycache__", "tests", ".git"} for part in api.parts):
            continue
        try:
            tree = ast.parse(api.read_text(encoding="utf-8"))
        except SyntaxError, UnicodeDecodeError:
            continue
        if any(
            isinstance(node, ast.ClassDef) and any(_base_name(b) == "Connector" for b in node.bases)
            for node in ast.walk(tree)
        ):
            found.append(api.parent)
    return found


def _base_name(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _dotted(package: Path, roots: Sequence[Path]) -> str:
    for root in roots:
        try:
            return ".".join(package.relative_to(root.parent).parts)
        except ValueError:
            continue
    return package.name


def _top_package(package: Path) -> str:
    """The import name of the outermost package that ``package`` sits in (found by walking up
    while ``__init__.py`` exists), so a module audited on its own knows its own project."""
    top = package
    while (top.parent / "__init__.py").is_file():
        top = top.parent
    return top.name


def audit_source(*roots: Path | str) -> AuditReport:
    """Audit every extension package found under ``roots`` without importing any of it."""
    resolved = [Path(r).resolve() for r in roots]
    packages: list[tuple[str, Path]] = []
    for root in resolved:
        for package in discover_modules(root):
            packages.append((_dotted(package, resolved), package))
    findings: list[Finding] = []
    known = dict(packages)
    first_party = (
        {dotted.split(".")[0] for dotted in known}
        | {r.name for r in resolved}
        | {_top_package(package) for _, package in packages}
        | {"arche"}
    )
    for dotted, package in packages:
        findings.extend(_anatomy(dotted, package))
        findings.extend(_imports(dotted, package, known, first_party))
    if not packages:
        findings.append(
            Finding(
                "P2", Severity.INFO, "audit", "no extension packages found under the given paths"
            )
        )
    return AuditReport(tuple(findings))


def _anatomy(dotted: str, package: Path) -> Iterator[Finding]:
    for name in REQUIRED_FILES:
        if not (package / name).is_file():
            yield Finding(
                "P2", Severity.ERROR, dotted, f"missing {name} (every module has the same anatomy)"
            )
    init = package / "__init__.py"
    if init.is_file():
        tree = _parse(init)
        if tree is not None:
            defined = [
                n.name
                for n in tree.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            ]
            if defined:
                yield Finding(
                    "P2",
                    Severity.WARNING,
                    f"{dotted}.__init__",
                    f"defines {', '.join(defined)}: __init__ re-exports only; move the code",
                )


def _parse(path: Path) -> ast.Module | None:
    try:
        return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError, UnicodeDecodeError:
        return None


def _runtime_imports(tree: ast.Module) -> Iterator[ast.Import | ast.ImportFrom]:
    """Imports that happen at run time: those under ``if TYPE_CHECKING:`` are skipped."""

    def walk(nodes: Iterable[ast.stmt]) -> Iterator[ast.Import | ast.ImportFrom]:
        for node in nodes:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                yield node
            elif isinstance(node, ast.If) and _is_type_checking(node.test):
                yield from walk(node.orelse)
            else:
                for child in ast.iter_child_nodes(node):
                    if isinstance(child, ast.stmt):
                        yield from walk([child])

    yield from walk(tree.body)


def _is_type_checking(test: ast.expr) -> bool:
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _check_import(
    module: str,
    names: tuple[str, ...],
    *,
    where: str,
    in_adapter: bool,
    dotted: str,
    known: Mapping[str, Path],
    first_party: set[str],
    how: str = "imports",
) -> Iterator[Finding]:
    """What is wrong with one import (static or dynamic) in one file of an extension."""
    top = module.split(".")[0]
    if module.split(".")[:2] == ["arche", "engine"]:
        yield Finding(
            "P4",
            Severity.ERROR,
            where,
            f"{how} {module}: only the composition root knows the Engine",
        )
    elif (
        top not in first_party
        and top not in sys.stdlib_module_names
        and top != "__future__"
        and not in_adapter
    ):
        yield Finding("P2", Severity.WARNING, where, f"{how} third-party {top!r} outside adapters/")
    other = _other_module(module, dotted, known)
    if other is not None:
        yield from _reaches_into(where, other, known[other], module, names)


_DYNAMIC_IMPORTS = frozenset({"import_module", "__import__"})


def _dynamic_imports(tree: ast.Module) -> Iterator[tuple[str | None, int]]:
    """Calls of ``importlib.import_module`` / ``__import__``: the module named when it is a
    string literal, else ``None`` (a computed name), with the line."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _base_name(node.func) in _DYNAMIC_IMPORTS:
            arg = node.args[0] if node.args else None
            literal = (
                arg.value if isinstance(arg, ast.Constant) and isinstance(arg.value, str) else None
            )
            yield literal, node.lineno


def _imports(
    dotted: str, package: Path, known: Mapping[str, Path], first_party: set[str]
) -> Iterator[Finding]:
    for path in sorted(package.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = _parse(path)
        if tree is None:
            continue
        relative = path.relative_to(package)
        in_adapter = relative.parts[0] == "adapters" if len(relative.parts) > 1 else False
        where = f"{dotted}.{'.'.join(relative.with_suffix('').parts)}".removesuffix(".__init__")
        inside = (*dotted.split("."), *relative.parts[:-1])  # the package this file is in

        for node in _runtime_imports(tree):
            for module, names in _targets(node, inside):
                yield from _check_import(
                    module,
                    names,
                    where=where,
                    in_adapter=in_adapter,
                    dotted=dotted,
                    known=known,
                    first_party=first_party,
                )
        for literal, line in _dynamic_imports(tree):
            if literal is None:
                yield Finding(
                    "P4",
                    Severity.WARNING,
                    where,
                    f"line {line}: an import with a computed name cannot be audited; "
                    "it could hide a dependency",
                )
            elif not literal.startswith("."):
                yield from _check_import(
                    literal,
                    (),
                    where=where,
                    in_adapter=in_adapter,
                    dotted=dotted,
                    known=known,
                    first_party=first_party,
                    how="dynamically imports",
                )


def _targets(
    node: ast.Import | ast.ImportFrom, inside: Sequence[str]
) -> Iterator[tuple[str, tuple[str, ...]]]:
    """The modules an import statement names, as absolute dotted names. ``inside`` is the
    package of the importing file, against which a relative import is resolved."""
    if isinstance(node, ast.Import):
        for alias in node.names:
            yield alias.name, ()
        return
    parts = node.module.split(".") if node.module else []
    if node.level:
        up = node.level - 1
        if up >= len(inside):
            return  # it leaves the audited tree: nothing here to compare it with
        parts = [*inside[: len(inside) - up], *parts]
    if parts:
        yield ".".join(parts), tuple(alias.name for alias in node.names)


def _other_module(module: str, own: str, known: Iterable[str]) -> str | None:
    """The extension package ``module`` belongs to, when it is a different one."""
    for candidate in sorted(known, key=len, reverse=True):
        if candidate != own and (module == candidate or module.startswith(candidate + ".")):
            return candidate
    return None


def _is_submodule(package: Path, name: str) -> bool:
    return (package / f"{name}.py").is_file() or (package / name / "__init__.py").is_file()


def _public_names(package: Path) -> frozenset[str]:
    """Names a package's ``__init__`` binds itself. They are its public surface, even where one
    of them is also the name of a submodule (``from nixstudio.nix.offload import offload``)."""
    init = package / "__init__.py"
    tree = _parse(init) if init.is_file() else None
    names: set[str] = set()
    for node in tree.body if tree is not None else ():
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update((alias.asname or alias.name).split(".")[0] for alias in node.names)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return frozenset(names)


def _reaches_into(
    where: str, other: str, directory: Path, module: str, names: tuple[str, ...]
) -> Iterator[Finding]:
    rest = module[len(other) :].lstrip(".")
    if rest:
        if rest.split(".")[0] not in CONTRACT_MODULES:
            yield Finding(
                "P1",
                Severity.WARNING,
                where,
                f"imports {module}: depend on {other}.protocols, not on its implementation",
            )
    else:
        hidden = CONTRACT_MODULES | _public_names(directory)
        inner = [n for n in names if n not in hidden and _is_submodule(directory, n)]
        for name in inner:  # ``from other import service`` is the implementation all the same
            yield Finding(
                "P1",
                Severity.WARNING,
                where,
                f"imports {other}.{name}: depend on {other}.protocols, not on its implementation",
            )
        concrete = [n for n in names if n not in inner and n.endswith(("Api", "Service"))]
        if concrete:
            yield Finding(
                "P1",
                Severity.WARNING,
                where,
                f"imports {', '.join(concrete)} from {other}: depend on its protocol instead",
            )


# ================================================================================= live


def audit_engine(engine: Engine, *, source: bool = True, laws: bool = False) -> AuditReport:
    """Audit a wired engine. Wiring is attempted here (it is idempotent), and a wiring
    error is itself the finding for P7. ``source=True`` also audits the source files of the
    extensions' packages (see ``audit_source``) and looks for undeclared dependencies.
    ``laws=True`` runs the behavioural laws of every protocol, which call the services."""
    findings: list[Finding] = []
    try:
        plan = engine.wire()
    except EngineError as error:
        findings.append(Finding("P7", Severity.ERROR, "wiring", str(error)))
        return AuditReport(tuple(findings))
    findings.append(
        Finding(
            "P7",
            Severity.INFO,
            "wiring",
            f"{len(plan.order)} extensions wired in {len(plan.waves)} waves; "
            f"{len(plan.late)} late connection(s)",
        )
    )
    findings.extend(_contracts(engine, laws))
    findings.extend(_namespaces(engine))
    findings.extend(_settings(engine))
    findings.extend(_degradation(engine))
    findings.extend(_inspectability(engine))
    if source:
        roots = _source_roots(engine)
        if roots:
            findings.extend(audit_source(*roots).findings)
        findings.extend(_undeclared(engine))
    return AuditReport(tuple(dict.fromkeys(findings)))


def _contracts(engine: Engine, laws: bool = False) -> Iterator[Finding]:
    checked = honoured = 0
    for protocol in engine.registry.protocols():
        for owner, service in engine.registry.providers(protocol).items():
            checked += 1
            problems = list(conformance(protocol, service, annotations=True))
            if laws:
                problems.extend(check_laws(protocol, service))
            for problem in problems:  # shape and laws break the promise; annotations are a smell
                severity = Severity.WARNING if problem.kind == "annotation" else Severity.ERROR
                yield Finding(
                    "P1", severity, f"{owner} -> {_name(protocol)}", f"[{problem.kind}] {problem}"
                )
            if not problems:
                honoured += 1
    for info in engine.describe():
        extension = engine.extension(info.name)
        keys = (*extension.spec.provides, *extension.spec.requires, *extension.spec.optional)
        for key in keys:
            if not is_protocol(key):
                yield Finding(
                    "P1",
                    Severity.WARNING,
                    f"{info.name} -> {_name(key)}",
                    "is a plain class, not a Protocol: it carries no contract to check",
                )
    yield Finding(
        "P1", Severity.INFO, "contracts", f"{honoured} of {checked} services honour their protocol"
    )


def _settings(engine: Engine) -> Iterator[Finding]:
    seen: dict[str, tuple[type, Any]] = {}
    total = 0
    for info in engine.describe():
        for view, _protocol in getattr(engine.extension(info.name), "sections", ()):
            if not (isinstance(view, type) and issubclass(view, SettingsView)):
                continue
            for ref in view.specs():
                total += 1
                if not ref.doc:
                    yield Finding(
                        "P3", Severity.WARNING, ref.key, f"{view.__name__} gives it no description"
                    )
                if ref.key in seen and seen[ref.key][0] is not view:
                    first, default = seen[ref.key]
                    clash = "with another default" if default != ref.default else "twice"
                    yield Finding(
                        "P3",
                        Severity.ERROR,
                        ref.key,
                        f"reserved {clash} ({first.__name__} and {view.__name__})",
                    )
                seen.setdefault(ref.key, (view, ref.default))
                if ref.cast is not None:
                    try:
                        coerced = ref.cast(ref.default)
                    except Exception as exc:
                        yield Finding(
                            "P3",
                            Severity.ERROR,
                            ref.key,
                            f"its default {ref.default!r} is rejected by its own cast ({exc})",
                        )
                    else:
                        if coerced != ref.default:
                            yield Finding(
                                "P3",
                                Severity.WARNING,
                                ref.key,
                                f"its default {ref.default!r} becomes {coerced!r} through its cast",
                            )
    yield Finding("P3", Severity.INFO, "settings", f"{total} reserved settings checked")


def _degradation(engine: Engine) -> Iterator[Finding]:
    plan = engine.plan
    if plan is None:
        return
    required = sum(1 for e in plan.edges if e.required)
    yield Finding(
        "P5",
        Severity.INFO,
        "connections",
        f"{len(plan.edges) - required} of {len(plan.edges)} connections are optional, "
        f"{required} required",
    )


def _inspectability(engine: Engine) -> Iterator[Finding]:
    for info in engine.describe():
        extension = engine.extension(info.name)
        kind = type(extension)
        has_resources = getattr(kind, "start", Connector.start) is not Connector.start or (
            getattr(kind, "stop", Connector.stop) is not Connector.stop
        )
        reports = getattr(kind, "health", Connector.health) is not Connector.health
        if has_resources and not reports:
            yield Finding(
                "P6",
                Severity.WARNING,
                info.name,
                "acquires resources in start/stop but never reports health",
            )
    yield Finding("P6", Severity.INFO, "inspection", "plan, health and contracts are readable")


def _package_of(engine: Engine, name: str) -> str | None:
    """The package of an extension laid out in the standard anatomy (its connector lives in
    ``<package>.api``); ``None`` for any other, which has no anatomy to audit."""
    module = type(engine.extension(name)).__module__
    return module.rsplit(".", 1)[0] if module.endswith(".api") else None


def _namespaces(engine: Engine) -> Iterator[Finding]:
    """The run-time complement of the static import audit for principle P4: does any loaded
    module of an extension *hold* something from ``arche.engine``, however it got there (a
    dynamic import included)? Imports inside a function body are invisible to this check, as
    they are to the static one. (Reaching into another module's internals is P1's business
    and is judged on the *import statement*, because a package may legitimately re-export
    objects that are defined in its internal files.)"""
    packages = {p for info in engine.describe() if (p := _package_of(engine, info.name))}
    for package in sorted(packages):
        for module_name, module in list(sys.modules.items()):
            if module is None or not (
                module_name == package or module_name.startswith(package + ".")
            ):
                continue
            for attr, value in list(vars(module).items()):
                if attr.startswith("__"):
                    continue
                origin = (
                    value.__name__
                    if isinstance(value, types.ModuleType)
                    else getattr(value, "__module__", None)
                )
                if not isinstance(origin, str):
                    continue
                where = f"{module_name}.{attr}"
                if origin == "arche.engine" or origin.startswith("arche.engine."):
                    yield Finding(
                        "P4",
                        Severity.ERROR,
                        where,
                        "comes from arche.engine: only the composition root knows the Engine",
                    )


def _undeclared(engine: Engine) -> Iterator[Finding]:
    """Protocols an extension's source imports from another extension without declaring them
    in ``requires`` / ``optional`` / ``provides``. Such a dependency is real but invisible to
    the resolver, so start-up order cannot honour it."""
    packages = {info.name: p for info in engine.describe() if (p := _package_of(engine, info.name))}
    known = set(packages.values())
    for name, package in packages.items():
        spec = engine.extension(name).spec
        # what the extension really provides, dynamic offers (settings sections) included
        offered = {
            protocol
            for protocol in engine.registry.protocols()
            if name in engine.registry.providers(protocol)
        }
        declared = {*spec.provides, *spec.requires, *spec.optional, *offered}
        try:
            found = importlib.util.find_spec(package)
        except ImportError, ValueError:
            continue
        if not (found and found.submodule_search_locations):
            continue
        for path in sorted(Path(next(iter(found.submodule_search_locations))).rglob("*.py")):
            tree = _parse(path)
            if tree is None:
                continue
            for node in _runtime_imports(tree):
                if not (isinstance(node, ast.ImportFrom) and node.level == 0 and node.module):
                    continue
                other = _other_module(node.module, package, known)
                if other is None:
                    continue
                try:
                    imported = importlib.import_module(node.module)
                except Exception:  # noqa: S112 - a module that cannot load here is not ours to judge
                    continue
                for alias in node.names:
                    target = getattr(imported, alias.name, None)
                    if target is not None and is_protocol(target) and target not in declared:
                        yield Finding(
                            "P7",
                            Severity.WARNING,
                            name,
                            f"imports {alias.name} from {other} but does not declare it in "
                            "requires/optional: an undeclared dependency start-up cannot order",
                        )


def _source_roots(engine: Engine) -> list[Path]:
    """Directories to scan: the top-level package of every extension class."""
    import importlib.util

    roots: dict[str, Path] = {}
    for info in engine.describe():
        module = type(engine.extension(info.name)).__module__
        top = module.split(".")[0]
        if top in roots:
            continue
        try:
            spec = importlib.util.find_spec(top)
        except ImportError, ValueError:
            continue
        if spec and spec.submodule_search_locations:
            roots[top] = Path(next(iter(spec.submodule_search_locations)))
    return list(roots.values())


def _name(obj: object) -> str:
    return getattr(obj, "__qualname__", repr(obj))


def contract_table(engine: Engine) -> list[dict[str, str]]:
    """Every provided protocol with its two fingerprints, for documents and reviews."""
    from arche.core import contract_of

    rows: list[dict[str, str]] = []
    for protocol in engine.registry.protocols():
        for owner in engine.registry.providers(protocol):
            rows.append(
                {
                    "provider": owner,
                    "protocol": _name(protocol),
                    "contract": contract_of(protocol) if is_protocol(protocol) else "-",
                    "strict": strict_contract_of(protocol) if is_protocol(protocol) else "-",
                }
            )
    return sorted(rows, key=lambda r: (r["provider"], r["protocol"]))
