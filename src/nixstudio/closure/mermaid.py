"""A closure as a Mermaid diagram, for documentation (paste into a Markdown file or mermaid.live).

Mermaid struggles past a few hundred nodes, so the export shows at most ``limit`` packages: the
ones nearest the root first (what you depend on directly matters more than what those depend
on), plus always the chain to a package you ask to highlight. Edges that another chain already
implies are left out by default; that is what makes a closure readable.
"""

from __future__ import annotations

from itertools import pairwise

from nixstudio.closure.graph import Analysis
from nixstudio.nix import human_size

DIRECTIONS = ("TD", "TB", "BT", "LR", "RL")


def to_mermaid(
    analysis: Analysis,
    *,
    direction: str = "TD",
    limit: int = 150,
    reduce: bool = True,
    highlight: str | None = None,
    heavy_percent: float = 10.0,
) -> str:
    if direction not in DIRECTIONS:
        raise ValueError(f"direction must be one of: {', '.join(DIRECTIONS)}")
    limit = max(1, limit)
    chain = analysis.why(highlight) or [] if highlight else []
    keep: list[str] = list(dict.fromkeys(chain))
    for layer in analysis.layers:
        for pid in layer:
            if len(keep) < limit and pid not in keep:
                keep.append(pid)
    shown = set(keep)
    ordered = [pid for layer in analysis.layers for pid in layer if pid in shown]
    names = {pid: f"n{i}" for i, pid in enumerate(ordered)}

    on_chain = set(pairwise(chain))
    edges = [(a, b) for a, b in analysis.edges() if a in shown and b in shown]
    if reduce:
        edges = _reduce(edges, protect=on_chain)  # never hide a link of the chain you asked for
    total = analysis.total_size or 1
    packages = analysis.closure.packages

    lines = [f"graph {direction}"]
    note = (
        f"{len(ordered)} of {len(analysis)} packages"
        if len(ordered) < len(analysis)
        else (f"{len(analysis)} packages")
    )
    lines.append(f"  %% {note}, {human_size(analysis.total_size)}")
    for pid in ordered:
        package = packages[pid]
        title = f"{package.pname} {package.version}".strip()
        lines.append(f'  {names[pid]}["{_escape(title)}<br/>{human_size(package.size)}"]')
    marked: list[int] = []
    for index, (a, b) in enumerate(edges):
        lines.append(f"  {names[a]} --> {names[b]}")
        if (a, b) in on_chain:
            marked.append(index)
    heavy = [names[p] for p in ordered if packages[p].size / total * 100 >= heavy_percent]
    lines.append("  classDef heavy fill:#fde8e8,stroke:#d33,stroke-width:2px")
    if heavy:
        lines.append(f"  class {','.join(heavy)} heavy")
    if chain:
        lines.append("  classDef onpath stroke:#d33,stroke-width:3px")
        lines.append(f"  class {','.join(names[p] for p in chain)} onpath")
        if marked:
            lines.append(
                f"  linkStyle {','.join(str(i) for i in marked)} stroke:#d33,stroke-width:3px"
            )
    return "\n".join(lines) + "\n"


def _reduce(
    edges: list[tuple[str, str]], protect: set[tuple[str, str]] | None = None
) -> list[tuple[str, str]]:
    """Drop ``a -> c`` when another chain ``a -> ... -> c`` exists, among these edges only
    (so hiding packages never leaves a package disconnected). Edges in ``protect`` stay."""
    children: dict[str, list[str]] = {}
    for a, b in edges:
        children.setdefault(a, []).append(b)

    def reachable(start: str, skip: str, target: str) -> bool:
        seen, stack = set(), [start]
        while stack:
            node = stack.pop()
            if node == target:
                return True
            if node in seen:
                continue
            seen.add(node)
            stack.extend(c for c in children.get(node, []) if not (node == skip and c == target))
        return False

    kept = []
    for a, b in edges:
        others = [c for c in children.get(a, []) if c != b]
        if (a, b) not in (protect or ()) and any(reachable(c, a, b) for c in others):
            continue
        kept.append((a, b))
    return kept


def _escape(text: str) -> str:
    """Mermaid's entity codes for the few characters that could break a quoted label."""
    return (
        text.replace("&", "#amp;")
        .replace('"', "#quot;")
        .replace("<", "#lt;")
        .replace(">", "#gt;")
        .replace("\\", "#92;")
    )
