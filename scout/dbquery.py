"""Read-only compact query tool for the study database.

Usage: python scout/dbquery.py "SELECT ..." [--db PATH] [--limit N]
Opens the database read-only, prints at most --limit rows (default 5) as
compact JSON. Never writes; never prints more than requested.
"""
import json
import os
import sqlite3
import sys


def main(argv):
    query = None
    db_path = os.path.join("data", "study", "study.db")
    limit = 5
    i = 0
    while i < len(argv):
        if argv[i] == "--db" and i + 1 < len(argv):
            db_path = argv[i + 1]
            i += 2
        elif argv[i] == "--limit" and i + 1 < len(argv):
            limit = int(argv[i + 1])
            i += 2
        elif query is None:
            query = argv[i]
            i += 1
        else:
            raise ValueError("unexpected argument " + argv[i])
    if not query:
        raise ValueError("missing query")
    if not os.path.exists(db_path):
        print(json.dumps({"error": "database missing"}))
        return 1
    uri = "file:" + os.path.abspath(db_path).replace("\\", "/") + "?mode=ro"
    db = sqlite3.connect(uri, uri=True)
    db.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in db.execute(query).fetchmany(max(1, limit))]
        print(json.dumps(rows, default=str)[:4000])
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))