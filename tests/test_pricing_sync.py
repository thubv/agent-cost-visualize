import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from agent_cost import pricing_sync
from agent_cost.pricing_sync import SyncError, parse_fast_table, parse_model_table, sync

ROOT = Path(__file__).resolve().parent.parent
PAGE = (ROOT / "tests" / "fixtures" / "pricing_page.md").read_text(encoding="utf-8")
TODAY = "2026-12-09"


def base_data(models: dict) -> dict:
    return {
        "source": "old",
        "unit": "USD per 1M tokens",
        "cache_write_5m_multiplier": 1.25,
        "cache_write_1h_multiplier": 2.0,
        "default_cache_read_multiplier": 0.1,
        "successors": {"claude-opus-5": "claude-opus-5-5"},
        "light_model": "claude-sonnet-5-5",
        "models": models,
    }


def replace_row(page: str, starts_with: str, new_row: str) -> str:
    lines = [new_row if line.startswith(starts_with) else line for line in page.splitlines()]
    return "\n".join(lines)


class ParseTest(unittest.TestCase):
    def test_model_table(self):
        rows = {(row.model, row.tier): row for row in parse_model_table(PAGE)}
        opus = rows[("claude-opus-5-5", None)].prices
        self.assertEqual(opus, {"input": 4.0, "cache_write_5m": 5.0, "cache_write_1h": 8.0, "cache_read": 0.2, "output": 20.0})
        self.assertEqual(rows[("claude-mythos-5-2", None)].prices["input"], 8.0)
        self.assertEqual(rows[("claude-opus-4-1", None)].prices["output"], 75.0)
        self.assertEqual(rows[("claude-sonnet-5", None)].prices["input"], 2.0)
        long = rows[("claude-haiku-5-5", "long")]
        self.assertEqual((long.threshold, long.prices["input"], long.prices["output"]), (100000, 0.5, 2.5))

    def test_fast_table(self):
        self.assertEqual(parse_fast_table(PAGE), {
            "claude-fable-5-2": (16.0, 80.0), "claude-mythos-5-2": (16.0, 80.0),
            "claude-opus-5-5": (8.0, 40.0), "claude-opus-5": (10.0, 50.0),
        })

    def test_missing_table_fails(self):
        with self.assertRaisesRegex(SyncError, "model pricing"):
            parse_model_table(PAGE.replace("## Model pricing", "## Something else"))

    def test_empty_table_fails(self):
        header_only = "\n".join(line for line in PAGE.splitlines() if not line.startswith("| Claude"))
        with self.assertRaisesRegex(SyncError, "rỗng"):
            parse_model_table(header_only)

    def test_unreadable_price_fails(self):
        page = replace_row(PAGE, "| Claude Opus 5.5 |", "| Claude Opus 5.5 | contact sales | $5 / MTok | $8 / MTok | $0.20 / MTok | $20 / MTok |")
        with self.assertRaisesRegex(SyncError, "contact sales"):
            parse_model_table(page)


class SyncTest(unittest.TestCase):
    def test_updates_prices_and_keeps_other_fields(self):
        data = base_data({
            "claude-opus-5-5": {"input": 5.0, "output": 25.0, "note": "keep"},
            "claude-legacy-1": {"input": 1.0, "output": 2.0},
        })
        updated, notes = sync(data, PAGE, TODAY)
        self.assertEqual(updated["models"]["claude-opus-5-5"], {"input": 4.0, "output": 20.0, "note": "keep", "cache_read": 0.2, "fast_multiplier": 2.0})
        self.assertEqual(updated["models"]["claude-legacy-1"], {"input": 1.0, "output": 2.0})
        self.assertEqual(updated["models"]["claude-haiku-5-5"], {"input": 0.1, "output": 0.5, "long_context": {"threshold": 100000, "input": 0.5, "output": 2.5}})
        self.assertNotIn("cache_read", updated["models"]["claude-opus-5"])
        self.assertEqual(updated["source"], f"{pricing_sync.PAGE_URL} (fetched {TODAY})")
        for key in ("unit", "successors", "light_model", "cache_write_5m_multiplier"):
            self.assertEqual(updated[key], data[key])
        self.assertTrue(any("claude-legacy-1" in note for note in notes))
        self.assertEqual(data["models"]["claude-opus-5-5"]["input"], 5.0)

    def test_no_change_keeps_source(self):
        current, _ = sync(base_data({"claude-opus-5-5": {"input": 4.0, "output": 20.0}}), PAGE, TODAY)
        again, _ = sync(current, PAGE, "2027-01-01")
        self.assertIs(again, current)

    def test_inconsistent_cache_write_fails(self):
        page = replace_row(PAGE, "| Claude Opus 5.5 |", "| Claude Opus 5.5 | $4 / MTok | $6 / MTok | $8 / MTok | $0.20 / MTok | $20 / MTok |")
        with self.assertRaisesRegex(SyncError, "cache_write_5m"):
            sync(base_data({"claude-opus-5-5": {"input": 4.0, "output": 20.0}}), page, TODAY)

    def test_too_few_known_models_fails(self):
        models = {f"claude-gone-{i}": {"input": 1.0, "output": 2.0} for i in range(30)}
        with self.assertRaisesRegex(SyncError, "khớp"):
            sync(base_data(models), PAGE, TODAY)


class MainTest(unittest.TestCase):
    def run_main(self, page_text: str, data: dict) -> tuple[int, str]:
        with tempfile.TemporaryDirectory() as tmp:
            pricing, page = Path(tmp) / "pricing.json", Path(tmp) / "page.md"
            original = json.dumps(data)
            pricing.write_text(original, encoding="utf-8")
            page.write_text(page_text, encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = pricing_sync.main(["--file", str(pricing), "--page", str(page), "--today", TODAY])
            return code, pricing.read_text(encoding="utf-8")

    def test_parse_error_does_not_overwrite(self):
        data = base_data({"claude-opus-5-5": {"input": 5.0, "output": 25.0}})
        code, written = self.run_main("<html>maintenance</html>", data)
        self.assertEqual(code, 1)
        self.assertEqual(written, json.dumps(data))

    def test_writes_update(self):
        code, written = self.run_main(PAGE, base_data({"claude-opus-5-5": {"input": 5.0, "output": 25.0}}))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(written)["models"]["claude-opus-5-5"]["input"], 4.0)


if __name__ == "__main__":
    unittest.main()
