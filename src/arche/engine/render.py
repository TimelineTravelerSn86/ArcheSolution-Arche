"""Draw a wiring ``Plan`` as text: Mermaid for documents and GitHub, DOT for Graphviz.

Both renderers show the same things the wiring figure of the report shows: extensions grouped
by the wave they start in, the start number of each, required connections as bold arrows,
optional ones as thin arrows and late ones as dashed red arrows. They are pure functions of
the plan, so a diagram can be regenerated from the running system instead of being drawn.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from arche.engine.models import Plan


def _ident(name: str) -> str:
    """A name that is safe as a node identifier in both languages."""
    return "n_" + re.sub(r"\W", "_", name)


def _label(name: str, number: int) -> str:
    return f"{number}. {name}"


def to_mermaid(
    plan: Plan, *, direction: str = "LR", titles: Mapping[str, str] | None = None
) -> str:
    """The plan as a Mermaid ``flowchart``. ``titles`` may rename extensions for display."""
    if direction not in {"LR", "RL", "TB", "TD", "BT"}:
        raise ValueError(f"direction must be LR, RL, TB, TD or BT, not {direction!r}")
    shown = dict(titles or {})
    number = {name: i + 1 for i, name in enumerate(plan.order)}
    late = set(plan.late)
    lines = [f"flowchart {direction}"]
    waves = plan.waves or tuple((name,) for name in plan.order)
    for index, wave in enumerate(waves):
        lines.append(f'  subgraph wave{index}["wave {index + 1}"]')
        for name in wave:
            text = _label(shown.get(name, name), number[name]).replace('"', "'")
            lines.append(f'    {_ident(name)}["{text}"]')
        lines.append("  end")
    styles: list[str] = []
    for position, edge in enumerate(plan.edges):
        arrow = "==>" if edge.required else "-.->" if edge in late else "-->"
        protocol = getattr(edge.protocol, "__qualname__", "?") + (
            " (use-time)" if edge.deferred else ""
        )
        lines.append(f"  {_ident(edge.provider)} {arrow}|{protocol}| {_ident(edge.consumer)}")
        if edge in late:
            styles.append(f"  linkStyle {position} stroke:#d33,stroke-width:2px")
    return "\n".join([*lines, *styles]) + "\n"


def to_dot(plan: Plan, *, titles: Mapping[str, str] | None = None) -> str:
    """The plan as a Graphviz ``digraph`` (arrows run from provider to consumer)."""
    shown = dict(titles or {})
    number = {name: i + 1 for i, name in enumerate(plan.order)}
    late = set(plan.late)
    lines = ["digraph arche {", "  rankdir=LR;", '  node [shape=box, style="rounded"];']
    waves = plan.waves or tuple((name,) for name in plan.order)
    for index, wave in enumerate(waves):
        lines.append(f"  subgraph cluster_wave{index} {{")
        lines.append(f'    label="wave {index + 1}"; style=dashed;')
        for name in wave:
            text = _label(shown.get(name, name), number[name]).replace('"', "'")
            lines.append(f'    {_ident(name)} [label="{text}"];')
        lines.append("  }")
    for edge in plan.edges:
        protocol = getattr(edge.protocol, "__qualname__", "?")
        if edge.required:
            style = 'penwidth=2.5, color="#222222"'
        elif edge in late:
            style = 'style=dashed, color="#d33333", penwidth=1.6'
        else:
            style = 'color="#888888"'
        lines.append(
            f'  {_ident(edge.provider)} -> {_ident(edge.consumer)} [label="{protocol}", {style}];'
        )
    lines.append("}")
    return "\n".join(lines) + "\n"
