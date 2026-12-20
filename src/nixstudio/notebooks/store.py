"""The sqlite adapter of ``NotebookStore``, built on ``DatabaseProtocol``.

It only knows tables and SQL. Every method is atomic by itself (it opens a transaction, which
becomes a savepoint when the service already holds one), so the service can combine several
into one all-or-nothing edit.

Search uses ``LIKE``: case-insensitive for ASCII only, and a scan rather than an index. That is
the honest trade for one person's notebooks; a full-text adapter can replace this class behind
the same protocol.
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from collections.abc import Mapping, Sequence

from arche.ext.database import DatabaseProtocol
from nixstudio.notebooks.models import (
    Cell,
    CellType,
    LastRun,
    Notebook,
    NotebookHeader,
    NotebooksStats,
    NotebookSummary,
    Output,
    SearchHit,
    TagCount,
)
from nixstudio.notebooks.protocols import RowCodec
from nixstudio.notebooks.serialization import JsonRowCodec
from nixstudio.runner import EvalMode

#: ``order`` values the API may ask for, mapped to SQL we wrote (never to user text).
ORDERS = {  # keys: models.LIST_ORDERS
    "updated": "n.updated_at DESC, n.id",
    "created": "n.created_at DESC, n.id",
    "title": "n.title COLLATE NOCASE, n.id",
}
_SNIPPET_RADIUS = 60


def like_pattern(text: str) -> str:
    """``%text%`` with LIKE's own wildcards escaped (use with ``ESCAPE '\\'``)."""
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


# The search index is *derived* data: it can always be dropped and rebuilt from the notebooks,
# so it is created and kept by the store itself (``prepare``) and is not a migration. One FTS5
# row per searchable unit: a notebook's title together with its tags (cell id ''), or one cell.
# ``search_keys`` gives every unit a stable integer, because FTS5 rows are addressed by rowid
# and the rowids of ``cells`` (a table with a text primary key) are not stable across VACUUM.
_INDEX_DDL = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS notebook_search USING fts5("
    "text, kind UNINDEXED, tokenize = 'unicode61 remove_diacritics 2', prefix = '2 3')",
    "CREATE TABLE IF NOT EXISTS search_keys ("
    "rid INTEGER PRIMARY KEY AUTOINCREMENT, notebook_id TEXT NOT NULL, cell_id TEXT NOT NULL, "
    "UNIQUE (notebook_id, cell_id))",
)
_TITLE_TEXT = (
    "n.title || ' ' || COALESCE((SELECT group_concat(tag, ' ') FROM notebook_tags t "
    "WHERE t.notebook_id = n.id), '')"
)


def match_expression(words: Sequence[str]) -> str:
    """An FTS5 query for ``words``: every word must match, each as a prefix, so ``clos`` finds
    ``closure``. Words are quoted, so nothing a user types is read as FTS5 syntax."""
    return " ".join('"' + word.replace('"', '""') + '"*' for word in words)


class SqliteNotebookStore:
    def __init__(self, database: DatabaseProtocol, codec: RowCodec | None = None) -> None:
        self._db = database
        self._codec: RowCodec = codec or JsonRowCodec()
        self._fts: bool | None = None  # None: not prepared yet

    @property
    def search_engine(self) -> str:
        """``fts5`` (ranked, indexed), ``scan`` (SQLite without FTS5) or ``unprepared``."""
        return "unprepared" if self._fts is None else "fts5" if self._fts else "scan"

    def prepare(self) -> bool:
        """Create the search index if needed, and fill it when it does not match the notebooks
        (first use, or the data was written by something that did not maintain it). Returns
        whether indexed search is available: a SQLite built without FTS5 falls back to a scan
        instead of failing."""
        if self._fts is not None:
            return self._fts
        try:
            with self._db.transaction() as conn:
                for statement in _INDEX_DDL:
                    conn.execute(statement)
                if self._index_is_stale(conn):
                    self._rebuild(conn)
            self._fts = True
        except sqlite3.OperationalError:  # no FTS5 in this SQLite build
            self._fts = False
        return self._fts

    @staticmethod
    def _index_is_stale(conn: sqlite3.Connection) -> bool:
        row = conn.execute(
            "SELECT (SELECT COUNT(*) FROM notebooks) = "
            "(SELECT COUNT(*) FROM search_keys WHERE cell_id = '') AND "
            "(SELECT COUNT(*) FROM cells) = (SELECT COUNT(*) FROM search_keys WHERE cell_id <> '')"
        ).fetchone()
        return not row[0]

    def rebuild_search_index(self) -> None:
        """Throw the index away and build it again from the notebooks."""
        if self.prepare():
            with self._db.transaction() as conn:
                self._rebuild(conn)

    @staticmethod
    def _rebuild(conn: sqlite3.Connection) -> None:
        conn.execute("DELETE FROM notebook_search")
        conn.execute("DELETE FROM search_keys")
        conn.execute("INSERT INTO search_keys (notebook_id, cell_id) SELECT id, '' FROM notebooks")
        conn.execute(
            "INSERT INTO search_keys (notebook_id, cell_id) SELECT notebook_id, id FROM cells"
        )
        conn.execute(
            "INSERT INTO notebook_search (rowid, text, kind) "
            f"SELECT k.rid, {_TITLE_TEXT}, 'title' FROM search_keys k "
            "JOIN notebooks n ON n.id = k.notebook_id WHERE k.cell_id = ''"
        )
        conn.execute(
            "INSERT INTO notebook_search (rowid, text, kind) "
            "SELECT k.rid, c.source, c.kind FROM search_keys k "
            "JOIN cells c ON c.notebook_id = k.notebook_id AND c.id = k.cell_id "
            "WHERE k.cell_id <> ''"
        )

    @staticmethod
    def _put(
        conn: sqlite3.Connection, notebook_id: str, cell_id: str, text: str, kind: str
    ) -> None:
        conn.execute(
            "INSERT OR IGNORE INTO search_keys (notebook_id, cell_id) VALUES (?, ?)",
            (notebook_id, cell_id),
        )
        rid = conn.execute(
            "SELECT rid FROM search_keys WHERE notebook_id = ? AND cell_id = ?",
            (notebook_id, cell_id),
        ).fetchone()[0]
        conn.execute("DELETE FROM notebook_search WHERE rowid = ?", (rid,))
        conn.execute(
            "INSERT INTO notebook_search (rowid, text, kind) VALUES (?, ?, ?)", (rid, text, kind)
        )

    @staticmethod
    def _drop(conn: sqlite3.Connection, notebook_id: str, cell_id: str | None = None) -> None:
        where = "notebook_id = ?" + ("" if cell_id is None else " AND cell_id = ?")
        args = (notebook_id,) if cell_id is None else (notebook_id, cell_id)
        conn.execute(
            "DELETE FROM notebook_search WHERE rowid IN "
            f"(SELECT rid FROM search_keys WHERE {where})",
            args,
        )
        conn.execute(f"DELETE FROM search_keys WHERE {where}", args)

    def _cell_from(self, row: sqlite3.Row) -> Cell:
        codec = self._codec
        return Cell(
            id=row["id"],
            kind=CellType(row["kind"]),
            source=row["source"],
            mode=EvalMode(row["mode"]),
            json_output=bool(row["json_output"]),
            execution_count=row["execution_count"],
            outputs=codec.load_outputs(row["outputs"]),
            last_run=codec.load_last_run(row["last_run"]),
            metadata=codec.load_metadata(row["metadata"]),
        )

    # -- notebooks ------------------------------------------------------------------
    def create(self, notebook: Notebook) -> None:
        indexed = self.prepare()
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO notebooks (id, owner, title, metadata, revision, exec_counter, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    notebook.id,
                    notebook.owner,
                    notebook.title,
                    self._codec.dump_metadata(notebook.metadata),
                    notebook.revision,
                    notebook.execution_counter,
                    notebook.created_at,
                    notebook.updated_at,
                ),
            )
            self._write_tags(conn, notebook.id, notebook.tags)
            for position, cell in enumerate(notebook.cells):
                self._insert_cell(conn, notebook.id, cell, position)
            if indexed:
                title = " ".join((notebook.title, *notebook.tags))
                self._put(conn, notebook.id, "", title, "title")
                for cell in notebook.cells:
                    self._put(conn, notebook.id, cell.id, cell.source, str(cell.kind))

    def header(self, owner: str, notebook_id: str) -> NotebookHeader | None:
        with self._db.read() as conn:
            row = conn.execute(
                "SELECT n.*, "
                "(SELECT COUNT(*) FROM cells c WHERE c.notebook_id = n.id) AS cell_count "
                "FROM notebooks n WHERE n.id = ? AND n.owner = ?",
                (notebook_id, owner),
            ).fetchone()
            if row is None:
                return None
            return self._header_from(row, self._tags_of(conn, [notebook_id])[notebook_id])

    def load(self, owner: str, notebook_id: str) -> Notebook | None:
        with self._db.read() as conn:  # the connection is shared, so header and cells agree
            header = self.header(owner, notebook_id)
            if header is None:
                return None
            rows = conn.execute(
                "SELECT * FROM cells WHERE notebook_id = ? ORDER BY position", (notebook_id,)
            ).fetchall()
        return Notebook(
            id=header.id,
            owner=header.owner,
            title=header.title,
            cells=tuple(self._cell_from(row) for row in rows),
            tags=header.tags,
            metadata=header.metadata,
            revision=header.revision,
            execution_counter=header.execution_counter,
            created_at=header.created_at,
            updated_at=header.updated_at,
        )

    def page(
        self,
        owner: str,
        *,
        tag: str | None,
        query: str | None,
        order: str,
        limit: int,
        offset: int,
    ) -> tuple[tuple[NotebookSummary, ...], int]:
        where, args = ["n.owner = ?"], [owner]
        if tag:
            where.append(
                "EXISTS (SELECT 1 FROM notebook_tags t WHERE t.notebook_id = n.id AND t.tag = ?)"
            )
            args.append(tag)
        for word in (query or "").split():
            where.append("n.title LIKE ? ESCAPE '\\'")
            args.append(like_pattern(word))
        clause = " AND ".join(where)
        sort = ORDERS.get(order)
        if sort is None:
            raise ValueError(f"unknown order {order!r}")
        with self._db.read() as conn:
            total = conn.execute(
                f"SELECT COUNT(*) FROM notebooks n WHERE {clause}",
                args,
            ).fetchone()[0]
            rows = conn.execute(
                "SELECT n.id, n.title, n.revision, n.created_at, n.updated_at, "
                "(SELECT COUNT(*) FROM cells c WHERE c.notebook_id = n.id) AS cell_count "
                f"FROM notebooks n WHERE {clause} ORDER BY {sort} LIMIT ? OFFSET ?",
                [*args, limit, offset],
            ).fetchall()
            tags = self._tags_of(conn, [row["id"] for row in rows])
        items = tuple(
            NotebookSummary(
                row["id"],
                row["title"],
                tags[row["id"]],
                row["cell_count"],
                row["created_at"],
                row["updated_at"],
                row["revision"],
            )
            for row in rows
        )
        return items, int(total)

    def count(self, owner: str) -> int:
        with self._db.read() as conn:
            row = conn.execute("SELECT COUNT(*) FROM notebooks WHERE owner = ?", (owner,))
            return int(row.fetchone()[0])

    def delete(self, owner: str, notebook_id: str) -> bool:
        indexed = self.prepare()
        with self._db.transaction() as conn:
            owned = conn.execute(
                "SELECT 1 FROM notebooks WHERE id = ? AND owner = ?", (notebook_id, owner)
            ).fetchone()
            if owned is None:
                return False
            if indexed:
                self._drop(conn, notebook_id)
            # explicit, so nothing is orphaned even when foreign keys are switched off
            conn.execute("DELETE FROM cells WHERE notebook_id = ?", (notebook_id,))
            conn.execute("DELETE FROM notebook_tags WHERE notebook_id = ?", (notebook_id,))
            cursor = conn.execute(
                "DELETE FROM notebooks WHERE id = ? AND owner = ?", (notebook_id, owner)
            )
        return cursor.rowcount > 0

    def delete_all(self, owner: str) -> int:
        indexed = self.prepare()
        with self._db.transaction() as conn:
            mine = "SELECT id FROM notebooks WHERE owner = ?"
            if indexed:
                conn.execute(
                    "DELETE FROM notebook_search WHERE rowid IN "
                    f"(SELECT rid FROM search_keys WHERE notebook_id IN ({mine}))",
                    (owner,),
                )
                conn.execute(
                    f"DELETE FROM search_keys WHERE notebook_id IN ({mine})",
                    (owner,),
                )
            # explicit, so nothing is orphaned even when foreign keys are switched off
            conn.execute(f"DELETE FROM cells WHERE notebook_id IN ({mine})", (owner,))
            conn.execute(
                f"DELETE FROM notebook_tags WHERE notebook_id IN ({mine})",
                (owner,),
            )
            cursor = conn.execute("DELETE FROM notebooks WHERE owner = ?", (owner,))
        return int(cursor.rowcount)

    def update_header(
        self,
        notebook_id: str,
        *,
        title: str,
        tags: Sequence[str],
        metadata: Mapping[str, object],
        revision: int,
        updated_at: float,
    ) -> None:
        indexed = self.prepare()
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE notebooks SET title = ?, metadata = ?, revision = ?, updated_at = ? "
                "WHERE id = ?",
                (
                    title,
                    self._codec.dump_metadata(metadata),
                    revision,
                    updated_at,
                    notebook_id,
                ),
            )
            conn.execute("DELETE FROM notebook_tags WHERE notebook_id = ?", (notebook_id,))
            self._write_tags(conn, notebook_id, tags)
            if indexed:
                self._put(conn, notebook_id, "", " ".join((title, *tags)), "title")

    def touch(self, notebook_id: str, *, revision: int, updated_at: float) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE notebooks SET revision = ?, updated_at = ? WHERE id = ?",
                (revision, updated_at, notebook_id),
            )

    # -- cells ----------------------------------------------------------------------
    def cell_ids(self, notebook_id: str) -> tuple[str, ...]:
        with self._db.read() as conn:
            rows = conn.execute(
                "SELECT id FROM cells WHERE notebook_id = ? ORDER BY position", (notebook_id,)
            ).fetchall()
        return tuple(row["id"] for row in rows)

    def get_cell(self, notebook_id: str, cell_id: str) -> Cell | None:
        with self._db.read() as conn:
            row = conn.execute(
                "SELECT * FROM cells WHERE notebook_id = ? AND id = ?", (notebook_id, cell_id)
            ).fetchone()
        return None if row is None else self._cell_from(row)

    def insert_cell(self, notebook_id: str, cell: Cell) -> None:
        indexed = self.prepare()
        with self._db.transaction() as conn:
            end = conn.execute(
                "SELECT COALESCE(MAX(position), -1) + 1 FROM cells WHERE notebook_id = ?",
                (notebook_id,),
            ).fetchone()[0]
            self._insert_cell(conn, notebook_id, cell, end)
            if indexed:
                self._put(conn, notebook_id, cell.id, cell.source, str(cell.kind))

    def save_cell(self, notebook_id: str, cell: Cell) -> bool:
        indexed = self.prepare()
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "UPDATE cells SET kind = ?, source = ?, mode = ?, json_output = ?, "
                "execution_count = ?, outputs = ?, last_run = ?, metadata = ? "
                "WHERE notebook_id = ? AND id = ?",
                (
                    str(cell.kind),
                    cell.source,
                    str(cell.mode),
                    int(cell.json_output),
                    cell.execution_count,
                    self._codec.dump_outputs(cell.outputs),
                    self._codec.dump_last_run(cell.last_run),
                    self._codec.dump_metadata(cell.metadata),
                    notebook_id,
                    cell.id,
                ),
            )
            if indexed and cursor.rowcount > 0:
                self._put(conn, notebook_id, cell.id, cell.source, str(cell.kind))
        return cursor.rowcount > 0

    def delete_cell(self, notebook_id: str, cell_id: str) -> bool:
        indexed = self.prepare()
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM cells WHERE notebook_id = ? AND id = ?", (notebook_id, cell_id)
            )
            if indexed:
                self._drop(conn, notebook_id, cell_id)
        return cursor.rowcount > 0

    def set_order(self, notebook_id: str, cell_ids: Sequence[str]) -> None:
        with self._db.transaction() as conn:
            conn.executemany(
                "UPDATE cells SET position = ? WHERE notebook_id = ? AND id = ?",
                [(position, notebook_id, cell_id) for position, cell_id in enumerate(cell_ids)],
            )

    def content_bytes(self, notebook_id: str) -> int:
        with self._db.read() as conn:
            return int(
                conn.execute(
                    "SELECT COALESCE(SUM(LENGTH(CAST(source AS BLOB))), 0) FROM cells "
                    "WHERE notebook_id = ?",
                    (notebook_id,),
                ).fetchone()[0]
            )

    def record_run(
        self,
        notebook_id: str,
        cell_id: str,
        *,
        expected_source: str,
        outputs: Sequence[Output],
        last_run: LastRun,
    ) -> Cell | None:
        """Save a run, but only if the cell still holds the code that ran. Numbering the run
        and saving it happen together, so two runs never get the same execution count."""
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT 1 FROM cells WHERE notebook_id = ? AND id = ? AND source = ?",
                (notebook_id, cell_id, expected_source),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE notebooks SET exec_counter = exec_counter + 1, updated_at = ? WHERE id = ?",
                (last_run.ran_at, notebook_id),
            )
            counter = conn.execute(
                "SELECT exec_counter FROM notebooks WHERE id = ?", (notebook_id,)
            ).fetchone()[0]
            conn.execute(
                "UPDATE cells SET execution_count = ?, outputs = ?, last_run = ? "
                "WHERE notebook_id = ? AND id = ?",
                (
                    counter,
                    self._codec.dump_outputs(outputs),
                    self._codec.dump_last_run(last_run),
                    notebook_id,
                    cell_id,
                ),
            )
        return self.get_cell(notebook_id, cell_id)

    def clear_outputs(self, notebook_id: str, cell_id: str | None, *, updated_at: float) -> int:
        """Clear what cells have saved. Returns how many cells *had* something to clear: a cell
        with no output is left alone, not counted, and does not touch the notebook's time."""
        has_something = "(outputs != '[]' OR last_run IS NOT NULL OR execution_count IS NOT NULL)"
        with self._db.transaction() as conn:
            if cell_id is None:
                cursor = conn.execute(
                    "UPDATE cells SET outputs = '[]', last_run = NULL, execution_count = NULL "
                    f"WHERE notebook_id = ? AND {has_something}",
                    (notebook_id,),
                )
            else:
                cursor = conn.execute(
                    "UPDATE cells SET outputs = '[]', last_run = NULL, execution_count = NULL "
                    f"WHERE notebook_id = ? AND id = ? AND {has_something}",
                    (notebook_id, cell_id),
                )
            if cursor.rowcount:
                conn.execute(
                    "UPDATE notebooks SET updated_at = ? WHERE id = ?", (updated_at, notebook_id)
                )
        return int(cursor.rowcount)

    # -- tags and search ------------------------------------------------------------
    def tags(self, owner: str) -> tuple[TagCount, ...]:
        with self._db.read() as conn:
            rows = conn.execute(
                "SELECT t.tag, COUNT(*) AS n FROM notebook_tags t "
                "JOIN notebooks n ON n.id = t.notebook_id WHERE n.owner = ? "
                "GROUP BY t.tag ORDER BY n DESC, t.tag",
                (owner,),
            ).fetchall()
        return tuple(TagCount(row["tag"], row["n"]) for row in rows)

    def search(
        self,
        owner: str,
        query: str,
        *,
        tag: str | None,
        kind: str | None,
        limit: int,
    ) -> tuple[SearchHit, ...]:
        """Ranked full-text search when the index is available and every word has a letter or
        digit in it; otherwise the substring scan (punctuation such as ``=>`` cannot be
        tokenised, and a SQLite without FTS5 has no index)."""
        words = query.split()
        if words and all(any(ch.isalnum() for ch in w) for w in words) and self.prepare():
            return self._search_indexed(owner, words, tag=tag, kind=kind, limit=limit)
        return self._search_scan(owner, query, tag=tag, kind=kind, limit=limit)

    def _search_indexed(
        self, owner: str, words: Sequence[str], *, tag: str | None, kind: str | None, limit: int
    ) -> tuple[SearchHit, ...]:
        match = match_expression(words)
        tag_clause = (
            " AND EXISTS (SELECT 1 FROM notebook_tags t WHERE t.notebook_id = n.id AND t.tag = ?)"
            if tag
            else ""
        )
        tag_args = [tag] if tag else []
        hits: list[SearchHit] = []
        with self._db.read() as conn:
            if kind is None:
                rows = conn.execute(
                    "SELECT n.id, n.title FROM notebook_search "
                    "JOIN search_keys k ON k.rid = notebook_search.rowid "
                    "JOIN notebooks n ON n.id = k.notebook_id "
                    f"WHERE notebook_search MATCH ? AND k.cell_id = '' AND n.owner = ?{tag_clause} "
                    "ORDER BY bm25(notebook_search), n.updated_at DESC, n.id LIMIT ?",
                    [match, owner, *tag_args, limit],
                ).fetchall()
                hits += [SearchHit(r["id"], r["title"], "title") for r in rows]
            room = limit - len(hits)
            if room > 0:
                kind_clause = " AND notebook_search.kind = ?" if kind else ""
                rows = conn.execute(
                    "SELECT n.id AS nid, n.title, k.cell_id AS id, c.position, c.kind, "
                    "notebook_search.text AS source FROM notebook_search "
                    "JOIN search_keys k ON k.rid = notebook_search.rowid "
                    "JOIN notebooks n ON n.id = k.notebook_id "
                    "JOIN cells c ON c.notebook_id = k.notebook_id AND c.id = k.cell_id "
                    f"WHERE notebook_search MATCH ? AND k.cell_id <> '' AND n.owner = ?"
                    f"{kind_clause}{tag_clause} "
                    "ORDER BY bm25(notebook_search), n.updated_at DESC, n.id, c.position LIMIT ?",
                    [match, owner, *([kind] if kind else []), *tag_args, room],
                ).fetchall()
                for row in rows:
                    line, snippet = snippet_for(row["source"], words)
                    hits.append(
                        SearchHit(
                            row["nid"],
                            row["title"],
                            "cell",
                            row["id"],
                            row["position"],
                            CellType(row["kind"]),
                            line,
                            snippet,
                        )
                    )
        return tuple(hits)

    def _search_scan(
        self, owner: str, query: str, *, tag: str | None, kind: str | None, limit: int
    ) -> tuple[SearchHit, ...]:
        words = query.split()
        tag_clause = (
            " AND EXISTS (SELECT 1 FROM notebook_tags t WHERE t.notebook_id = n.id AND t.tag = ?)"
            if tag
            else ""
        )
        tag_args = [tag] if tag else []
        hits: list[SearchHit] = []
        with self._db.read() as conn:
            if not words:  # only a tag: list the notebooks that carry it
                rows = conn.execute(
                    f"SELECT n.id, n.title FROM notebooks n WHERE n.owner = ?{tag_clause} "
                    "ORDER BY n.updated_at DESC, n.id LIMIT ?",
                    [owner, *tag_args, limit],
                ).fetchall()
                return tuple(SearchHit(r["id"], r["title"], "tag") for r in rows)

            if kind is None:
                like = " AND ".join("n.title LIKE ? ESCAPE '\\'" for _ in words)
                rows = conn.execute(
                    "SELECT n.id, n.title FROM notebooks n "
                    f"WHERE n.owner = ? AND {like}{tag_clause} "
                    "ORDER BY n.updated_at DESC, n.id LIMIT ?",
                    [owner, *[like_pattern(w) for w in words], *tag_args, limit],
                ).fetchall()
                hits += [SearchHit(r["id"], r["title"], "title") for r in rows]

            room = limit - len(hits)
            if room > 0:
                like = " AND ".join("c.source LIKE ? ESCAPE '\\'" for _ in words)
                kind_clause = " AND c.kind = ?" if kind else ""
                rows = conn.execute(
                    "SELECT n.id AS nid, n.title, c.id, c.position, c.kind, c.source "
                    "FROM cells c JOIN notebooks n ON n.id = c.notebook_id "
                    f"WHERE n.owner = ? AND {like}{kind_clause}{tag_clause} "
                    "ORDER BY n.updated_at DESC, n.id, c.position LIMIT ?",
                    [
                        owner,
                        *[like_pattern(w) for w in words],
                        *([kind] if kind else []),
                        *tag_args,
                        room,
                    ],
                ).fetchall()
                for row in rows:
                    line, snippet = snippet_for(row["source"], words)
                    hits.append(
                        SearchHit(
                            row["nid"],
                            row["title"],
                            "cell",
                            row["id"],
                            row["position"],
                            CellType(row["kind"]),
                            line,
                            snippet,
                        )
                    )
        return tuple(hits)

    def stats(self) -> NotebooksStats:
        with self._db.read() as conn:
            notebooks = conn.execute("SELECT COUNT(*) FROM notebooks").fetchone()[0]
            cells = conn.execute("SELECT COUNT(*) FROM cells").fetchone()[0]
        return NotebooksStats(int(notebooks), int(cells))

    # -- helpers --------------------------------------------------------------------
    def _insert_cell(
        self, conn: sqlite3.Connection, notebook_id: str, cell: Cell, position: int
    ) -> None:
        conn.execute(
            "INSERT INTO cells (notebook_id, id, position, kind, source, mode, json_output, "
            "execution_count, outputs, last_run, metadata) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                notebook_id,
                cell.id,
                position,
                str(cell.kind),
                cell.source,
                str(cell.mode),
                int(cell.json_output),
                cell.execution_count,
                self._codec.dump_outputs(cell.outputs),
                self._codec.dump_last_run(cell.last_run),
                self._codec.dump_metadata(cell.metadata),
            ),
        )

    @staticmethod
    def _write_tags(conn: sqlite3.Connection, notebook_id: str, tags: Sequence[str]) -> None:
        conn.executemany(
            "INSERT INTO notebook_tags (notebook_id, tag) VALUES (?, ?)",
            [(notebook_id, tag) for tag in tags],
        )

    @staticmethod
    def _tags_of(conn: sqlite3.Connection, ids: Sequence[str]) -> dict[str, tuple[str, ...]]:
        found: dict[str, list[str]] = {nid: [] for nid in ids}
        if ids:
            marks = ", ".join("?" for _ in ids)
            rows = conn.execute(
                f"SELECT notebook_id, tag FROM notebook_tags WHERE notebook_id IN ({marks}) "
                "ORDER BY tag",
                list(ids),
            ).fetchall()
            for row in rows:
                found[row["notebook_id"]].append(row["tag"])
        return {nid: tuple(tags) for nid, tags in found.items()}

    def _header_from(self, row: sqlite3.Row, tags: tuple[str, ...]) -> NotebookHeader:
        return NotebookHeader(
            id=row["id"],
            owner=row["owner"],
            title=row["title"],
            tags=tags,
            metadata=self._codec.load_metadata(row["metadata"]),
            revision=row["revision"],
            execution_counter=row["exec_counter"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            cell_count=row["cell_count"],
        )


def _fold(text: str) -> str:
    """Lower-case and strip accents *one character at a time*, so the result has the same
    length as ``text`` and a position found in it is a position in the original."""
    return "".join(unicodedata.normalize("NFD", ch)[0].lower() for ch in text)


def snippet_for(source: str, words: Sequence[str]) -> tuple[int, str]:
    """``(1-based line, short excerpt)`` around the first place a search word appears."""
    folded = _fold(source)
    positions = [folded.find(_fold(word)) for word in words]
    found = [p for p in positions if p >= 0]
    start = min(found) if found else 0
    line = source.count("\n", 0, start) + 1
    lo, hi = max(0, start - _SNIPPET_RADIUS), min(len(source), start + _SNIPPET_RADIUS)
    text = re.sub(r"\s+", " ", source[lo:hi]).strip()
    return line, ("…" if lo > 0 else "") + text + ("…" if hi < len(source) else "")
