"""The Mermaid export, and the cache that keeps analyses."""

import re
from types import SimpleNamespace

import pytest

from nixstudio.closure import (
    AnalysisCache,
    ClosureConfig,
    analyze,
    parse_path_info,
    sample_json,
    to_mermaid,
)


def analysis(sample="hello"):
    return analyze(parse_path_info(sample_json(sample)))


def lines(text):
    return text.strip().splitlines()


# -- the export ---------------------------------------------------------------------------
def test_the_whole_hello_closure_exactly():
    assert (
        to_mermaid(analysis())
        == """graph TD
  %% 5 packages, 32.0 MiB
  n0["hello 2.12.1<br/>221.2 KiB"]
  n1["glibc 2.38-27<br/>29.6 MiB"]
  n2["libidn2 2.3.4<br/>337.0 KiB"]
  n3["xgcc 13.2.0-libgcc<br/>135.9 KiB"]
  n4["libunistring 1.1<br/>1.7 MiB"]
  n0 --> n1
  n1 --> n2
  n1 --> n3
  n2 --> n4
  classDef heavy fill:#fde8e8,stroke:#d33,stroke-width:2px
  class n1 heavy
"""
    )


def test_edges_another_chain_implies_are_left_out_unless_asked_for():
    reduced, full = to_mermaid(analysis()), to_mermaid(analysis(), reduce=False)
    assert "n1 --> n4" not in reduced and "n1 --> n4" in full
    assert len([x for x in lines(full) if "-->" in x]) == 5


@pytest.mark.parametrize("direction", ["TD", "TB", "BT", "LR", "RL"])
def test_every_mermaid_direction_is_accepted(direction):
    assert to_mermaid(analysis(), direction=direction).startswith(f"graph {direction}\n")


@pytest.mark.parametrize("bad", ["", "td", "UP", "TD; drop", "LR\n  evil --> x"])
def test_other_directions_are_refused_not_pasted_into_the_output(bad):
    with pytest.raises(ValueError, match="direction must be one of"):
        to_mermaid(analysis(), direction=bad)


def test_a_big_closure_shows_the_nearest_packages_and_says_how_many_it_left_out():
    text = to_mermaid(analysis("python"), limit=6)
    shown = [x for x in lines(text) if re.match(r"  n\d+\[", x)]
    assert len(shown) == 6 and "%% 6 of 19 packages" in text
    assert "python3 3.12.1" in shown[0]  # the root first
    assert all("-->" not in x or x.split()[0] in {f"n{i}" for i in range(6)} for x in lines(text))


def test_no_edge_ever_points_at_a_package_that_is_not_drawn():
    text = to_mermaid(analysis("python"), limit=5)
    drawn = set(re.findall(r"^  (n\d+)\[", text, flags=re.M))
    for a, b in re.findall(r"^  (n\d+) --> (n\d+)$", text, flags=re.M):
        assert a in drawn and b in drawn


def test_hiding_packages_does_not_leave_one_disconnected_by_reduction():
    # python -> sqlite -> readline -> ncurses, and python -> ncurses directly (reduced away
    # when everything is shown)
    text = to_mermaid(analysis("python"), limit=4)
    drawn = re.findall(r"^  (n\d+)\[", text, flags=re.M)
    targets = {b for _, b in re.findall(r"^  (n\d+) --> (n\d+)$", text, flags=re.M)}
    assert set(drawn[1:]) <= targets  # every package but the root is reached by some drawn edge


def test_the_chain_to_a_highlighted_package_is_drawn_and_its_links_stay_even_if_redundant():
    text = to_mermaid(analysis(), highlight="libunistring-1.1")
    # glibc -> libunistring is implied by the libidn2 chain, but it is the shortest chain
    assert "n1 --> n4" in text
    assert "class n0,n1,n4 onpath" in text
    assert "linkStyle 0,3 stroke:#d33,stroke-width:3px" in text


def test_a_highlighted_package_is_shown_even_beyond_the_limit():
    text = to_mermaid(analysis("python"), limit=2, highlight="tzdata")
    assert "tzdata 2023c" in text and "python3 3.12.1" in text


def test_heavy_packages_get_a_style_by_their_share_of_the_total():
    text = to_mermaid(analysis("python"), heavy_percent=1.0)
    heavy = next(x for x in lines(text) if x.startswith("  class ") and x.endswith(" heavy"))
    assert 4 < len(heavy.split()[1].split(",")) < 19
    assert "  class " not in to_mermaid(analysis(), heavy_percent=99.0).replace("classDef", "")


def test_labels_cannot_break_out_of_their_quotes():
    ana = analysis()
    package = ana.closure.packages[ana.ids[0]]
    object.__setattr__(package, "pname", 'x"]; evil[<b>&')  # frozen dataclass: bypass for the test
    text = to_mermaid(ana)
    assert '"x#quot;]; evil[#lt;b#gt;#amp; 2.12.1' in text and 'x"]' not in text


def test_the_output_is_deterministic():
    assert to_mermaid(analysis("python")) == to_mermaid(analysis("python"))


def test_a_limit_of_zero_or_less_still_shows_one_package():
    assert len([x for x in lines(to_mermaid(analysis(), limit=0)) if re.match(r"  n\d+\[", x)]) == 1


# -- the cache ----------------------------------------------------------------------------
class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def cache(clock=None, **settings):
    return AnalysisCache(
        ClosureConfig(SimpleNamespace(**settings) if settings else None), clock or Clock()
    )


def test_an_analysis_that_was_put_in_comes_back():
    c, a = cache(), analysis()
    assert c.get("k") is None and len(c) == 0
    c.put("k", a)
    assert c.get("k") is a and len(c) == 1


def test_the_least_recently_used_goes_first_when_full():
    c = cache(closure_cache_size=2)
    a = analysis()
    c.put("one", a)
    c.put("two", a)
    c.get("one")  # one is now the most recent
    c.put("three", a)
    assert c.get("two") is None and c.get("one") is a and c.get("three") is a


def test_entries_expire_after_the_ttl():
    clock = Clock()
    c = cache(clock, closure_cache_ttl=10.0)
    c.put("k", analysis())
    clock.now = 9.9
    assert c.get("k") is not None
    clock.now = 10.1
    assert c.get("k") is None and len(c) == 0


def test_a_size_of_zero_keeps_nothing():
    c = cache(closure_cache_size=0)
    c.put("k", analysis())
    assert c.get("k") is None and len(c) == 0


def test_shrinking_the_size_setting_takes_effect_at_once():
    settings = SimpleNamespace(closure_cache_size=3)
    c = AnalysisCache(ClosureConfig(settings), Clock())
    for key in "abc":
        c.put(key, analysis())
    settings.closure_cache_size = 1
    assert len(c) == 1 and c.get("c") is not None


def test_clear_empties_it():
    c = cache()
    c.put("k", analysis())
    c.clear()
    assert len(c) == 0
