"""The notebooks schema, as migrations registered with the database extension.

Never edit one that has shipped: add the next version instead (the runner refuses edits).
"""

from __future__ import annotations

from arche.ext.database import Migration

MODULE = "nixstudio.notebooks"

MIGRATIONS = (
    Migration(
        1,
        "notebooks, cells and tags",
        """
        CREATE TABLE notebooks (
            id           TEXT    PRIMARY KEY,
            owner        TEXT    NOT NULL,
            title        TEXT    NOT NULL,
            metadata     TEXT    NOT NULL DEFAULT '{}',
            revision     INTEGER NOT NULL DEFAULT 1,
            exec_counter INTEGER NOT NULL DEFAULT 0,
            created_at   REAL    NOT NULL,
            updated_at   REAL    NOT NULL
        );
        CREATE INDEX notebooks_by_owner ON notebooks (owner, updated_at DESC);

        CREATE TABLE cells (
            notebook_id     TEXT    NOT NULL REFERENCES notebooks (id) ON DELETE CASCADE,
            id              TEXT    NOT NULL,
            position        INTEGER NOT NULL,
            kind            TEXT    NOT NULL CHECK (kind IN ('markdown', 'nix', 'bash')),
            source          TEXT    NOT NULL,
            mode            TEXT    NOT NULL DEFAULT 'eval' CHECK (mode IN ('eval', 'instantiate')),
            json_output     INTEGER NOT NULL DEFAULT 0,
            execution_count INTEGER,
            outputs         TEXT    NOT NULL DEFAULT '[]',
            last_run        TEXT,
            metadata        TEXT    NOT NULL DEFAULT '{}',
            PRIMARY KEY (notebook_id, id)
        );
        CREATE INDEX cells_in_order ON cells (notebook_id, position);

        CREATE TABLE notebook_tags (
            notebook_id TEXT NOT NULL REFERENCES notebooks (id) ON DELETE CASCADE,
            tag         TEXT NOT NULL,
            PRIMARY KEY (notebook_id, tag)
        );
        CREATE INDEX notebook_tags_by_tag ON notebook_tags (tag);
        """,
    ),
)
