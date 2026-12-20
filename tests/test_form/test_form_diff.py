"""The form of a system: its identity, its lock file, its diff, and the commands."""

import dataclasses
import io
from typing import Protocol

import pytest

from arche.cli import main
from arche.core import Connector, ModuleSpec
from arche.engine import Engine
from arche.form import (
    Level,
    LockError,
    MemberForm,
    ParameterForm,
    SettingForm,
    StaleFormatError,
    diff,
    dumps,
    loads,
    snapshot,
)


class Store(Protocol):
    def put(self, key: str, value: str = "") -> None: ...


class Cache(Protocol):
    def get(self, key: str) -> str: ...


class Service:
    def put(self, key: str, value: str = "") -> None:
        return None

    def get(self, key: str) -> str:
        return key


class Part(Connector):
    def __init__(self, name, provides=(), requires=(), optional=(), version="1.2.0"):
        self.name = name
        self.spec = ModuleSpec(name, version, provides, requires, optional)

    def provided(self):
        return {protocol: Service() for protocol in self.spec.provides}

    def connect(self, dependencies):
        pass


class Serving(Part):
    """Serves a contract for others, as the settings extension serves each module's settings."""

    def offers(self):
        return (*self.spec.provides, Cache)

    def provided(self):
        return {**super().provided(), Cache: Service()}


def parts():
    return [
        Part("store", (Store,), optional=(Cache,)),
        Part("cache", (Cache,), optional=(Store,)),
        Part("user", (), (Store,), (Cache,)),
    ]


def form_of(extensions):
    engine = Engine()
    for extension in extensions:
        engine.use(extension)
    return snapshot(engine)


@pytest.fixture
def base():
    return form_of(parts())


def test_the_order_of_registration_is_not_part_of_the_form(base):
    reversed_order = form_of(parts()[::-1])
    assert reversed_order == base
    assert reversed_order.generation == base.generation
    assert diff(base, reversed_order).changes == ()


def test_a_contract_served_for_others_never_asks_its_server_for_a_new_version():
    plain = form_of([Part("host", (Store,)), Part("user", (), (Store,))])
    serving = form_of([Serving("host", (Store,)), Part("user", (), (Store,))])
    assert [n.rsplit(":")[-1] for n in serving.extensions["host"].serves] == ["Cache"]
    delta = diff(plain, serving)
    assert [c.level for c in delta.changes] == [Level.ADDED]
    assert delta.verdicts == ()


def test_a_generation_is_named_like_a_store_path(base):
    digest, name = base.generation.split("-")
    assert len(digest) == 32 and name == "arche"


def test_the_lock_round_trips_and_refuses_to_be_edited(base):
    text = dumps(base)
    assert loads(text) == base
    with pytest.raises(LockError, match="edited by hand"):
        loads(text.replace('"1.2.0"', '"9.0.0"', 1))
    with pytest.raises(LockError, match="unresolved merge"):
        loads("<<<<<<< ours\n" + text)


def test_a_lock_in_an_older_format_is_refused_with_instructions(base):
    with pytest.raises(StaleFormatError, match="arche lock"):
        loads(dumps(base).replace('"format": 2', '"format": 1'))


def altered(form, contract, member, **changes):
    name = next(n for n in form.contracts if n.endswith(contract))
    members = dict(form.contracts[name])
    if changes:
        members[member] = dataclasses.replace(members[member], **changes)
    else:
        del members[member]
    return dataclasses.replace(form, contracts={**form.contracts, name: members})


def extension(form, name, **changes):
    entry = dataclasses.replace(form.extensions[name], **changes)
    return dataclasses.replace(form, extensions={**form.extensions, name: entry})


def put_with(*parameters):
    return lambda form: altered(form, "Store", "put", parameters=parameters)


KEY = ParameterForm("key", type="str")
VALUE = ParameterForm("value", default=True, type="str")


@pytest.mark.parametrize(
    ("mutate", "level"),
    [
        (lambda f: altered(f, "Store", "put"), Level.BREAKING),
        (lambda f: altered(f, "Store", "put", kind="async method"), Level.BREAKING),
        (put_with(KEY), Level.BREAKING),
        (put_with(KEY, dataclasses.replace(VALUE, default=False)), Level.BREAKING),
        (put_with(VALUE, dataclasses.replace(KEY, default=True)), Level.BREAKING),  # swapped
        (put_with(KEY, dataclasses.replace(VALUE, name="content")), Level.BREAKING),
        (put_with(KEY, VALUE, ParameterForm("ttl", default=True)), Level.ADDED),
        (lambda f: altered(f, "Store", "put", returns="bool"), Level.CHANGED),
        (lambda f: extension(f, "store", provides=()), Level.BREAKING),
        (lambda f: extension(f, "user", optional=()), Level.CHANGED),
        (lambda f: extension(f, "user", serves=("somewhere:Else",)), Level.ADDED),
        (lambda f: extension(f, "user", version="1.3.0"), Level.CHANGED),
        (lambda f: extension(f, "user", module="elsewhere"), Level.CHANGED),
        (lambda f: dataclasses.replace(f, connections=f.connections[1:]), Level.CHANGED),
        (lambda f: dataclasses.replace(f, settings={"k": SettingForm("user", 1)}), Level.ADDED),
    ],
)
def test_every_change_is_reported_at_its_level(base, mutate, level):
    changed = mutate(base)
    assert changed.generation != base.generation  # Proposition 9.3, one direction
    delta = diff(base, changed)
    assert delta.changes, "a different generation must never diff as nothing"
    assert max(c.level for c in delta.changes) is level, delta.render()


def test_removing_a_setting_breaks_configuration(base):
    with_setting = dataclasses.replace(base, settings={"k": SettingForm("user", 1)})
    (change,) = diff(with_setting, base).changes
    assert change.level is Level.BREAKING and "ignored" in change.message


def test_a_new_member_is_added_and_names_its_cost(base):
    name = next(n for n in base.contracts if n.endswith("Store"))
    members = {**base.contracts[name], "drop": MemberForm("method")}
    changed = dataclasses.replace(base, contracts={**base.contracts, name: members})
    (change,) = diff(base, changed).changes
    assert change.level is Level.ADDED and "must add it" in change.message


@pytest.mark.parametrize(
    ("version", "needed"), [("0.1.0", "0.2.0"), ("1.2.0", "2.0.0")], ids=["before 1.0", "after"]
)
def test_a_breaking_change_asks_for_the_right_version(base, version, needed):
    old = extension(base, "store", version=version)
    (verdict,) = diff(old, altered(old, "Store", "put")).unbumped
    assert (verdict.extension, verdict.minimum) == ("store", needed)


APP = """
from typing import Protocol

from arche.core import Connector, ModuleSpec
from arche.engine import Engine


class Greets(Protocol):
    def greet(self, name: str) -> str: ...


class Greeter:
    def greet(self, name: str) -> str:
        return name


class Part(Connector):
    def __init__(self, name, provides=(), requires=(), version="0.1.0"):
        self.name = name
        self.spec = ModuleSpec(name, version, provides, requires)

    def provided(self):
        return {p: Greeter() for p in self.spec.provides}

    def connect(self, dependencies):
        pass


def one():
    return Engine().use(Part("greeter", (Greets,))).use(Part("host", (), (Greets,)))


def two():
    return Engine().use(Part("greeter", (Greets,)))
"""


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    code = main(list(argv), out=out, err=err)
    return code, out.getvalue() + err.getvalue()


def test_the_commands_end_to_end(tmp_path, monkeypatch):
    (tmp_path / "form_demo_app.py").write_text(APP)
    monkeypatch.syspath_prepend(tmp_path)
    monkeypatch.chdir(tmp_path)
    lock = str(tmp_path / "arche.lock")

    assert run("lock", "form_demo_app:one", "--check", "--file", lock)[0] == 2
    assert run("lock", "form_demo_app:one", "--file", lock)[0] == 0
    older = tmp_path / "older.lock"
    older.write_text((tmp_path / "arche.lock").read_text().replace('"format": 2', '"format": 1'))
    assert run("lock", "form_demo_app:one", "--check", "--file", str(older))[0] == 1
    assert run("lock", "form_demo_app:one", "--file", str(older))[0] == 0  # replaced
    assert run("lock", "form_demo_app:one", "--check", "--file", lock)[0] == 0

    code, text = run("lock", "form_demo_app:two", "--check", "--file", lock)
    assert code == 1 and "extension removed" in text

    other = str(tmp_path / "other.lock")
    assert run("lock", "form_demo_app:two", "--file", other)[0] == 0
    assert run("diff", lock, other)[0] == 1
    assert run("diff", other, lock)[0] == 0  # only additions
    assert run("diff", other, lock, "--strict")[0] == 1

    assert "requires Greets from greeter" in run("why", "form_demo_app:one", "host", "greeter")[1]
    assert run("closure", "form_demo_app:one", "host")[1].split()[:2] == ["greeter", "host"]
    assert "host" in run("impact", "form_demo_app:one", "greeter")[1]
    code, text = run("impact", "form_demo_app:one", "greeters")
    assert code == 2 and "did you mean greeter?" in text
