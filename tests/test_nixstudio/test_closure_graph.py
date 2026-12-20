"""Graph analysis: sizes, layers, reduction, chains, weights, cycles, and a brute-force check."""

import hashlib
import json
import random
import time

import pytest

from arche.logging.naming import compress_hash, nix_base32
from nixstudio.closure import NodeNotFoundError, analyze, parse_path_info, resolve_package


def path_of(name):
    digest = hashlib.sha256(name.encode()).digest()
    return f"/nix/store/{nix_base32(compress_hash(digest, 20))}-{name}"


def closure_of(spec):
    """spec: {name: (size, [dependency names])} -> a parsed Closure (through the real parser)."""
    document = {
        path_of(name): {"narSize": size, "references": [path_of(d) for d in deps]}
        for name, (size, deps) in spec.items()
    }
    return parse_path_info(json.dumps(document))


def ids(analysis, *names):
    return [next(i for i in analysis.ids if i.endswith(f"-{n}")) for n in names]


def names(analysis, ident_list):
    return [analysis.closure.packages[i].name for i in ident_list]


DIAMOND = {
    "app": (10, ["left", "right"]),
    "left": (20, ["base"]),
    "right": (30, ["base"]),
    "base": (100, []),
}


# -- sizes --------------------------------------------------------------------------------
def test_a_shared_dependency_is_counted_once_in_a_closure_size():
    a = analyze(closure_of(DIAMOND))
    info = {n.name: n for n in a.nodes()}
    assert info["app"].closure_size == 10 + 20 + 30 + 100  # not 100 twice
    assert info["app"].closure_count == 4
    assert (info["left"].closure_size, info["left"].closure_count) == (120, 2)
    assert (info["base"].closure_size, info["base"].closure_count) == (100, 1)
    assert a.total_size == 160


def test_direct_references_and_referrers_are_counted():
    a = analyze(closure_of(DIAMOND))
    info = {n.name: n for n in a.nodes()}
    assert (info["app"].references, info["app"].referrers) == (2, 0)
    assert (info["base"].references, info["base"].referrers) == (0, 2)


def test_the_depth_is_the_longest_way_down_from_a_root():
    # a -> d is a shortcut: the longest way down to d is still through b and c
    spec = {"a": (1, ["b", "d"]), "b": (1, ["c"]), "c": (1, ["d"]), "d": (1, [])}
    a = analyze(closure_of(spec))
    assert {n.name: n.depth for n in a.nodes()} == {"a": 0, "b": 1, "c": 2, "d": 3}
    assert [names(a, layer) for layer in a.layers] == [["a"], ["b"], ["c"], ["d"]]


def test_every_dependency_lies_in_a_deeper_layer_than_its_dependent():
    a = analyze(closure_of(DIAMOND))
    depth = {n.id: n.depth for n in a.nodes()}
    assert all(depth[dependency] > depth[dependent] for dependent, dependency in a.edges())


# -- roots --------------------------------------------------------------------------------
def test_the_root_is_found_when_there_is_one_and_all_roots_when_there_are_several():
    one = analyze(closure_of(DIAMOND))
    assert names(one, one.roots) == ["app"]
    two = analyze(closure_of({"x": (1, ["lib"]), "y": (2, ["lib"]), "lib": (3, [])}))
    assert sorted(names(two, two.roots)) == ["x", "y"]
    assert {n.name: n.depth for n in two.nodes()} == {"x": 0, "y": 0, "lib": 1}


def test_choosing_a_root_keeps_only_what_it_needs_and_resizes_everything():
    closure = closure_of(DIAMOND)
    (left,) = [i for i in closure.packages if i.endswith("-left")]
    a = analyze(closure, root=left)
    assert sorted(names(a, a.ids)) == ["base", "left"] and names(a, a.roots) == ["left"]
    assert a.total_size == 120 and len(a) == 2
    assert {n.name: n.depth for n in a.nodes()} == {"left": 0, "base": 1}


def test_a_closure_of_one_package_is_fine():
    a = analyze(closure_of({"solo": (42, [])}))
    assert len(a) == 1 and a.edge_count == 0 and a.edges() == [] and a.layers == ((a.ids[0],),)
    assert a.node("solo").closure_size == 42


def test_a_package_referring_to_itself_is_not_a_cycle_and_not_an_edge():
    spec = {"hello": (5, ["hello", "glibc"]), "glibc": (50, ["glibc"])}
    a = analyze(closure_of(spec))
    assert a.edge_count == 1 and not any(n.in_cycle for n in a.nodes())
    assert a.closure.warnings == ()
    assert a.node("hello").closure_size == 55


# -- cycles (should not exist; the data comes from outside, so nothing may break) ---------
def test_a_cycle_is_one_unit_nothing_loops_and_it_is_reported():
    spec = {"top": (1, ["a"]), "a": (10, ["b"]), "b": (20, ["a", "leaf"]), "leaf": (5, [])}
    a = analyze(closure_of(spec))
    info = {n.name: n for n in a.nodes()}
    assert info["a"].in_cycle and info["b"].in_cycle and not info["top"].in_cycle
    assert info["a"].closure_size == info["b"].closure_size == 35  # both need both, plus leaf
    assert info["a"].depth == info["b"].depth == 1 and info["leaf"].depth == 2
    assert any("cycle" in w for w in a.closure.warnings)
    assert a.why("leaf") is not None


def test_a_closure_that_is_only_a_cycle_still_has_roots():
    a = analyze(closure_of({"x": (1, ["y"]), "y": (2, ["x"])}))
    assert sorted(names(a, a.roots)) == ["x", "y"]
    assert a.node("x").closure_size == 3


def test_reduction_never_drops_both_edges_of_a_cycle():
    a = analyze(closure_of({"x": (1, ["y"]), "y": (2, ["x"])}))
    assert len(a.edges(reduced=True)) == 2


# -- reduction ----------------------------------------------------------------------------
def test_reduction_drops_an_edge_another_chain_already_implies():
    spec = {"a": (1, ["b", "c"]), "b": (1, ["c"]), "c": (1, [])}  # a -> c is implied by a -> b -> c
    a = analyze(closure_of(spec))
    full = {(names(a, [x])[0], names(a, [y])[0]) for x, y in a.edges()}
    reduced = {(names(a, [x])[0], names(a, [y])[0]) for x, y in a.edges(reduced=True)}
    assert full == {("a", "b"), ("a", "c"), ("b", "c")} and reduced == {("a", "b"), ("b", "c")}


def test_a_diamond_keeps_all_its_edges():
    a = analyze(closure_of(DIAMOND))
    assert len(a.edges(reduced=True)) == len(a.edges()) == 4


def reachable(edges, start):
    found, stack = {start}, [start]
    children = {}
    for a, b in edges:
        children.setdefault(a, []).append(b)
    while stack:
        for kid in children.get(stack.pop(), []):
            if kid not in found:
                found.add(kid)
                stack.append(kid)
    return found


def random_dag(count, density, seed, sizes=(1, 1000)):
    rng = random.Random(seed)
    spec = {}
    for i in range(count):
        later = [f"p{j}" for j in range(i + 1, count) if rng.random() < density]
        spec[f"p{i}"] = (rng.randint(*sizes), later)
    return spec


@pytest.mark.parametrize("seed", range(8))
def test_closure_sizes_equal_a_brute_force_walk_on_random_graphs(seed):
    spec = random_dag(120, 0.05, seed)
    a = analyze(closure_of(spec))
    sizes = {pid: a.closure.packages[pid].size for pid in a.ids}
    edges = a.edges()
    for node in a.nodes():
        reach = reachable(edges, node.id)
        assert node.closure_count == len(reach)
        assert node.closure_size == sum(sizes[p] for p in reach)


@pytest.mark.parametrize("seed", range(6))
def test_the_reduced_edges_reach_the_same_things_and_none_can_be_dropped(seed):
    a = analyze(closure_of(random_dag(80, 0.08, seed)))
    full, reduced = a.edges(), a.edges(reduced=True)
    assert set(reduced) <= set(full)
    for pid in a.ids:
        assert reachable(reduced, pid) == reachable(full, pid)  # nothing lost
    for edge in reduced:  # and every kept edge is needed
        without = [e for e in reduced if e != edge]
        assert edge[1] not in reachable(without, edge[0])


@pytest.mark.parametrize("seed", range(4))
def test_layers_partition_the_nodes_and_edges_only_point_downwards(seed):
    a = analyze(closure_of(random_dag(100, 0.06, seed)))
    flat = [pid for layer in a.layers for pid in layer]
    assert sorted(flat) == sorted(a.ids) and len(set(flat)) == len(flat)
    depth = {pid: d for d, layer in enumerate(a.layers) for pid in layer}
    assert all(depth[x] < depth[y] for x, y in a.edges())


def test_a_few_thousand_packages_are_analysed_quickly():
    spec = random_dag(3000, 0.0015, 7)
    closure = closure_of(spec)
    started = time.perf_counter()
    a = analyze(closure)
    elapsed = time.perf_counter() - started
    assert len(a) == 3000 and elapsed < 8, f"took {elapsed:.1f}s"
    assert a.node("p0").closure_count == len(reachable(a.edges(), a.ids[0]))


# -- why ----------------------------------------------------------------------------------
def test_why_gives_a_shortest_chain_from_a_root():
    spec = {
        "app": (1, ["a", "z"]),
        "a": (1, ["b"]),
        "b": (1, ["glibc"]),
        "z": (1, ["glibc"]),
        "glibc": (9, []),
    }
    a = analyze(closure_of(spec))
    assert names(a, a.why("glibc")) == ["app", "z", "glibc"]  # not app -> a -> b -> glibc
    assert names(a, a.why("app")) == ["app"]


def test_why_finds_the_shortest_chain_even_when_a_longer_one_is_listed_last():
    spec = {
        "app": (1, ["short", "long1"]),
        "short": (1, ["glibc"]),
        "long1": (1, ["long2"]),
        "long2": (1, ["glibc"]),
        "glibc": (9, []),
    }
    a = analyze(closure_of(spec))
    assert names(a, a.why("glibc")) == ["app", "short", "glibc"]


def test_why_is_none_for_something_no_root_reaches():
    closure = closure_of({"a": (1, ["b"]), "b": (1, []), "island": (1, [])})
    a = analyze(closure, root=resolve_package(closure, "a"))
    with pytest.raises(NodeNotFoundError):  # the island is not part of this analysis at all
        a.why("island")


# -- finding a package --------------------------------------------------------------------
def test_a_package_can_be_named_by_id_path_hash_full_name_or_plain_name():
    a = analyze(closure_of({"hello-2.12.1": (1, ["glibc-2.38-27"]), "glibc-2.38-27": (9, [])}))
    glibc = ids(a, "glibc-2.38-27")[0]
    for key in (glibc, path_of("glibc-2.38-27"), glibc[:32], "glibc-2.38-27", "glibc"):
        assert a.node(key).id == glibc


def test_an_ambiguous_or_unknown_name_is_refused_with_a_hint():
    a = analyze(
        closure_of(
            {
                "app": (1, ["glibc-2.38-27", "glibc-2.39-5"]),
                "glibc-2.38-27": (1, []),
                "glibc-2.39-5": (1, []),
            }
        )
    )
    with pytest.raises(NodeNotFoundError, match="ambiguous.*glibc-2.38-27"):
        a.node("glibc")
    assert a.node("glibc-2.39-5").version == "2.39-5"
    with pytest.raises(NodeNotFoundError, match="no package 'nothing'"):
        a.node("nothing")


# -- the sidebar --------------------------------------------------------------------------
def test_the_detail_of_a_package_lists_what_it_needs_who_needs_it_and_why():
    a = analyze(closure_of(DIAMOND))
    detail = a.detail("base")
    assert detail.node.closure_size == 100 and detail.references == ()
    assert sorted(n.name for n in detail.referrers) == ["left", "right"]
    # heaviest first: right needs 130 bytes, left 120
    assert [n.name for n in detail.referrers] == ["right", "left"]
    assert detail.why[0].name == "app" and detail.why[-1].name == "base"
    assert detail.missing == () and detail.to_dict()["node"]["name"] == "base"


# -- weights ------------------------------------------------------------------------------
def test_weights_list_the_heaviest_with_their_share_and_lump_the_rest():
    spec = {
        "root": (10, ["a", "b", "c", "d"]),
        "a": (50, []),
        "b": (30, []),
        "c": (7, []),
        "d": (3, []),
    }
    w = analyze(closure_of(spec)).weights(2)
    assert w.total == 100 and [(i.name, i.size, round(i.percent)) for i in w.items] == [
        ("a", 50, 50),
        ("b", 30, 30),
    ]
    assert (w.other.name, w.other.size, w.other.count) == ("3 others", 20, 3)
    assert abs(sum(i.percent for i in w.items) + w.other.percent - 100) < 1e-9


def test_with_room_for_everything_there_is_no_other_bucket():
    w = analyze(closure_of(DIAMOND)).weights(10)
    assert w.other is None and len(w.items) == 4


def test_weights_can_add_up_all_versions_of_a_name():
    spec = {
        "app": (1, ["glibc-2.38-27", "glibc-2.39-5", "zlib-1.3"]),
        "glibc-2.38-27": (30, []),
        "glibc-2.39-5": (40, []),
        "zlib-1.3": (50, []),
    }
    w = analyze(closure_of(spec)).weights(3, by="pname")
    assert [(i.name, i.size, i.count) for i in w.items] == [
        ("glibc", 70, 2),
        ("zlib", 50, 1),
        ("app", 1, 1),
    ]


def test_weights_of_an_all_empty_closure_do_not_divide_by_zero():
    w = analyze(closure_of({"a": (0, ["b"]), "b": (0, [])})).weights(5)
    assert w.total == 0 and all(i.percent == 0.0 for i in w.items)


# -- drawing order ------------------------------------------------------------------------
def crossed_bipartite():
    """Two layers whose natural order makes every pair of edges cross."""
    top = {f"t{i}": (1000 - i, [f"b{3 - i}"]) for i in range(4)}
    bottom = {f"b{i}": (900 - i, []) for i in range(4)}
    return {"root": (1, list(top)), **top, **bottom}


def test_ordering_a_layer_reduces_crossings():
    closure = closure_of(crossed_bipartite())
    plain, tuned = analyze(closure, sweeps=0), analyze(closure, sweeps=4)
    assert tuned.crossings() < plain.crossings()
    assert tuned.crossings() == 0


def test_the_layout_is_deterministic():
    closure = closure_of(random_dag(60, 0.1, 3))
    assert analyze(closure).layers == analyze(closure).layers
    assert analyze(closure).edges() == analyze(closure).edges()


def test_the_analysis_id_defaults_to_the_content_and_can_be_given():
    closure = closure_of(DIAMOND)
    assert analyze(closure).id == closure.fingerprint
    assert analyze(closure, analysis_id="mine").id == "mine"
