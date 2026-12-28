import sqlite3
from contextlib import closing
from pathlib import Path
from library_store import Library


def migrate(source, target):
    """Explicit offline copy of a trusted old Core database into a new data directory."""
    with closing(
        sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)
    ) as src:
        target.touch(exist_ok=False)
        try:
            with closing(sqlite3.connect(target)) as dst:
                src.backup(dst)
                if dst.execute("pragma integrity_check").fetchone() != ("ok",):
                    raise ValueError("Bad database")
            Library(target).run({"op": "list"})
            with closing(sqlite3.connect(target)) as dst:
                if dst.execute(
                    "select 1 from documents where automatic not in (0,1,2) or automatic is null or chat not in (0,1) or chat is null"
                ).fetchone():
                    raise ValueError("Unknown permissions")
        except Exception:
            target.unlink(missing_ok=True)
            raise


if __name__ == "__main__":
    source = Path(input("Trusted old Core library.sqlite path: ").strip().strip('"'))
    target = (
        Path(input("Existing extension data directory: ").strip().strip('"'))
        / "library.sqlite"
    )
    with closing(
        sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        print("Documents:", db.execute("select count(*) from documents").fetchone()[0])
    print("Destination:", target.resolve())
    if input("Copy with existing sharing permissions? Type COPY: ") == "COPY":
        migrate(source, target)
        print("Copied. Original unchanged.")
