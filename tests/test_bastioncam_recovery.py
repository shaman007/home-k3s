"""Guard interrupted-row recovery and replacement writes against data loss."""

import importlib.util
import json
from pathlib import Path
import re
import sqlite3
from types import SimpleNamespace
import unittest
import hashlib
import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "recovery", ROOT / "tools/ollama/bastioncam_enricher.py"
)
recovery = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(recovery)


class RecoveryTest(unittest.TestCase):
    """Exercise Recovery behavior."""

    def setUp(self):
        """Create isolated fixtures for each test."""
        self.calls = []
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute(
            (
                "CREATE TABLE segments(id INTEGER PRIMARY "
                "KEY,status,summary,embedding,error,source_text)"
            )
        )
        self.db.executemany(
            "INSERT INTO segments VALUES(?,?,?,?,?,?)",
            [
                (1, "processing", None, None, None, "source"),
                (2, "done", "old", "[1]", None, "source"),
                (3, "processing", "partial", None, None, "source"),
                (4, "pending", None, None, None, "source"),
            ],
        )
        self.db.commit()

    def tearDown(self):
        """Release the resources owned by this test."""
        self.db.close()

    def llm(self, model="qwen3.5:4b", summary="Valid summary", vector=None, race=False):
        """Build an inference stub preserving payloads and optional concurrent writes."""
        self.calls = []

        def post(_url, endpoint, payload):
            self.calls.append((endpoint, payload))
            if endpoint == "/api/generate":
                return {"model": model, "response": json.dumps({"summary": summary})}
            if race:
                self.db.execute("UPDATE segments SET summary='concurrent' WHERE id=2")
                self.db.commit()
            return {"embeddings": [vector if vector is not None else [0.1] * 768]}

        return SimpleNamespace(
            post=post, SUMMARY_SCHEMA={"type": "object"}, META_SUMMARY=re.compile("^I need to")
        )

    def retry(self, llm):
        """Recover the selected completed fixture with explicit model settings."""
        args = SimpleNamespace(
            retry_ids=[2], chat_model="qwen3.5:4b", embed_model="nomic-embed-text", url="adapter"
        )
        recovery.retry_completed(self.db, llm, args)

    def test_only_empty_processing_rows_recovered_and_idempotent(self):
        """Verify only empty processing rows recovered and idempotent."""
        self.assertEqual(recovery.recover_interrupted(self.db), 1)
        self.assertEqual(recovery.recover_interrupted(self.db), 0)
        self.assertEqual(
            [r[0] for r in self.db.execute("SELECT status FROM segments ORDER BY id")],
            ["retry", "done", "processing", "pending"],
        )

    def test_replacement_requires_qwen_and_valid_embedding(self):
        """Verify replacement requires qwen and valid embedding."""
        for llm in [
            self.llm(model="gpt-oss:20b"),
            self.llm(vector=[float("nan")] * 768),
            self.llm(summary=42),
        ]:
            with self.assertRaises(ValueError):
                self.retry(llm)
            self.assertEqual(
                self.db.execute("SELECT summary FROM segments WHERE id=2").fetchone()[0], "old"
            )

    def test_concurrent_result_is_preserved(self):
        """Verify concurrent result is preserved."""
        with self.assertRaises(RuntimeError):
            self.retry(self.llm(race=True))
        self.assertEqual(
            self.db.execute("SELECT summary FROM segments WHERE id=2").fetchone()[0], "concurrent"
        )

    def test_primary_json_context_and_unchanged_embedding_model(self):
        """Verify primary json context and unchanged embedding model."""
        self.retry(self.llm())
        payload = self.calls[0][1]
        self.assertIs(payload["think"], False)
        self.assertEqual(payload["options"]["num_ctx"], 32768)
        self.assertEqual(self.calls[1][1]["model"], "nomic-embed-text")
        row = self.db.execute("SELECT * FROM segments WHERE id=2").fetchone()
        self.assertEqual(row["status"], "done")
        self.assertEqual(len(json.loads(row["embedding"])), 768)
        self.assertEqual(row["source_text"], "source")

    def test_startup_is_exclusive_and_generated_source_matches(self):
        """Verify startup is exclusive and generated source matches."""
        deployment = yaml.safe_load((ROOT / "bastioncam/deployment-bastioncam.yaml").read_text())
        self.assertEqual(deployment["spec"]["replicas"], 1)
        self.assertEqual(deployment["spec"]["strategy"]["type"], "Recreate")
        template = deployment["spec"]["template"]
        containers = {c["name"]: c for c in template["spec"]["containers"]}
        self.assertNotIn("command", containers["server"])
        self.assertEqual(
            containers["enricher"]["command"], ["python", "-B", "/opt/enricher/startup.py"]
        )
        source = (ROOT / "tools/ollama/bastioncam_enricher.py").read_text()
        config = yaml.safe_load((ROOT / "bastioncam/config-map-enricher-startup.yaml").read_text())
        self.assertEqual(config["data"]["startup.py"], source)
        self.assertEqual(
            template["metadata"]["annotations"]["checksum/enricher-startup"],
            hashlib.sha256(source.encode()).hexdigest(),
        )


if __name__ == "__main__":
    unittest.main()
