"""Migration 020 — personal API keys get a scope.

A key made before MCP could write only ever read; from now on a key is made
either to read or to read and write (app/api_keys.py). The column is added
with 'read' as its default, so every existing key keeps exactly the rights
it had.

The api_keys table itself comes from startup create_all, which runs after
the migrations: on a database that has no such table yet there is nothing to
alter, the table is created with the column, and the migration still counts
as applied.

Idempotent, ADD COLUMN only.

Run:  uv run python scripts/migrate_020_api_key_scope.py [path-to-db]
"""

import sqlite3
import sys
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "kollepedia.db"


def migrate(db: Path) -> str:
    con = sqlite3.connect(db)
    try:
        columns = [row[1] for row in con.execute("PRAGMA table_info(api_keys)")]
        if not columns:
            return "no api_keys table yet"
        if "scope" in columns:
            return "already there"
        con.execute("ALTER TABLE api_keys ADD COLUMN scope VARCHAR(16) NOT NULL DEFAULT 'read'")
        con.commit()
        return "added"
    finally:
        con.close()


if __name__ == "__main__":
    db = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_DB
    print(f"Migrating {db} ...")
    print(f"Done: api_keys.scope {migrate(db)}")
