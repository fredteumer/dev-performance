import os
import shutil

import typer

from devperf import config, db
from devperf.ui import console, drawer, err

app = drawer("🗄️ Create, migrate and open the local SQLite database.")


def _apply(conn) -> None:
    applied = db.migrate(conn)
    for version in applied:
        console.print(f"🗃️ applied {version}")
    if not applied:
        console.print("✅ schema already up to date")


@app.command()
def init() -> None:
    """Create the database (if needed) and apply the schema. Safe to re-run."""
    path = config.db_path()
    existed = path.exists()
    conn = db.connect(path)
    console.print(f"🗄️ {'using' if existed else 'created'} {path}", soft_wrap=True)
    _apply(conn)
    console.print("✅ database ready")


@app.command()
def migrate() -> None:
    """Apply pending 🗃️ migrations."""
    path = config.db_path()
    if not path.exists():
        err.print(f"❌ no database at {path} — run: devperf db init")
        raise typer.Exit(code=1)
    _apply(db.connect(path))


@app.command()
def shell() -> None:
    """Open sqlite3 on the database for ad-hoc queries."""
    path = config.db_path()
    if not path.exists():
        err.print(f"❌ no database at {path} — run: devperf db init")
        raise typer.Exit(code=1)
    sqlite = shutil.which("sqlite3")
    if not sqlite:
        err.print("❌ sqlite3 not found on PATH")
        raise typer.Exit(code=1)
    os.execv(sqlite, [sqlite, "-box", str(path)])
