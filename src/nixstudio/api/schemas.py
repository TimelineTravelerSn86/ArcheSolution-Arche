"""Request and response bodies. These are the only pydantic models in the request path: the
domain itself uses plain dataclasses and knows nothing about HTTP."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from nixstudio.catalog import Level, Needs
from nixstudio.closure import SourceSpec
from nixstudio.notebooks import CellDraft, CellPatch, CellType
from nixstudio.runner import CellKind, EvalMode, RunRequest


class RunIn(BaseModel):
    code: str = Field(min_length=1, description="The cell's source: a Nix expression or bash.")
    kind: CellKind = Field(default=CellKind.NIX, description="What kind of cell this is.")
    mode: EvalMode = Field(
        default=EvalMode.EVAL,
        description="'eval' prints the value; 'instantiate' returns the derivation it describes.",
    )
    json_output: bool = Field(default=False, description="Print the value as JSON (eval mode).")
    timeout: float | None = Field(
        default=None, gt=0, description="Seconds allowed; capped by the server's maximum."
    )

    def to_request(self) -> RunRequest:
        return RunRequest(self.code, self.kind, self.mode, self.json_output, self.timeout)


class ExecutionOut(BaseModel):
    runner: str = Field(description="Which adapter ran it: 'subprocess' or 'simulated'.")
    command: str = Field(description="The command line, with the code left out.")
    stdout: str
    stderr: str
    exit_code: int | None = Field(description="None when the cell timed out.")
    duration_ms: float
    timed_out: bool
    truncated: bool = Field(description="Output was cut at the server's limit.")
    ok: bool


class RunnerStatusOut(BaseModel):
    mode: str
    nix_available: bool
    bash_enabled: bool
    sandbox: str = Field(
        description="How bash cells are confined: bubblewrap, off (the operator chose none), "
        "unavailable (bash cells will not run), or n/a."
    )
    active: int
    waiting: int
    concurrency: int
    queue_size: int


# -- notebooks ----------------------------------------------------------------------------
class CellIn(BaseModel):
    kind: CellType = Field(default=CellType.NIX, description="markdown, nix or bash.")
    source: str = Field(default="", description="The cell's text.")
    mode: EvalMode = EvalMode.EVAL
    json_output: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)

    def to_draft(self) -> CellDraft:
        return CellDraft(self.kind, self.source, self.mode, self.json_output, self.metadata)


class NotebookCreateIn(BaseModel):
    title: str | None = Field(default=None, description="Defaults to 'Untitled'.")
    tags: list[str] = Field(default_factory=list)
    cells: list[CellIn] = Field(default_factory=list)


class NotebookPatchIn(BaseModel):
    title: str | None = None
    tags: list[str] | None = Field(default=None, description="Replaces all tags.")
    metadata: dict[str, Any] | None = None
    revision: int | None = Field(
        default=None, ge=1, description="Refuse the change if the notebook is no longer here."
    )


class DuplicateIn(BaseModel):
    title: str | None = Field(default=None, description="Defaults to '<title> (copy)'.")


class CellAddIn(CellIn):
    index: int | None = Field(default=None, ge=0, description="Where to insert; default: the end.")
    revision: int | None = Field(default=None, ge=1)


class CellPatchIn(BaseModel):
    kind: CellType | None = None
    source: str | None = None
    mode: EvalMode | None = None
    json_output: bool | None = None
    metadata: dict[str, Any] | None = None
    revision: int | None = Field(default=None, ge=1)

    def to_patch(self) -> CellPatch:
        return CellPatch(self.kind, self.source, self.mode, self.json_output, self.metadata)


class CellMoveIn(BaseModel):
    index: int = Field(ge=0, description="The cell's new position.")
    revision: int | None = Field(default=None, ge=1)


class CellRunIn(BaseModel):
    timeout: float | None = Field(
        default=None, gt=0, description="Seconds allowed; capped by the server's maximum."
    )


class RunAllIn(BaseModel):
    cells: list[str] | None = Field(
        default=None,
        description="Only these cells (still in notebook order); default: all code cells.",
    )
    stop_on_error: bool = Field(
        default=True, description="Skip the remaining cells after one fails or times out."
    )
    timeout: float | None = Field(
        default=None, gt=0, description="Seconds allowed per cell; capped by the server's maximum."
    )


class ImportIn(BaseModel):
    content: str = Field(description="The file's text.")
    format: str | None = Field(default=None, description="ipynb, json or nix; default: detect.")
    filename: str | None = Field(default=None, description="Helps detection; names the notebook.")
    title: str | None = None


class OutputOut(BaseModel):
    stream: str
    text: str


class LastRunOut(BaseModel):
    runner: str
    command: str
    exit_code: int | None
    duration_ms: float
    timed_out: bool
    truncated: bool
    ran_at: float
    ok: bool


class CellOut(BaseModel):
    id: str
    kind: CellType
    source: str
    mode: EvalMode
    json_output: bool
    execution_count: int | None
    outputs: list[OutputOut]
    last_run: LastRunOut | None
    metadata: dict[str, Any]


class NotebookOut(BaseModel):
    id: str
    title: str
    tags: list[str]
    metadata: dict[str, Any]
    revision: int
    created_at: float
    updated_at: float
    cells: list[CellOut]


class NotebookSummaryOut(BaseModel):
    id: str
    title: str
    tags: list[str]
    cell_count: int
    created_at: float
    updated_at: float
    revision: int


class PageOut(BaseModel):
    items: list[NotebookSummaryOut]
    total: int
    limit: int
    offset: int


class ChangeOut(BaseModel):
    revision: int = Field(description="The notebook's revision after the change.")
    updated_at: float
    cell: CellOut | None


class CellRunOut(BaseModel):
    cell: CellOut
    execution: ExecutionOut
    stored: bool = Field(description="False if the output was not saved with the cell.")


class ImportOut(BaseModel):
    notebook: NotebookOut
    warnings: list[str]


class ClearedOut(BaseModel):
    cleared: int


class TagOut(BaseModel):
    tag: str
    count: int


class SearchHitOut(BaseModel):
    notebook_id: str
    notebook_title: str
    match: str = Field(description="title, tag or cell.")
    cell_id: str | None
    cell_index: int | None
    kind: CellType | None
    line: int | None
    snippet: str


class FormatOut(BaseModel):
    name: str
    extension: str
    media_type: str
    description: str


# -- closures and diffs -------------------------------------------------------------------
class SourceIn(BaseModel):
    """Where Nix data comes from: ``data`` (the text, or the parsed JSON, of the command's
    output) wins; otherwise ``path`` names what to ask nix about, or ``sample:<name>``."""

    data: str | dict[str, Any] | list[Any] | None = Field(
        default=None, description="The command's JSON output, as text or already parsed."
    )
    path: str | None = Field(
        default=None,
        description="A store path, a symlink into the store, `sample:<name>`, or (if enabled) "
        "an installable.",
    )

    def to_spec(self) -> SourceSpec:
        return SourceSpec(json=self.data, path=self.path)


class AnalyzeIn(SourceIn):
    root: str | None = Field(
        default=None, description="Analyse only what this package needs (id, hash or name)."
    )
    edges: Literal["reduced", "all", "none"] = Field(
        default="reduced", description="Which dependency links to send."
    )


class DerivationDiffIn(BaseModel):
    a: SourceIn
    b: SourceIn
    root_a: str | None = Field(default=None, description="Which derivation of `a` (if several).")
    root_b: str | None = Field(default=None, description="Which derivation of `b` (if several).")
    recursive: bool = Field(
        default=True, description="Also explain why rebuilt or upgraded inputs changed."
    )
    max_depth: int | None = Field(default=None, ge=1, description="Levels of inputs to follow.")


class ClosureDiffIn(BaseModel):
    a: SourceIn
    b: SourceIn


class NodeOut(BaseModel):
    id: str
    path: str
    hash: str
    name: str
    pname: str
    version: str
    size: int
    closure_size: int
    closure_count: int
    references: int
    referrers: int
    depth: int
    in_cycle: bool


class WeightItemOut(BaseModel):
    key: str
    name: str
    size: int
    percent: float
    count: int


class WeightsOut(BaseModel):
    total: int
    items: list[WeightItemOut]
    other: WeightItemOut | None


class ClosureOut(BaseModel):
    id: str = Field(description="Use it in the other /closures routes.")
    roots: list[str]
    complete: bool = Field(description="False if some referenced paths are not in the data.")
    path_count: int
    edge_count: int
    total_size: int
    warnings: list[str]
    nodes: list[NodeOut] = Field(description="In layer order, heaviest first within a layer.")
    edges: list[list[str]] = Field(description="[dependent id, dependency id] pairs.")
    layers: list[list[str]] = Field(description="Package ids per layer, in drawing order.")
    weights: WeightsOut


class NodeDetailOut(BaseModel):
    node: NodeOut
    references: list[NodeOut]
    referrers: list[NodeOut]
    why: list[NodeOut]
    deriver: str | None
    missing: list[str]


class ClosureStatusOut(BaseModel):
    nix_available: bool
    installables_allowed: bool
    samples: list[str]
    cached: int


class DiffStatusOut(BaseModel):
    nix_available: bool
    samples: list[str]


# -- the catalog --------------------------------------------------------------------------
class EntryCellOut(BaseModel):
    kind: CellType
    source: str
    mode: EvalMode
    json_output: bool
    expected: str | None = Field(
        description="What real Nix prints, when it is the same everywhere."
    )


class EntrySummaryOut(BaseModel):
    id: str
    title: str
    summary: str
    level: Level
    needs: Needs = Field(description="`pure` runs anywhere; `nixpkgs` imports <nixpkgs>.")
    tags: list[str]
    cell_count: int
    runnable_count: int
    has_closure: bool
    has_diff: bool


class EntryOut(EntrySummaryOut):
    cells: list[EntryCellOut]
    closure: str | None = Field(description="A `path` for POST /closures (a closure sample).")
    diff: list[str] | None = Field(description="Two `path`s for the diff routes.")
    related: list[str]


class CatalogPageOut(BaseModel):
    items: list[EntrySummaryOut]
    total: int
    limit: int
    offset: int


class InjectIn(BaseModel):
    notebook_id: str | None = Field(
        default=None, description="Add to this notebook; leave out to make a new one."
    )
    index: int | None = Field(
        default=None, ge=0, description="Where to insert in an existing notebook; default: the end."
    )
    revision: int | None = Field(
        default=None, ge=1, description="Refuse if the notebook is no longer at this revision."
    )
    title: str | None = Field(default=None, description="Name of the new notebook.")


class InjectionOut(BaseModel):
    entry: str
    created: bool = Field(description="True when a new notebook was made.")
    notebook_id: str
    revision: int = Field(description="The notebook's revision afterwards.")
    cells: list[CellOut]


class CatalogStatusOut(BaseModel):
    entries: int
    tags: int
    sources: list[str]
    can_inject: bool
    simulated_answers: int


# -- the terminal -------------------------------------------------------------------------
class OpenIn(BaseModel):
    hostname: str | None = Field(default=None, description="Host name of the machine.")


class SessionOut(BaseModel):
    id: str
    user: str
    hostname: str
    cwd: str
    prompt: str
    mode: str = Field(description="shell, nix-shell or repl.")
    shell_depth: int
    commands: int
    created_at: float
    last_used_at: float


class ExecIn(BaseModel):
    line: str = Field(description="One command line, as typed.")


class TurnOut(BaseModel):
    line: str
    stdout: str
    stderr: str
    exit_code: int
    ok: bool
    prompt: str = Field(description="The prompt to show next.")
    cwd: str
    duration_ms: float
    truncated: bool = Field(description="Output was cut at the server's limit.")
    ended: bool = Field(description="The session ended (`exit` at the top level).")


class HistoryEntryOut(BaseModel):
    number: int
    line: str
    exit_code: int


class CommandOut(BaseModel):
    name: str
    group: str
    summary: str
    usage: str


class TerminalStatusOut(BaseModel):
    sessions: int
    max_sessions: int
    commands: int
    packages: int
    eval_available: bool


# -- sign-in ------------------------------------------------------------------------------
class AuthUserOut(BaseModel):
    id: str = Field(description="The owner id: what notebooks and terminals belong to.")
    kind: str = Field(description="member, demo or builtin (open mode, nobody signed in).")
    provider: str
    name: str
    email: str | None
    avatar_url: str | None
    created_at: float
    expires_at: float | None = Field(description="When a demo account ends; none otherwise.")


class LoginSessionOut(BaseModel):
    id: str
    agent: str = Field(description="The browser's User-Agent, shortened.")
    created_at: float
    last_seen_at: float
    expires_at: float
    current: bool = Field(description="True for the session making this request.")


class TokenIn(BaseModel):
    name: str = Field(min_length=1, max_length=200, description="What it is for, to recognise it.")
    scopes: list[Literal["read", "write", "run"]] = Field(
        min_length=1,
        max_length=3,
        description="read: look at anything of yours. write: create, change and delete your "
        "things. run: execute code (cells, the runner, terminal commands). Independent of each "
        "other.",
    )
    ttl_days: int | None = Field(
        default=None,
        ge=1,
        description="How many days it lasts. Left out: the server's default (90). Tokens always "
        "end; the server sets the longest.",
    )


class TokenOut(BaseModel):
    id: str
    name: str
    scopes: list[str]
    hint: str = Field(description="The last four characters of the token, to recognise it.")
    created_at: float
    last_used_at: float | None = Field(description="None until it is first used.")
    expires_at: float


class NewTokenOut(TokenOut):
    token: str = Field(description="Send it as `Authorization: Bearer <token>`. Shown only now.")


class MeOut(BaseModel):
    user: AuthUserOut
    session: LoginSessionOut | None = Field(description="None in open mode with nobody signed in.")
    mode: str = Field(description="required or open.")
    token: TokenOut | None = Field(
        default=None, description="The API token making this request, when one is."
    )


class ProviderOut(BaseModel):
    id: str
    label: str
    login_url: str = Field(description="Send the browser here (a link or a redirect).")


class DemoInfoOut(BaseModel):
    enabled: bool
    ttl: float = Field(description="Seconds a demo account lasts.")
    needs_password: bool = Field(
        default=False, description="Starting one needs the password this server was given."
    )


class DemoIn(BaseModel):
    password: str | None = Field(
        default=None, max_length=200, description="Only when `demo.needs_password` is true."
    )


class ProvidersOut(BaseModel):
    mode: str
    providers: list[ProviderOut]
    demo: DemoInfoOut


class SignedInOut(BaseModel):
    user: AuthUserOut
    expires_at: float = Field(description="When the session ends if it is not used again.")


class ErasedOut(BaseModel):
    erased: dict[str, int] = Field(description="What each store removed (notebooks, terminal).")
