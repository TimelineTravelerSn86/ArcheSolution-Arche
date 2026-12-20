"""The diff engines: derivations (recursively) and closures, on hand-built and sample data."""

import hashlib
import json

import pytest

from arche.logging.naming import compress_hash, nix_base32
from nixstudio.closure import parse_path_info, sample_json
from nixstudio.diff import (
    DEFAULT_FLAG_KEYS,
    DerivationNotFoundError,
    DiffOptions,
    derivation_json,
    diff_closures,
    diff_derivations,
    parse_derivations,
    parse_flag_keys,
    pick_root,
)

FLAGS = parse_flag_keys(DEFAULT_FLAG_KEYS)


def fake_hash(*parts):
    return nix_base32(compress_hash(hashlib.sha256("\0".join(parts).encode()).digest(), 20))


class Build:
    """Builds a `nix derivation show --recursive` document from small descriptions."""

    def __init__(self):
        self.docs = {}
        self.paths = {}

    def add(
        self,
        name,
        *,
        salt="",
        env=None,
        inputs=None,
        srcs=(),
        outputs=("out",),
        system="x86_64-linux",
        builder="/bin/sh",
        args=(),
    ):
        path = f"/nix/store/{fake_hash(name, salt)}-{name}.drv"
        self.docs[path] = {
            "args": list(args),
            "builder": builder,
            "env": {"name": name, **(env or {})},
            "inputDrvs": {self.paths[dep]: list(outs) for dep, outs in (inputs or {}).items()},
            "inputSrcs": list(srcs),
            "outputs": {
                o: {"path": f"/nix/store/{fake_hash(name, salt, o)}-{name}"} for o in outputs
            },
            "system": system,
        }
        self.paths[name + salt] = path
        self.paths.setdefault(name, path)
        return path

    def parsed(self):
        return parse_derivations(json.dumps(self.docs))


def pair(build_a, build_b, **kwargs):
    options = kwargs.pop("options", DiffOptions(flag_keys=FLAGS))
    return diff_derivations(build_a.parsed(), build_b.parsed(), options=options, **kwargs)


def one(env=None, **kw):
    build = Build()
    build.add("app-1.0", env=env, **kw)
    return build


# -- the simple cases ---------------------------------------------------------------------
def test_the_same_derivation_is_identical():
    build = one({"CFLAGS": "-O2"})
    result = pair(build, build)
    assert result.root.identical and result.summary.compared == 1
    assert result.summary.upgraded == result.summary.added == () and result.summary.env_changed == 0


def test_two_derivations_that_differ_in_nothing_but_their_hash_have_no_changes():
    result = pair(one(salt="1"), one(salt="2"))
    root = result.root
    assert not root.identical
    assert (root.system, root.builder, root.args, root.env, root.sources, root.inputs) == (
        None,
        None,
        None,
        (),
        (),
        (),
    )


def test_a_different_system_builder_or_argument_list_is_reported():
    a = one(
        args=["-e", "build.sh"], builder="/nix/store/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-bash/bin/bash"
    )
    b = one(
        system="aarch64-linux",
        args=["-e", "other.sh"],
        builder="/nix/store/bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb-dash/bin/dash",
        salt="x",
    )
    root = pair(a, b).root
    assert root.system == ("x86_64-linux", "aarch64-linux")
    assert root.builder.only_hashes is False and root.args.style == "lines"
    assert [o.text for o in root.args.hunks[0].ops if o.kind == "insert"] == ["other.sh"]


def test_outputs_added_or_removed_are_listed_by_name():
    a, b = one(outputs=("out", "dev")), one(outputs=("out", "doc"), salt="x")
    root = pair(a, b).root
    assert root.outputs_added == ("doc",) and root.outputs_removed == ("dev",)


# -- the environment ----------------------------------------------------------------------
def env_changes(a_env, b_env, **kw):
    return {
        c.key: c for c in pair(one(a_env), one(b_env, salt="x"), **kw).root.env if c.key != "name"
    }


def test_changed_added_and_removed_variables():
    changes = env_changes(
        {"keep": "1", "change": "old", "gone": "x"}, {"keep": "1", "change": "new", "fresh": "y"}
    )
    assert {k: c.kind for k, c in changes.items()} == {
        "change": "changed",
        "gone": "removed",
        "fresh": "added",
    }
    assert (changes["change"].a, changes["change"].b) == ("old", "new") and changes[
        "change"
    ].diff is not None
    assert (changes["gone"].a, changes["gone"].b, changes["gone"].diff) == ("x", None, None)
    assert (changes["fresh"].a, changes["fresh"].b) == (None, "y")


def test_build_flags_are_their_own_category_with_a_word_diff():
    change = env_changes({"CFLAGS": "-O2"}, {"CFLAGS": "-O2 -fstack-protector-strong"})["CFLAGS"]
    assert change.category == "flags" and [(o.kind, o.text) for o in change.diff.ops] == [
        ("equal", "-O2"),
        ("insert", " -fstack-protector-strong"),
    ]


@pytest.mark.parametrize(
    "key",
    [
        "CFLAGS",
        "CXXFLAGS",
        "LDFLAGS",
        "NIX_CFLAGS_COMPILE",
        "configureFlags",
        "cmakeFlags",
        "mesonFlags",
        "makeFlags",
    ],
)
def test_the_usual_flag_variables_count_as_flags(key):
    assert env_changes({key: "a"}, {key: "b"})[key].category == "flags"


def test_which_variables_are_flags_comes_from_the_options():
    custom = DiffOptions(flag_keys=parse_flag_keys(" MYFLAGS , other "))
    assert (
        env_changes(
            {"MYFLAGS": "a", "CFLAGS": "a"}, {"MYFLAGS": "b", "CFLAGS": "b"}, options=custom
        )["MYFLAGS"].category
        == "flags"
    )
    assert (
        env_changes({"CFLAGS": "a"}, {"CFLAGS": "b"}, options=custom)["CFLAGS"].category == "other"
    )
    assert parse_flag_keys("") == frozenset() and parse_flag_keys(" a,,b ,") == {"a", "b"}


@pytest.mark.parametrize(
    "key,category",
    [
        ("version", "version"),
        ("pname", "version"),
        ("src", "source"),
        ("patches", "source"),
        ("doCheck", "other"),
    ],
)
def test_versions_and_sources_have_their_own_categories(key, category):
    assert env_changes({key: "1"}, {key: "2"})[key].category == category


def test_a_value_that_only_changed_its_hashes_is_noise_and_sorted_last():
    a = {
        "out": f"/nix/store/{fake_hash('o', '1')}-app",
        "stdenv": f"/nix/store/{fake_hash('s', '1')}-stdenv",
        "zeta": "1",
        "CFLAGS": "-O2",
    }
    b = {
        "out": f"/nix/store/{fake_hash('o', '2')}-app",
        "stdenv": f"/nix/store/{fake_hash('s', '2')}-stdenv",
        "zeta": "2",
        "CFLAGS": "-O3",
    }
    ordered = pair(one(a), one(b, salt="x")).root.env
    assert [(c.key, c.only_hashes) for c in ordered] == [
        ("CFLAGS", False),
        ("zeta", False),
        ("out", True),
        ("stdenv", True),
    ]
    # real changes come first, and flags before other variables


def test_a_variable_added_or_removed_is_never_noise():
    for change in env_changes({}, {"new": f"/nix/store/{fake_hash('x')}-a"}).values():
        assert change.only_hashes is False


def test_huge_values_are_cut_in_every_field():
    options = DiffOptions(max_value_chars=10, flag_keys=FLAGS)
    change = env_changes({"big": "x" * 100}, {"big": "y" * 100}, options=options)["big"]
    assert len(change.a) == len(change.b) == 10 and change.diff.truncated
    added = env_changes({}, {"big": "y" * 100}, options=options)["big"]
    assert len(added.b) == 10


def test_context_lines_come_from_the_options():
    script = "\n".join(f"step {i}" for i in range(20))
    changed = script.replace("step 10", "STEP")
    narrow = env_changes(
        {"buildPhase": script}, {"buildPhase": changed}, options=DiffOptions(context=1)
    )["buildPhase"]
    assert len(narrow.diff.hunks[0].ops) == 4  # one line each side, plus the change


# -- sources ------------------------------------------------------------------------------
def test_sources_are_matched_by_name_and_reported_added_removed_or_changed():
    s = lambda name, tag="": f"/nix/store/{fake_hash(name, tag)}-{name}"
    a = one(srcs=[s("builder.sh"), s("old.patch"), s("src", "1")])
    b = one(srcs=[s("builder.sh"), s("new.patch"), s("src", "2")], salt="x")
    changes = {c.name: c for c in pair(a, b).root.sources}
    assert {n: c.kind for n, c in changes.items()} == {
        "old.patch": "removed",
        "new.patch": "added",
        "src": "changed",
    }
    assert changes["src"].a != changes["src"].b and "builder.sh" not in changes


# -- inputs -------------------------------------------------------------------------------
def inputs_of(root):
    return {(i.pname, i.kind) for i in root.inputs}


def with_inputs(*specs, salt="", env=None):
    """An app depending on the given (name, salt) libraries."""
    build = Build()
    for name, lib_salt, lib_env in specs:
        build.add(name, salt=lib_salt, env=lib_env)
    app = {name: ["out"] for name, _, _ in specs}
    build.paths.update({name: build.paths[name + lib_salt] for name, lib_salt, _ in specs})
    build.add("app-1.0", salt=salt, env=env, inputs=app)
    return build


def test_an_input_that_is_a_newer_version_is_upgraded_older_is_downgraded():
    a = with_inputs(("glibc-2.38-27", "", None), ("zlib-1.3", "", None))
    b = with_inputs(("glibc-2.39-5", "", None), ("zlib-1.2.13", "", None), salt="x")
    root = pair(a, b).root
    assert inputs_of(root) == {("glibc", "upgraded"), ("zlib", "downgraded")}
    glibc = next(i for i in root.inputs if i.pname == "glibc")
    assert (glibc.a.version, glibc.b.version) == ("2.38-27", "2.39-5")


def test_a_same_version_with_a_different_hash_is_rebuilt():
    a = with_inputs(("zlib-1.3", "1", {"x": "1"}))
    b = with_inputs(("zlib-1.3", "2", {"x": "2"}), salt="x")
    assert inputs_of(pair(a, b).root) == {("zlib", "rebuilt")}


def test_inputs_present_on_one_side_only_are_added_or_removed():
    a = with_inputs(("old-1.0", "", None), ("keep-1.0", "", None))
    b = with_inputs(("keep-1.0", "", None), ("new-2.0", "", None), salt="x")
    root = pair(a, b).root
    assert inputs_of(root) == {("old", "removed"), ("new", "added")}
    removed = next(i for i in root.inputs if i.kind == "removed")
    assert removed.a.name == "old-1.0" and removed.b is None and removed.outputs_a == ("out",)


def test_a_different_set_of_requested_outputs_is_its_own_kind_of_change():
    a, b = Build(), Build()
    for build, outs in ((a, ["out"]), (b, ["out", "dev"])):
        build.add("lib-1.0", outputs=("out", "dev"))
        build.add("app-1.0", salt=str(len(outs)), inputs={"lib-1.0": outs})  # (a different app)
    change = pair(a, b).root.inputs[0]
    assert (change.kind, change.outputs_a, change.outputs_b) == (
        "outputs",
        ("out",),
        ("out", "dev"),
    )


def test_inputs_are_sorted_upgrades_first_and_rebuilds_last():
    a = with_inputs(
        ("a-1", "1", {"x": "1"}), ("b-1.0", "", None), ("c-1.0", "", None), ("d-1.0", "", None)
    )
    b = with_inputs(
        ("a-1", "2", {"x": "2"}),
        ("b-2.0", "", None),
        ("e-1.0", "", None),
        ("d-1.0", "", None),
        salt="x",
    )
    kinds = [i.kind for i in pair(a, b).root.inputs]
    assert kinds == ["upgraded", "added", "removed", "rebuilt"]


def test_several_inputs_with_the_same_name_pair_up_after_identical_ones_are_set_aside():
    def app_with_two_pythons(changing_salt):
        build = Build()
        stable = build.add("python3-3.12.1", salt="same", env={"which": "stable"})
        other = build.add("python3-3.12.1", salt=changing_salt, env={"which": changing_salt})
        app = f"/nix/store/{fake_hash('app', changing_salt)}-app-1.0.drv"
        build.docs[app] = {
            "args": [],
            "builder": "",
            "env": {"name": "app-1.0"},
            "inputSrcs": [],
            "outputs": {},
            "inputDrvs": {stable: ["out"], other: ["out"]},
            "system": "x86_64-linux",
        }
        return build

    root = pair(app_with_two_pythons("1"), app_with_two_pythons("2")).root
    # the stable one is not a change
    assert [(i.pname, i.kind) for i in root.inputs] == [("python3", "rebuilt")]


# -- recursion ----------------------------------------------------------------------------
def chain(depth, salt):
    """app -> lib1 -> lib2 -> ... -> libN, where only the last differs between salts."""
    build = Build()
    last = f"lib{depth}-1.0"
    build.add(last, salt=salt, env={"leaf": salt})
    for level in range(depth - 1, 0, -1):
        build.add(f"lib{level}-1.0", salt=salt, inputs={f"lib{level + 1}-1.0": ["out"]})
    build.add("app-1.0", salt=salt, inputs={"lib1-1.0": ["out"]})
    return build


def walk(diff):
    yield diff
    for item in diff.inputs:
        if item.diff is not None:
            yield from walk(item.diff)


def test_a_change_deep_down_is_explained_all_the_way():
    result = pair(chain(4, "1"), chain(4, "2"))
    reached = [d.b.name for d in walk(result.root)]
    assert reached == ["app-1.0", "lib1-1.0", "lib2-1.0", "lib3-1.0", "lib4-1.0"]
    leaf = list(walk(result.root))[-1]
    assert [(c.key, c.category) for c in leaf.env if c.key == "leaf"] == [("leaf", "other")]
    assert (
        result.summary.compared == 5
        and result.summary.rebuilt == 4
        and result.summary.env_changed >= 1
    )


def test_without_recursion_inputs_are_classified_but_not_explained():
    result = pair(chain(3, "1"), chain(3, "2"), recursive=False)
    assert result.root.inputs[0].kind == "rebuilt" and result.root.inputs[0].diff is None
    assert result.summary.compared == 1 and result.summary.stopped_early is False


def test_a_document_without_the_input_derivations_cannot_explain_them_and_says_nothing_is_cut():
    a, b = chain(3, "1"), chain(3, "2")
    only_root = lambda build: parse_derivations(
        {p: d for p, d in build.docs.items() if p == build.paths["app-1.0"]}
    )
    result = diff_derivations(only_root(a), only_root(b))
    assert result.root.inputs[0].diff is None and result.summary.stopped_early is False


def test_following_inputs_stops_at_the_depth_limit_and_says_so():
    result = pair(chain(6, "1"), chain(6, "2"), options=DiffOptions(max_depth=3, flag_keys=FLAGS))
    assert [d.b.name for d in walk(result.root)] == ["app-1.0", "lib1-1.0", "lib2-1.0"]
    assert result.summary.stopped_early is True


def test_following_inputs_stops_at_the_size_limit_and_says_so():
    result = pair(chain(8, "1"), chain(8, "2"), options=DiffOptions(max_nodes=3, flag_keys=FLAGS))
    assert result.summary.compared == 3 and result.summary.stopped_early is True


def test_a_long_chain_is_fine_within_the_limits():
    result = pair(
        chain(60, "1"),
        chain(60, "2"),
        options=DiffOptions(max_depth=100, max_nodes=100, flag_keys=FLAGS),
    )
    assert result.summary.compared == 61 and not result.summary.stopped_early


def diamond(salt):
    """app -> {left, right} -> shared (which differs)."""
    build = Build()
    build.add("shared-1.0", salt=salt, env={"v": salt})
    build.add("left-1.0", salt=salt, inputs={"shared-1.0": ["out"]})
    build.add("right-1.0", salt=salt, inputs={"shared-1.0": ["out"]})
    build.add("app-1.0", salt=salt, inputs={"left-1.0": ["out"], "right-1.0": ["out"]})
    return build


def test_a_change_shared_by_two_inputs_is_explained_once_and_referenced_the_other_time():
    result = pair(diamond("1"), diamond("2"))
    explained = [d.b.name for d in walk(result.root)]
    assert explained.count("shared-1.0") == 1
    flags = [
        (i.pname, i.shared, i.diff is not None)
        for d in walk(result.root)
        for i in d.inputs
        if i.pname == "shared"
    ]
    assert sorted(flags) == [("shared", False, True), ("shared", True, False)]
    # left, right and shared are each rebuilt, each pair counted once
    assert result.summary.compared == 4 and result.summary.rebuilt == 3


def test_a_pair_is_explained_at_the_level_nearest_the_root():
    build_a, build_b = Build(), Build()
    for build, salt in ((build_a, "1"), (build_b, "2")):
        build.add("glibc-2.38-27" if salt == "1" else "glibc-2.39-5", env={"version": salt})
        glibc = "glibc-2.38-27" if salt == "1" else "glibc-2.39-5"
        build.paths["glibc"] = build.paths[glibc]
        build.add("wrapper-1.0", salt=salt, inputs={"glibc": ["out"]})
        build.add("app-1.0", salt=salt, inputs={"glibc": ["out"], "wrapper-1.0": ["out"]})
    root = pair(build_a, build_b).root
    top = next(i for i in root.inputs if i.pname == "glibc")
    # explained directly under the app, not under the wrapper
    assert top.kind == "upgraded" and top.diff is not None and not top.shared
    wrapper = next(i for i in root.inputs if i.pname == "wrapper")
    below = next(i for i in wrapper.diff.inputs if i.pname == "glibc")
    assert below.shared and below.diff is None


# -- choosing what to compare -------------------------------------------------------------
def many():
    build = Build()
    build.add("first-1.0")
    build.add("second-1.0")
    build.add("python3-3.12.1", salt="a")
    build.add("python3-3.11.4", salt="b")
    return build.parsed()


def test_a_single_derivation_or_a_single_top_level_one_is_chosen_automatically():
    assert pick_root(one().parsed(), None).name == "app-1.0"
    build = with_inputs(("lib-1.0", "", None))
    assert pick_root(build.parsed(), None).name == "app-1.0"  # the library is not a root


def test_several_top_level_derivations_need_a_choice_and_the_error_lists_them():
    with pytest.raises(
        DerivationNotFoundError, match="4 top-level derivations.*first-1.0.*say which"
    ):
        pick_root(many(), None, "A")


def test_a_derivation_can_be_chosen_by_name_hash_path_or_unique_pname():
    docs = many()
    first = next(d for d in docs.derivations.values() if d.name == "first-1.0")
    for key in ("first-1.0", "first-1.0.drv", first.id, first.id[:32], first.path, "first"):
        assert pick_root(docs, key).name == "first-1.0"


def test_an_ambiguous_or_unknown_choice_is_refused_naming_the_side():
    with pytest.raises(DerivationNotFoundError, match="'python3' in B is ambiguous.*python3-3.1"):
        pick_root(many(), "python3", "B")
    with pytest.raises(DerivationNotFoundError, match="no derivation 'nothing' in A"):
        pick_root(many(), "nothing", "A")


def test_the_diff_compares_the_chosen_derivations():
    result = diff_derivations(many(), many(), root_a="first", root_b="second")
    assert (result.root.a.name, result.root.b.name) == ("first-1.0", "second-1.0")


# -- the summary --------------------------------------------------------------------------
def test_the_summary_counts_each_upgrade_once_however_many_parents_show_it():
    result = pair(diamond_upgrade("1"), diamond_upgrade("2"))
    assert [(v.pname, v.a, v.b) for v in result.summary.upgraded] == [
        ("glibc", "2.38-27", "2.39-5")
    ]


def diamond_upgrade(salt):
    build = Build()
    glibc = "glibc-2.38-27" if salt == "1" else "glibc-2.39-5"
    build.add(glibc, env={"v": salt})
    build.paths["glibc"] = build.paths[glibc]
    build.add("left-1.0", salt=salt, inputs={"glibc": ["out"]})
    build.add("right-1.0", salt=salt, inputs={"glibc": ["out"]})
    build.add(
        "app-1.0", salt=salt, inputs={"left-1.0": ["out"], "right-1.0": ["out"], "glibc": ["out"]}
    )
    return build


def test_the_summary_lists_added_removed_and_downgraded_and_flags_that_really_changed():
    a = with_inputs(
        ("old-1.0", "", None),
        ("zlib-1.3", "", None),
        env={"CFLAGS": "-O2", "out": f"/nix/store/{fake_hash('1')}-x"},
    )
    b = with_inputs(
        ("new-1.0", "", None),
        ("zlib-1.2.13", "", None),
        salt="x",
        env={"CFLAGS": "-O3", "out": f"/nix/store/{fake_hash('2')}-x"},
    )
    s = pair(a, b).summary
    assert s.added == ("new-1.0",) and s.removed == ("old-1.0",)
    assert [(v.pname, v.a, v.b) for v in s.downgraded] == [("zlib", "1.3", "1.2.13")]
    assert [(f.derivation, f.key) for f in s.flags] == [("app-1.0", "CFLAGS")]
    # CFLAGS, and zlib's own version change one level down; the output path is noise, not counted
    assert s.env_changed == 2


def test_parse_warnings_are_carried_with_the_side_they_came_from():
    noisy = Build()
    noisy.add("app-1.0")
    doc = dict(noisy.docs)
    doc["garbage"] = {}
    result = diff_derivations(parse_derivations(doc), noisy.parsed())
    assert result.warnings == ("A: 1 entries were not derivations and were skipped",)


# -- the samples, end to end --------------------------------------------------------------
def test_the_security_patched_hello_is_explained_the_way_a_person_would_want():
    a, b = (
        parse_derivations(derivation_json("hello")),
        parse_derivations(derivation_json("hello-patched")),
    )
    result = diff_derivations(a, b, options=DiffOptions(flag_keys=FLAGS))
    s = result.summary
    assert [(v.pname, v.a, v.b) for v in s.upgraded] == [("glibc", "2.38-27", "2.39-5")]
    assert s.added == ("libseccomp-2.5.5",) and s.removed == () and s.rebuilt == 2
    assert [(f.derivation, f.key) for f in s.flags] == [
        ("hello-2.12.1", "CFLAGS"),
        ("hello-2.12.1", "configureFlags"),
    ]
    cflags = next(c for c in result.root.env if c.key == "CFLAGS")
    assert [(o.kind, o.text) for o in cflags.diff.ops] == [
        ("equal", "-O2"),
        ("insert", " -fstack-protector-strong -D_FORTIFY_SOURCE=2"),
    ]
    glibc = next(i for i in result.root.inputs if i.pname == "glibc")
    assert glibc.diff is not None and {c.key for c in glibc.diff.env} >= {
        "version",
        "src",
        "patches",
    }
    assert any(
        c.kind == "added" and c.name.endswith("glibc-CVE-2024-2961.patch")
        for c in glibc.diff.sources
    )


def test_a_sample_diff_is_plain_json():
    a, b = (
        parse_derivations(derivation_json("hello")),
        parse_derivations(derivation_json("hello-patched")),
    )
    data = json.loads(
        json.dumps(diff_derivations(a, b, options=DiffOptions(flag_keys=FLAGS)).to_dict())
    )
    assert (
        set(data) == {"root", "summary", "warnings"}
        and data["summary"]["upgraded"][0]["to"] == "2.39-5"
    )


# -- closures -----------------------------------------------------------------------------
def closure(spec):
    document = {
        f"/nix/store/{fake_hash(n, v)}-{n}": {"narSize": size, "references": []}
        for (n, v), size in spec.items()
    }
    return parse_path_info(json.dumps(document))


def test_a_closure_diff_says_added_removed_changed_and_rebuilt_with_size_changes():
    a = closure(
        {
            ("glibc-2.38-27", ""): 100,
            ("zlib-1.3", ""): 10,
            ("old-1.0", ""): 5,
            ("same-1.0", ""): 7,
            ("bash-5.2", "x"): 20,
        }
    )
    b = closure(
        {
            ("glibc-2.39-5", ""): 130,
            ("zlib-1.3", "rebuilt"): 11,
            ("new-2.0", ""): 40,
            ("same-1.0", ""): 7,
            ("bash-5.2", "x"): 20,
        }
    )
    diff = diff_closures(a, b)
    by_name = {c.pname: c for c in diff.changes}
    assert {n: c.kind for n, c in by_name.items()} == {
        "glibc": "changed",
        "zlib": "rebuilt",
        "old": "removed",
        "new": "added",
    }
    assert (by_name["glibc"].a_versions, by_name["glibc"].b_versions, by_name["glibc"].delta) == (
        ("2.38-27",),
        ("2.39-5",),
        30,
    )
    assert (by_name["new"].size_a, by_name["new"].size_b) == (0, 40) and by_name["old"].delta == -5
    # the biggest change first
    assert [c.pname for c in diff.changes] == ["new", "glibc", "old", "zlib"]
    assert (diff.size_a, diff.size_b, diff.delta, diff.unchanged) == (142, 208, 66, 2)
    assert diff.to_dict()["counts"] == {
        "added": 1,
        "removed": 1,
        "changed": 1,
        "rebuilt": 1,
        "unchanged": 2,
    }


def test_identical_closures_have_no_changes():
    c = closure({("a-1", ""): 1, ("b-2", ""): 2})
    diff = diff_closures(c, c)
    assert diff.changes == () and diff.delta == 0 and diff.unchanged == 2


def test_a_name_with_several_versions_lists_them_all_in_version_order():
    a = closure({("lib-2.10", ""): 1, ("lib-2.9", ""): 1})
    b = closure({("lib-2.9", ""): 1, ("lib-3.0", ""): 5})
    (change,) = diff_closures(a, b).changes
    assert (change.kind, change.a_versions, change.b_versions) == (
        "changed",
        ("2.9", "2.10"),
        ("2.9", "3.0"),
    )


def test_closure_warnings_say_which_side_they_belong_to():
    complete = closure({("a-1", ""): 1})
    partial = parse_path_info(
        json.dumps(
            {
                f"/nix/store/{fake_hash('p')}-p-1": {
                    "narSize": 1,
                    "references": [f"/nix/store/{fake_hash('q')}-q-1"],
                }
            }
        )
    )
    assert diff_closures(complete, partial).warnings[0].startswith("B: 1 referenced paths")


def test_the_sample_closures_differ_as_the_derivations_do():
    diff = diff_closures(
        parse_path_info(sample_json("hello")), parse_path_info(sample_json("hello-patched"))
    )
    assert {(c.pname, c.kind) for c in diff.changes} == {
        ("glibc", "changed"),
        ("libseccomp", "added"),
        ("hello", "rebuilt"),
    }
    assert diff.delta == 1_951_304 and diff.unchanged == 3
