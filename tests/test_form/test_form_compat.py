"""Proposition 9.2, checked against every pair of small signatures rather than sampled."""

import itertools

from arche.form import ParameterForm, ParameterKind, redirected, rejected_call
from arche.form.compat import signature

NAMES = ("a", "b")
CALLS = [
    (count, frozenset(keywords))
    for count in range(5)
    for size in range(4)
    for keywords in itertools.combinations((*NAMES, "any_other_name"), size)
]


def every_signature():
    positional_kinds = (ParameterKind.POSITIONAL, ParameterKind.EITHER)
    for count in range(3):
        for names in itertools.permutations(NAMES, count):
            rest = [n for n in NAMES if n not in names]
            for kinds in itertools.product(positional_kinds, repeat=count):
                for optional, star, double in itertools.product(
                    range(count + 1), (False, True), (False, True)
                ):
                    head = [
                        ParameterForm(name, kind, index >= count - optional)
                        for index, (name, kind) in enumerate(zip(names, kinds, strict=True))
                    ]
                    if list(kinds) != sorted(kinds, key=positional_kinds.index):
                        continue
                    tails = [()] + [
                        (ParameterForm(n, ParameterKind.KEYWORD, d),)
                        for n in rest
                        for d in (False, True)
                    ]
                    for tail in tails:
                        parameters = list(head)
                        if star:
                            parameters.append(ParameterForm("args", ParameterKind.ARGS))
                        parameters.extend(tail)
                        if double:
                            parameters.append(ParameterForm("kw", ParameterKind.KWARGS))
                        yield tuple(parameters)


def accepted(parameters):
    target, found = signature(parameters), set()
    for count, keywords in CALLS:
        try:
            target.bind(*range(count), **dict.fromkeys(keywords))
        except TypeError:
            continue
        found.add((count, keywords))
    return found


def test_the_compatibility_rule_is_exact():
    table = {parameters: accepted(parameters) for parameters in every_signature()}
    assert len(table) > 100
    for old, new in itertools.product(table, repeat=2):
        lost = table[old] - table[new]
        witness = rejected_call(old, new)
        assert (witness is None) == (not lost), (old, new, witness)
        if witness is not None:
            assert (witness.positionals, frozenset(witness.keywords)) in lost


def test_nothing_is_reported_against_itself():
    for parameters in every_signature():
        assert rejected_call(parameters, parameters) is None
        assert redirected(parameters, parameters) is None


def test_an_argument_that_changes_its_meaning_is_noticed_though_it_still_binds():
    by_position = ParameterKind.POSITIONAL
    source = ParameterForm("source", by_position)
    target = ParameterForm("target", by_position)
    before, after = (source, target), (target, source)
    assert rejected_call(before, after) is None
    assert "now goes to `target`" in redirected(before, after)
