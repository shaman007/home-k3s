#!/usr/bin/env python3
"""Inspect or requeue explicitly selected interrupted Bastioncam rows; no source text output."""

import argparse
import json
import sqlite3


def main():
    """Inspect selected rows or atomically requeue empty interrupted results."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    parser.add_argument("--ids", nargs="+", type=int, required=True)
    parser.add_argument("--requeue", action="store_true")
    args = parser.parse_args()
    if len(args.ids) != len(set(args.ids)):
        parser.error("IDs must be unique")
    db = sqlite3.connect("file:" + args.db + ("?mode=rw" if args.requeue else "?mode=ro"), uri=True)
    db.row_factory = sqlite3.Row
    if args.requeue:
        db.execute("BEGIN IMMEDIATE")
    rows = [
        row
        for row_id in sorted(args.ids)
        for row in db.execute(
            "SELECT id,status,created_at,summary IS NOT NULL AS has_summary,"
            "embedding IS NOT NULL AS has_embedding FROM segments WHERE id=?",
            (row_id,),
        )
    ]
    if len(rows) != len(args.ids):
        raise RuntimeError("Requested row set changed; no recovery committed")
    if args.requeue:
        if any(
            row["status"] != "processing" or row["has_summary"] or row["has_embedding"]
            for row in rows
        ):
            raise RuntimeError("Only empty interrupted processing rows may be recovered")
        changed = sum(
            db.execute(
                "UPDATE segments SET status='retry',"
                "error='Recovered interrupted enrichment; retry with configured worker' "
                "WHERE id=? AND status='processing' AND summary IS NULL AND embedding IS NULL",
                (row_id,),
            ).rowcount
            for row_id in args.ids
        )
        if changed != len(args.ids):
            raise RuntimeError("Concurrent state change; no recovery committed")
        db.commit()
        print(json.dumps({"requeued": changed, "ids": sorted(args.ids)}))
    else:
        print(json.dumps({"rows": [dict(row) for row in rows]}))
    db.close()


if __name__ == "__main__":
    main()
