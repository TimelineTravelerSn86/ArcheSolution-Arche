import pytest

from arche.engine import (
    AmbiguousDependencyError,
    BindingError,
    DependencyCycleError,
    MissingDependencyError,
    Node,
    resolve,
)


class A: ...


class B: ...


class C: ...


class D: ...


def order(*nodes):
    return resolve(list(nodes)).order


def test_providers_start_before_the_extensions_that_require_them():
    plan = resolve([Node("web", requires=(A,)), Node("db", provides=(A,))])
    assert plan.order == ("db", "web") and plan.late == ()
    assert [(e.consumer, e.provider, e.required) for e in plan.edges] == [("web", "db", True)]


def test_independent_extensions_keep_registration_order():
    assert order(Node("x"), Node("y"), Node("z")) == ("x", "y", "z")


def test_chains_and_diamonds_resolve_whatever_the_registration_order():
    nodes = [
        Node("app", requires=(B, C)),
        Node("left", provides=(B,), requires=(A,)),
        Node("right", provides=(C,), requires=(A,)),
        Node("base", provides=(A,)),
    ]
    result = order(*nodes)
    assert result[0] == "base" and result[-1] == "app" and set(result[1:3]) == {"left", "right"}


def test_a_missing_required_dependency_is_reported_by_name():
    with pytest.raises(MissingDependencyError, match="'web' requires A") as info:
        order(Node("web", requires=(A,)))
    assert info.value.extension == "web" and info.value.protocol is A


def test_a_missing_optional_dependency_is_simply_skipped():
    plan = resolve([Node("web", optional=(A,))])
    assert plan.edges == () and plan.order == ("web",)


def test_optional_providers_are_connected_when_they_exist_and_start_first_when_they_can():
    plan = resolve([Node("web", optional=(A,)), Node("cache", provides=(A,))])
    assert plan.order == ("cache", "web") and plan.late == ()


def test_two_extensions_that_optionally_want_each_other_follow_registration_order():
    first = resolve(
        [
            Node("settings", provides=(A,), optional=(B,)),
            Node("logging", provides=(B,), optional=(A,)),
        ]
    )
    assert first.order == ("settings", "logging")
    assert [(e.consumer, e.provider) for e in first.late] == [("settings", "logging")]
    flipped = resolve(
        [
            Node("logging", provides=(B,), optional=(A,)),
            Node("settings", provides=(A,), optional=(B,)),
        ]
    )
    assert flipped.order == ("logging", "settings")
    assert [(e.consumer, e.provider) for e in flipped.late] == [("logging", "settings")]


def test_the_standard_trio_resolves_with_settings_first_and_one_late_edge():
    settings, logger, pool_settings, pool = A, B, C, D
    plan = resolve(
        [
            Node("settings", provides=(settings, pool_settings), optional=(logger,)),
            Node("logging", provides=(logger,), optional=(settings,)),
            Node("pool", provides=(D,), optional=(pool_settings, logger)),
        ]
    )
    assert plan.order == ("settings", "logging", "pool")
    assert [(e.consumer, e.provider, e.protocol) for e in plan.late] == [
        ("settings", "logging", logger)
    ]


def test_a_cycle_of_required_dependencies_is_an_error_that_shows_the_loop():
    with pytest.raises(DependencyCycleError) as info:
        order(Node("x", provides=(A,), requires=(B,)), Node("y", provides=(B,), requires=(A,)))
    assert info.value.cycle in {("x", "y", "x"), ("y", "x", "y")}
    assert "->" in str(info.value)


def test_a_required_edge_into_an_optional_cycle_still_orders_correctly():
    plan = resolve(
        [
            Node("app", requires=(A,)),
            Node("p", provides=(A,), optional=(B,)),
            Node("q", provides=(B,), optional=(A,)),
        ]
    )
    assert plan.order.index("p") < plan.order.index("app")


def test_several_providers_without_a_choice_are_ambiguous():
    nodes = [Node("c1", provides=(A,)), Node("c2", provides=(A,)), Node("web", requires=(A,))]
    with pytest.raises(AmbiguousDependencyError, match="bind") as info:
        order(*nodes)
    assert info.value.candidates == ("c1", "c2") and info.value.extension == "web"


def test_bind_chooses_between_providers_and_each_consumer_can_choose_differently():
    plan = resolve(
        [
            Node("c1", provides=(A,)),
            Node("c2", provides=(A,)),
            Node("web", requires=(A,), bind={A: "c2"}),
            Node("jobs", requires=(A,), bind={A: "c1"}),
        ]
    )
    chosen = {e.consumer: e.provider for e in plan.edges}
    assert chosen == {"web": "c2", "jobs": "c1"}


def test_bad_bindings_are_rejected():
    for bind in ({A: "ghost"}, {A: "web"}, {A: "other"}):
        with pytest.raises(BindingError):
            order(Node("web", provides=(A,), requires=(A,), bind=bind), Node("other"))


def test_an_extension_never_depends_on_itself():
    plan = resolve([Node("x", provides=(A,), optional=(A,))])
    assert plan.edges == () and plan.order == ("x",)


def test_a_protocol_listed_twice_by_one_extension_is_still_a_single_provider():
    plan = resolve([Node("settings", provides=(A, A)), Node("web", requires=(A,))])
    assert [(e.consumer, e.provider) for e in plan.edges] == [("web", "settings")]
