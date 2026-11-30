#!/usr/bin/env python3
"""Pinned-image compatibility wrapper; retire when Bastioncam implements these guards.

Startup recovery requires the Deployment's single replica and Recreate strategy.
Explicit retries preserve existing results until replacement inference succeeds.
"""

import functools
import importlib
import json
import logging
import math


def recover_interrupted(db):
    """Requeue only interrupted rows without a summary or embedding."""
    changed = db.execute("""UPDATE segments SET status='retry',error=NULL
        WHERE status='processing' AND summary IS NULL AND embedding IS NULL""").rowcount
    db.commit()
    return changed


def generate_summary(llm, base_url, model, prompt, max_tokens, *, require_primary=False):
    """Require a final structured summary without reasoning or meta commentary."""
    # The bound llm module extends the pinned upstream five-argument callback.
    # pylint: disable=too-many-arguments
    response = llm.post(
        base_url,
        "/api/generate",
        {
            "model": model,
            "prompt": prompt
            + (
                "\n\nReturn JSON with the summary field only. Do not include "
                "reasoning or a preamble."
            ),
            "stream": False,
            "think": False,
            "format": llm.SUMMARY_SCHEMA,
            "options": {"temperature": 0.1, "num_predict": max_tokens, "num_ctx": 32768},
        },
    )
    if require_primary and response.get("model") != "qwen3.5:4b":
        raise ValueError("Targeted recovery requires Qwen3.5 4B")
    value = json.loads(response.get("response", "{}"))
    summary = value.get("summary")
    if (
        not isinstance(summary, str)
        or not summary.strip()
        or llm.META_SUMMARY.search(summary)
        or "<think>" in summary
        or "</think>" in summary
    ):
        raise ValueError("Invalid final summary")
    return summary.strip()


def retry_completed(db, llm, args):
    """Replace only the explicit recovered rows, using optimistic concurrency checks."""
    ids = args.retry_ids
    if (
        len(set(ids)) != len(ids)
        or args.chat_model != "qwen3.5:4b"
        or args.embed_model != "nomic-embed-text"
    ):
        raise ValueError("Unexpected recovery configuration")
    rows = []
    for row_id in ids:
        row = db.execute("SELECT * FROM segments WHERE id=?", (row_id,)).fetchone()
        if row is None or row["status"] != "done" or not row["summary"] or not row["embedding"]:
            raise ValueError("All retry targets must have completed recovery first")
        rows.append(row)
    for row in rows:
        prompt = (
            "You are indexing terminal history. Summarize one work episode in English. "
            "Include the goal, commands, projects and files, significant errors, and outcome. "
            "Do not narrate the interface or invent facts. Use one compact paragraph.\n\n"
            + row["source_text"]
        )
        summary = generate_summary(
            llm, args.url, args.chat_model, prompt, 400, require_primary=True
        )
        vectors = llm.post(
            args.url,
            "/api/embed",
            {"model": args.embed_model, "input": summary + "\n" + row["source_text"][-6000:]},
        ).get("embeddings", [])
        if (
            len(vectors) != 1
            or len(vectors[0]) != 768
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in vectors[0])
        ):
            raise ValueError("Invalid nomic embedding")
        changed = db.execute(
            """UPDATE segments SET summary=?,embedding=?,error=NULL
            WHERE id=? AND status='done' AND source_text=? AND summary=? AND embedding=?""",
            (
                summary,
                json.dumps(vectors[0]),
                row["id"],
                row["source_text"],
                row["summary"],
                row["embedding"],
            ),
        ).rowcount
        if changed != 1:
            db.rollback()
            raise RuntimeError("Concurrent row change; result not replaced")
        db.commit()
        print(
            json.dumps(
                {
                    "id": row["id"],
                    "status": "done",
                    "model": "qwen3.5:4b",
                    "think": False,
                    "num_ctx": 32768,
                    "summary_chars": len(summary),
                    "embedding_dimensions": 768,
                }
            ),
            flush=True,
        )


def main():
    """Load the pinned image application and run its exclusive enricher."""
    # These modules belong to the pinned application image, not this repository.
    cli = importlib.import_module("bastioncam.cli")
    llm = importlib.import_module("bastioncam.llm")
    connect = importlib.import_module("bastioncam.db").connect

    parser = cli.parser()
    parser.add_argument("--retry-ids", nargs="+", type=int)
    args = parser.parse_args()
    if args.command != "enrich-loop":
        parser.error("This wrapper is only for the exclusive enricher")
    logging.basicConfig(level=logging.INFO)
    db = connect(args.db)
    try:
        if args.retry_ids:
            retry_completed(db, llm, args)
            return
        count = recover_interrupted(db)
        logging.info("Recovered %d interrupted empty enrichment rows", count)
    finally:
        db.close()
    # Leave llm.post intact: period-summary dispatch compares its function identity.
    llm.generate_summary = functools.partial(generate_summary, llm)
    llm.enrich_loop(
        args.db, args.url, args.chat_model, args.embed_model, args.interval, args.settle, args.batch
    )


if __name__ == "__main__":
    main()
