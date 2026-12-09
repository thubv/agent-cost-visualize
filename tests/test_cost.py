import json
import shutil
import subprocess
import tempfile
import unittest
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from unittest import mock

from agent_cost import config as config_module
from agent_cost.model import RoleMapper, build
from agent_cost.pricing import PriceBook, Usage
from agent_cost.scan import parse_file

ROOT = Path(__file__).resolve().parent.parent
PRICES = PriceBook.load(ROOT / "pricing.json")
CONFIG = config_module.load(Path("/nonexistent"))
CONFIG["dispatch"] = {"markers": ["tmux send-keys", "dispatch.sh"], "brief_patterns": [r"PM giao #\d+: (.*)"]}
ROLES = RoleMapper(CONFIG["roles"])


def assistant(message_id, model, output, cache_1h=0, read=0, tool_use=None, timestamp="2026-12-01T01:00:00Z", session="s1", agent=None):
    content = [{"type": "tool_use", "id": tool_use, "name": "Agent", "input": {}}] if tool_use else []
    return json.dumps({
        "type": "assistant", "requestId": "req_" + message_id, "timestamp": timestamp, "sessionId": session, "agentId": agent, "cwd": "/Users/x/workspace/demo",
        "message": {"id": message_id, "model": model, "content": content, "usage": {
            "input_tokens": 10, "cache_creation_input_tokens": cache_1h, "cache_read_input_tokens": read,
            "output_tokens": output, "cache_creation": {"ephemeral_1h_input_tokens": cache_1h, "ephemeral_5m_input_tokens": 0},
        }},
    })


class PricingTest(unittest.TestCase):
    def test_opus_components(self):
        cost = PRICES.cost("claude-opus-5-5", Usage(1_000_000, 0, 1_000_000, 1_000_000, 1_000_000))
        self.assertAlmostEqual(cost["input"], 4.0)
        self.assertAlmostEqual(cost["cache_write"], 8.0)
        self.assertAlmostEqual(cost["cache_read"], 0.20)
        self.assertAlmostEqual(cost["output"], 20.0)

    def test_fast_mode_doubles(self):
        cost = PRICES.cost("claude-opus-5-5", Usage(output=1_000_000), "fast")
        self.assertAlmostEqual(cost["output"], 40.0)

    def test_default_cache_read_multiplier(self):
        cost = PRICES.cost("claude-opus-4-8", Usage(cache_read=1_000_000))
        self.assertAlmostEqual(cost["cache_read"], 0.5)

    def test_unknown_model(self):
        self.assertIsNone(PRICES.cost("qwen-local", Usage(output=5)))


class EnterpriseTest(unittest.TestCase):
    def test_bedrock_and_vertex_ids_resolve(self):
        for model, expected in [
            ("us.anthropic.claude-haiku-4-5-20251001-v1:0", "claude-haiku-4-5"),
            ("anthropic.claude-haiku-4-5-20251001-v1:0", "claude-haiku-4-5"),
            ("us-gov.anthropic.claude-sonnet-4-6", "claude-sonnet-4-6"),
            ("global.anthropic.claude-opus-5-5[1m]", "claude-opus-5-5"),
            ("claude-haiku-4-5@20251001", "claude-haiku-4-5"),
        ]:
            self.assertEqual(PRICES.resolve(model), expected, model)

    def test_regional_endpoint_costs_ten_percent_more_than_global(self):
        usage = Usage(output=1_000_000)
        self.assertAlmostEqual(PRICES.cost("global.anthropic.claude-opus-5-5", usage)["output"], 20.0)
        self.assertAlmostEqual(PRICES.cost("claude-opus-5-5", usage)["output"], 20.0)
        self.assertAlmostEqual(PRICES.cost("eu.anthropic.claude-opus-5-5", usage)["output"], 22.0)
        self.assertAlmostEqual(PRICES.cost("us-gov.anthropic.claude-opus-5-5", usage)["output"], 22.0)

    def test_arn_needs_user_alias(self):
        arn = "arn:aws:bedrock:us-east-1:111:application-inference-profile/abc"
        self.assertIsNone(PRICES.cost(arn, Usage(output=1)))
        prices = PriceBook.load(ROOT / "pricing.json", {arn: "us.anthropic.claude-sonnet-4-6"})
        self.assertEqual(prices.resolve(arn), "claude-sonnet-4-6")
        self.assertAlmostEqual(prices.cost(arn, Usage(output=1_000_000))["output"], 16.5)

    def test_contract_discount_applies_to_every_component(self):
        prices = PriceBook.load(ROOT / "pricing.json", discount=0.25)
        cost = prices.cost("claude-opus-5-5", Usage(1_000_000, 0, 0, 0, 1_000_000))
        self.assertAlmostEqual(cost["input"], 3.0)
        self.assertAlmostEqual(cost["output"], 15.0)

    def test_user_billing_config_and_label(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"billing": {"plan": "usage", "discount": 0.15}, "model_aliases": {"arn:x": "claude-opus-5-5"}}))
            config = config_module.load(path)
            self.assertEqual(config["billing"], {"plan": "usage", "discount": 0.15})
            self.assertEqual(config["model_aliases"], {"arn:x": "claude-opus-5-5"})
            self.assertIn("15%", config_module.billing_label(config["billing"]))
            path.write_text(json.dumps({"billing": {"plan": "free"}}))
            with self.assertRaises(ValueError):
                config_module.load(path)
        self.assertEqual(CONFIG["billing"], {"plan": "api", "discount": 0})
        self.assertIn("seat", config_module.billing_label({"plan": "seat", "discount": 0}))


class RoleTest(unittest.TestCase):
    def test_rules(self):
        self.assertEqual(ROLES.role("team-dev-2"), "Dev 2")
        self.assertEqual(ROLES.role("Demo Dev 2"), "Dev 2")
        self.assertEqual(ROLES.role("Demo PM"), "PM")
        self.assertEqual(ROLES.role("Thợ 3"), "Dev 3")
        self.assertEqual(ROLES.role("team-dev-1 (fork)"), "Dev 1")
        self.assertEqual(ROLES.role(None), ROLES.untitled)


class BuildTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.projects = Path(self.tmp.name)
        folder = self.projects / "-Users-x-workspace-demo"
        subagents = folder / "s1" / "subagents"
        subagents.mkdir(parents=True)
        (folder / "s1.jsonl").write_text("\n".join([
            json.dumps({"type": "custom-title", "customTitle": "Demo PM", "sessionId": "s1"}),
            assistant("m1", "claude-opus-5-5", 100, tool_use="toolu_A"),
            assistant("m1", "claude-opus-5-5", 100, tool_use="toolu_A"),
            assistant("m2", "claude-opus-5-5", 50),
        ]))
        (subagents / "agent-aaa.jsonl").write_text("\n".join([
            assistant("m3", "claude-sonnet-5-5", 40, tool_use="toolu_B", agent="aaa"),
        ]))
        (subagents / "agent-aaa.meta.json").write_text(json.dumps({"agentType": "general-purpose", "toolUseId": "toolu_A", "model": "sonnet"}))
        (subagents / "agent-bbb.jsonl").write_text(assistant("m4", "claude-sonnet-5-5", 30, agent="bbb"))
        brief = "Sửa lỗi đăng nhập khi mất mạng, viết test tái hiện trước rồi mới sửa"
        dispatch = json.loads(assistant("m6", "claude-opus-5-5", 10, timestamp="2026-12-01T02:00:00Z"))
        dispatch["message"]["content"] = [{"type": "tool_use", "id": "toolu_S", "name": "Bash",
                                           "input": {"command": f'dispatch.sh %1 dev-1 441 "{brief}"'}}]
        with open(folder / "s1.jsonl", "a") as handle:
            handle.write("\n" + json.dumps(dispatch))
        (folder / "s2.jsonl").write_text("\n".join([
            json.dumps({"type": "custom-title", "customTitle": "team-dev-1", "sessionId": "s2"}),
            json.dumps({"type": "user", "timestamp": "2026-12-01T02:00:20Z", "sessionId": "s2",
                        "message": {"role": "user", "content": f"Bạn là session 「team-dev-1」. Đọc CLAUDE.md. PM giao #441: {brief} — Sửa code"}}),
            assistant("m7", "claude-sonnet-5-5", 10, session="s2", timestamp="2026-12-01T02:01:00Z"),
        ]))
        (folder / "s0fork.jsonl").write_text("\n".join([
            assistant("m2", "claude-opus-5-5", 50),
            assistant("m5", "claude-opus-5-5", 20, session="s0fork"),
        ]))
        (subagents / "agent-bbb.meta.json").write_text(json.dumps({"agentType": "general-purpose", "toolUseId": "toolu_B"}))

    def tearDown(self):
        self.tmp.cleanup()

    def report(self):
        parsed = {str(p): parse_file(str(p), CONFIG["dispatch"]) for p in self.projects.glob("*/**/*.jsonl")}
        return build(parsed, self.projects, PRICES, CONFIG)

    def test_dedupes_repeated_message_lines(self):
        session = next(l for l in self.report()["leaves"] if l["id"] == "s:s1")
        self.assertEqual(session["calls"], 3)
        self.assertEqual(session["tokens"]["output"], 160)

    def test_dispatch_link_from_pm_to_dev(self):
        links = self.report()["links"]
        self.assertEqual(links, [{"from": "s:s1", "to": "s:s2", "count": 1, "first": "2026-12-01T02:00:20+00:00"}])

    def test_forked_copy_stays_with_original_session(self):
        leaves = {l["id"]: l for l in self.report()["leaves"]}
        self.assertEqual(leaves["s:s1"]["calls"], 3)
        self.assertEqual(leaves["s:s0fork"]["calls"], 1)

    def test_model_resolution_is_exact(self):
        self.assertEqual(PRICES.resolve("claude-opus-5-5"), "claude-opus-5-5")
        self.assertEqual(PRICES.resolve("us.anthropic.claude-sonnet-5-5"), "claude-sonnet-5-5")
        self.assertIsNone(PRICES.resolve("claude-opus-5-1"))

    def test_curve_buckets_calls_by_position(self):
        session = next(l for l in self.report()["leaves"] if l["id"] == "s:s1")
        self.assertEqual(session["curve"][0][0], 3)
        self.assertEqual(sum(point[0] for point in session["curve"]), session["calls"])

    def test_nested_subagent_parent_chain(self):
        leaves = {l["id"]: l for l in self.report()["leaves"]}
        self.assertEqual(leaves["a:s1:aaa"]["parent"], "s:s1")
        self.assertEqual(leaves["a:s1:bbb"]["parent"], "a:s1:aaa")
        self.assertEqual(leaves["a:s1:bbb"]["role"], "PM")
        self.assertEqual(leaves["s:s1"]["project"], "demo")


if __name__ == "__main__":
    unittest.main()


class OptimizeTest(unittest.TestCase):
    CONTEXT = {"light_model": "claude-sonnet-5-5", "heavy_families": ["claude-opus"], "call_buckets": [25, 50, 100, 200, 400, 800],
               "successors": {"claude-opus-4-8": "claude-opus-5-5"}}

    def leaf(self, kind, model, cost, calls=50, requested=None, write=0.0):
        return {"kind": kind, "role": "Dev 1", "calls": calls, "requested_model": requested,
                "by_model": {model: cost}, "cost": {"input": 0, "cache_write": write, "cache_read": cost - write, "output": 0},
                "curve": [[0, 0.0, 0] for _ in range(7)]}

    def tips(self, leaves):
        from agent_cost.optimize import recommend
        return {tip["id"]: tip for tip in recommend(leaves, PRICES, self.CONTEXT)}

    def test_inherited_opus_agent_saving_is_half_of_opus_cost(self):
        tips = self.tips([self.leaf("agent", "claude-opus-5-5", 10.0)])
        self.assertAlmostEqual(tips["inherited-heavy-model"]["saving"], 5.0)

    def test_explicit_sonnet_agent_is_not_flagged(self):
        self.assertNotIn("inherited-heavy-model", self.tips([self.leaf("agent", "claude-sonnet-5-5", 10.0, requested="sonnet")]))

    def test_outdated_model_saving_uses_successor_price(self):
        tips = self.tips([self.leaf("session", "claude-opus-4-8", 10.0)])
        self.assertAlmostEqual(tips["outdated-model"]["saving"], 2.0)

    def test_tiny_agents_need_high_cache_write_share(self):
        tiny = [self.leaf("agent", "claude-sonnet-5-5", 1.0, calls=3, requested="sonnet", write=0.6) for _ in range(12)]
        self.assertIn("tiny-subagents", self.tips(tiny))
        cheap = [self.leaf("agent", "claude-sonnet-5-5", 1.0, calls=3, requested="sonnet", write=0.1) for _ in range(12)]
        self.assertNotIn("tiny-subagents", self.tips(cheap))

    def role_sessions(self, role, model, count, cost, calls, offset=0):
        return [{"kind": "session", "id": f"s:{role}{offset + i}", "session": f"{role}{offset + i}", "role": role, "calls": calls,
                 "by_model": {model: cost}, "requested_model": None,
                 "cost": {"input": 0, "cache_write": 0, "cache_read": cost, "output": 0},
                 "curve": [[0, 0.0, 0] for _ in range(7)]} for i in range(count)]

    def role_tip(self, leaves):
        from agent_cost.optimize import recommend
        return next((tip for tip in recommend(leaves, PRICES, self.CONTEXT) if tip["id"] == "role-heavy-model"), None)

    def test_fires_with_estimated_saving_and_numbers(self):
        tip = self.role_tip(self.role_sessions("PM", "claude-opus-5-5", 10, 1.0, 5) + self.role_sessions("Dev 1", "claude-sonnet-5-5", 10, 1.0, 50))
        self.assertIsNotNone(tip)
        self.assertEqual(tip["saving_kind"], "ước tính")
        self.assertAlmostEqual(tip["saving"], 0.5 * 10 * (1 - 2.0 / 4.0))
        self.assertIn("PM: $0.200/lượt", tip["evidence"])
        self.assertIn("$0.020/lượt", tip["evidence"])
        self.assertIn("gấp 10.0 lần", tip["evidence"])
        self.assertIn("50%", tip["action"])

    def test_counts_bedrock_alias_as_heavy(self):
        tip = self.role_tip(self.role_sessions("PM", "us.anthropic.claude-opus-5-5-v1:0", 10, 1.0, 5) + self.role_sessions("Dev 1", "claude-sonnet-5-5", 10, 1.0, 50))
        self.assertIsNotNone(tip)

    def test_needs_ten_sessions_in_each_group(self):
        self.assertIsNone(self.role_tip(self.role_sessions("PM", "claude-opus-5-5", 9, 1.0, 5) + self.role_sessions("Dev 1", "claude-sonnet-5-5", 10, 1.0, 50)))
        self.assertIsNone(self.role_tip(self.role_sessions("PM", "claude-opus-5-5", 10, 1.0, 5) + self.role_sessions("Dev 1", "claude-sonnet-5-5", 9, 1.0, 50)))

    def test_ratio_below_threshold_is_silent(self):
        self.assertIsNone(self.role_tip(self.role_sessions("PM", "claude-opus-5-5", 10, 1.0, 26) + self.role_sessions("Dev 1", "claude-sonnet-5-5", 10, 1.0, 50)))

    def test_mixed_role_below_heavy_share_is_silent(self):
        mixed = self.role_sessions("PM", "claude-opus-5-5", 10, 7.0, 5)
        for leaf in mixed:
            leaf["by_model"]["claude-sonnet-5-5"] = 3.0
            leaf["cost"]["cache_read"] = 10.0
        self.assertIsNone(self.role_tip(mixed + self.role_sessions("Dev 1", "claude-sonnet-5-5", 10, 1.0, 50)))
        mostly_heavy = self.role_sessions("PM", "claude-opus-5-5", 10, 9.0, 5)
        for leaf in mostly_heavy:
            leaf["by_model"]["claude-sonnet-5-5"] = 1.0
            leaf["cost"]["cache_read"] = 10.0
        self.assertIsNotNone(self.role_tip(mostly_heavy + self.role_sessions("Dev 1", "claude-sonnet-5-5", 10, 1.0, 50)))

    def test_light_model_role_is_silent(self):
        self.assertIsNone(self.role_tip(self.role_sessions("PM", "claude-sonnet-5-5", 10, 1.0, 5) + self.role_sessions("Dev 1", "claude-sonnet-5-5", 10, 1.0, 50)))


class RoleModelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.projects = Path(self.tmp.name)
        demo = self.projects / "-Users-x-workspace-demo"
        subagents = demo / "s1" / "subagents"
        subagents.mkdir(parents=True)
        (demo / "s1.jsonl").write_text("\n".join([
            json.dumps({"type": "custom-title", "customTitle": "Demo PM", "sessionId": "s1"}),
            assistant("m1", "claude-opus-5-5", 100, cache_1h=1000, read=3000, tool_use="toolu_A"),
            assistant("m2", "global.anthropic.claude-opus-5-5-v1:0", 50, read=1000),
            assistant("m3", "claude-haiku-4-5@20251001", 10),
        ]), encoding="utf-8")
        chain = [("aaa", "toolu_A", "toolu_B", "claude-sonnet-5-5"), ("bbb", "toolu_B", "toolu_C", "us.anthropic.claude-sonnet-5-5"),
                 ("ccc", "toolu_C", None, "claude-sonnet-5-5")]
        for index, (agent, spawned_by, spawns, model) in enumerate(chain):
            (subagents / f"agent-{agent}.jsonl").write_text(assistant(f"a{index}", model, 20, tool_use=spawns, agent=agent), encoding="utf-8")
            (subagents / f"agent-{agent}.meta.json").write_text(json.dumps({"agentType": "general-purpose", "toolUseId": spawned_by}))
        (demo / "s2.jsonl").write_text("\n".join([
            json.dumps({"type": "custom-title", "customTitle": "team-dev-1", "sessionId": "s2"}),
            assistant("m4", "qwen-local", 30, session="s2"),
            assistant("m5", "claude-sonnet-5-5", 30, session="s2"),
        ]), encoding="utf-8")
        other = self.projects / "-Users-x-workspace-other"
        other.mkdir()
        (other / "s3.jsonl").write_text("\n".join([
            json.dumps({"type": "custom-title", "customTitle": "Secret Researcher", "sessionId": "s3"}),
            assistant("m6", "claude-sonnet-5-5", 40, session="s3").replace("/workspace/demo", "/workspace/other"),
        ]), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def report(self, name_filter=None):
        from agent_cost.scan import scan
        parsed = scan(self.projects, name_filter, None, CONFIG["dispatch"])
        return build(parsed, self.projects, PRICES, CONFIG)

    def rows(self, report, **match):
        return [r for r in report["role_model"] if all(r[k] == v for k, v in match.items())]

    def test_role_totals_match_tree(self):
        report = self.report()
        tree, table = {}, {}
        for leaf in report["leaves"]:
            key = (leaf["project"], leaf["role"])
            tree[key] = [a + b for a, b in zip(tree.get(key, [0.0, 0]), (sum(leaf["cost"].values()), leaf["calls"]))]
        for row in report["role_model"]:
            key = (row["project"], row["role"])
            table[key] = [a + b for a, b in zip(table.get(key, [0.0, 0]), (row["cost"], row["calls"]))]
        self.assertEqual(set(tree), set(table))
        for key in tree:
            self.assertLess(abs(tree[key][0] - table[key][0]), 0.01, key)
            self.assertEqual(tree[key][1], table[key][1], key)

    def test_self_plus_subagent_equals_role_total(self):
        report = self.report()
        for part, kind in (("self", "session"), ("subagent", "agent")):
            leaves = sum(sum(l["cost"].values()) for l in report["leaves"] if l["role"] == "PM" and l["kind"] == kind)
            rows = sum(r["cost"] for r in self.rows(report, role="PM", part=part))
            self.assertAlmostEqual(leaves, rows, places=9)
            self.assertGreater(rows, 0)

    def test_aliases_merge_into_canonical_id(self):
        report = self.report()
        opus = self.rows(report, role="PM", part="self", model="claude-opus-5-5")
        self.assertEqual(len(opus), 1)
        self.assertEqual(opus[0]["calls"], 2)
        self.assertEqual(len(self.rows(report, role="PM", part="self", model="claude-haiku-4-5")), 1)
        self.assertFalse([r for r in report["role_model"] if "anthropic." in r["model"] or "@" in r["model"]])

    def test_cost_per_call_and_cache_hit(self):
        row = self.rows(self.report(), role="PM", part="self", model="claude-opus-5-5")[0]
        self.assertAlmostEqual(row["cost_per_call"], row["cost"] / 2)
        self.assertEqual(row["prompt_tokens"], 10 + 1000 + 3000 + 10 + 1000)
        self.assertAlmostEqual(row["cache_hit"], 4000 / 5020)
        self.assertEqual(row["sessions"], 1)

    def test_unpriced_model_keeps_zero_cost_row(self):
        report = self.report()
        row = self.rows(report, model="qwen-local")
        self.assertEqual(len(row), 1)
        self.assertEqual((row[0]["cost"], row[0]["calls"], row[0]["priced"], row[0]["role"]), (0.0, 1, False, "Dev 1"))
        self.assertIn("qwen-local", report["unpriced_models"])

    def test_nested_subagents_roll_up_to_root_session_role(self):
        report = self.report()
        leaves = {l["id"]: l for l in report["leaves"]}
        self.assertEqual(leaves["a:s1:ccc"]["parent"], "a:s1:bbb")
        self.assertEqual(leaves["a:s1:bbb"]["parent"], "a:s1:aaa")
        sonnet = self.rows(report, role="PM", part="subagent", model="claude-sonnet-5-5")
        self.assertEqual(len(sonnet), 1)
        self.assertEqual(sonnet[0]["calls"], 3)
        self.assertEqual(sonnet[0]["sessions"], 1)

    def test_anonymize_hides_names(self):
        from agent_cost.__main__ import anonymize
        report = self.report()
        anonymize(report)
        text = json.dumps(report["role_model"], ensure_ascii=False)
        for secret in ("demo", "other", "Secret Researcher"):
            self.assertNotIn(secret, text)
        pairs = {(l["project"], l["role"]) for l in report["leaves"] if l["calls"]}
        self.assertEqual({(r["project"], r["role"]) for r in report["role_model"]}, pairs)

    def test_project_filter(self):
        report = self.report("other")
        self.assertEqual({r["project"] for r in report["role_model"]}, {"other"})
        self.assertEqual(sum(r["calls"] for r in report["role_model"]), 1)

    def test_terminal_block_numbers_rows(self):
        from agent_cost.__main__ import ROLE_MODEL_TOP, _role_model_summary
        rows = self.report()["role_model"]
        lines = _role_model_summary(rows).splitlines()
        self.assertTrue(lines[2].lstrip().startswith("#"))
        self.assertEqual([line.split()[0] for line in lines[3:]], [str(i) for i in range(1, min(ROLE_MODEL_TOP, len(rows)) + 1)])
        self.assertEqual(len(lines) - 3, min(ROLE_MODEL_TOP, len(rows)))
        self.assertIn("opus-5-5", lines[3])


class PathsTest(unittest.TestCase):
    def resolve(self, platform, env, fn, existing=()):
        from agent_cost import paths
        home = Path("/home/u")
        with mock.patch.object(paths.sys, "platform", platform), \
                mock.patch.dict(paths.os.environ, env, clear=True), \
                mock.patch.object(Path, "home", return_value=home), \
                mock.patch.object(Path, "exists", lambda self: self in existing):
            return fn(paths)

    def test_linux_defaults(self):
        self.assertEqual(self.resolve("linux", {}, lambda p: p.cache_dir()), Path("/home/u/.cache/agent-cost-visualize"))
        self.assertEqual(self.resolve("linux", {}, lambda p: p.user_config()), Path("/home/u/.config/agent-cost-visualize/config.json"))

    def test_linux_xdg(self):
        env = {"XDG_CACHE_HOME": "/x/cache", "XDG_CONFIG_HOME": "/x/conf"}
        self.assertEqual(self.resolve("linux", env, lambda p: p.cache_dir()), Path("/x/cache/agent-cost-visualize"))
        self.assertEqual(self.resolve("linux", env, lambda p: p.user_config()), Path("/x/conf/agent-cost-visualize/config.json"))

    def test_legacy_config_still_read_when_xdg_differs(self):
        legacy = Path("/home/u/.config/agent-cost-visualize/config.json")
        got = self.resolve("darwin", {"XDG_CONFIG_HOME": "/x/conf"}, lambda p: p.user_config(), existing={legacy})
        self.assertEqual(got, legacy)

    def test_windows_uses_appdata_and_localappdata(self):
        env = {"APPDATA": "/w/Roaming", "LOCALAPPDATA": "/w/Local"}
        self.assertEqual(self.resolve("win32", env, lambda p: p.cache_dir()), Path("/w/Local/agent-cost-visualize/cache"))
        self.assertEqual(self.resolve("win32", env, lambda p: p.user_config()), Path("/w/Roaming/agent-cost-visualize/config.json"))

    def test_windows_without_env_falls_back_to_home(self):
        self.assertEqual(self.resolve("win32", {}, lambda p: p.cache_dir()), Path("/home/u/AppData/Local/agent-cost-visualize/cache"))


class SpawnScanTest(unittest.TestCase):
    def test_scan_with_spawn_start_method(self):
        import multiprocessing
        from agent_cost.scan import scan
        with tempfile.TemporaryDirectory() as tmp:
            projects = Path(tmp) / "projects" / "-x-demo"
            projects.mkdir(parents=True)
            line = assistant("m1", "claude-sonnet-5-5", 5)
            (projects / "s1.jsonl").write_text(line + "\n", encoding="utf-8")
            context = multiprocessing.get_context("spawn")
            with mock.patch("agent_cost.scan.ProcessPoolExecutor",
                            lambda max_workers: ProcessPoolExecutor(max_workers=2, mp_context=context)):
                parsed = scan(Path(tmp) / "projects", None, Path(tmp) / "cache")
            self.assertEqual(len(parsed), 1)
            self.assertEqual(len(next(iter(parsed.values()))["calls"]), 1)


class Utf8Test(unittest.TestCase):
    def test_vietnamese_config_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"roles": {"untitled_role": "Phiên lẻ"}}, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(config_module.load(path)["roles"]["untitled_role"], "Phiên lẻ")

    def _cp932_env(self, home: str) -> dict:
        import os
        root = str(Path(__file__).resolve().parent.parent)
        return {**os.environ, "HOME": home, "USERPROFILE": home, "PYTHONIOENCODING": "cp932", "PYTHONUTF8": "0", "PYTHONPATH": root}

    def test_report_on_cp932_console(self):
        import sys
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "Bùi Thị"
            (home / ".claude" / "projects").mkdir(parents=True)
            run = subprocess.run([sys.executable, "-m", "agent_cost", "--projects-dir", str(home / ".claude" / "projects"),
                                  "--out", str(home / "out" / "report.html"), "--no-cache"],
                                 env=self._cp932_env(str(home)), capture_output=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stderr.decode("utf-8", "replace"))
            self.assertIn("Bùi Thị", run.stdout.decode("utf-8"))

    def test_serve_on_cp932_console(self):
        import sys
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "Bùi Thị"
            home.mkdir()
            proc = subprocess.Popen([sys.executable, "-m", "agent_cost.serve", "0"], env=self._cp932_env(str(home)),
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                line = proc.stdout.readline().decode("utf-8")
            finally:
                proc.kill()
                _, err = proc.communicate(timeout=10)
            self.assertIn("Bùi Thị", line, err.decode("utf-8", "replace"))

    def test_worktree_marker_windows_separator(self):
        from agent_cost.model import _strip_worktree
        self.assertEqual(_strip_worktree("C:\\w\\proj\\.claude\\worktrees\\a"), "C:\\w\\proj")


class ReviewFixTest(unittest.TestCase):
    LOCAL_MODEL = "/workspace/models/secretlab/qwen-local.gguf"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.projects = Path(self.tmp.name) / "projects"
        folder = self.projects / "-Users-x-workspace-secretlab"
        subagents = folder / "s1" / "subagents"
        subagents.mkdir(parents=True)
        (folder / "s1.jsonl").write_text("\n".join([
            json.dumps({"type": "custom-title", "customTitle": "Demo PM", "sessionId": "s1"}),
            assistant("m1", "claude-opus-5-5", 100, cache_1h=1000, read=3000, tool_use="toolu_A").replace("/workspace/demo", "/workspace/secretlab"),
            assistant("m2", self.LOCAL_MODEL, 10).replace("/workspace/demo", "/workspace/secretlab"),
        ]), encoding="utf-8")
        for agent, spawned_by, spawns in (("secretlab-feasibility-0b8e", "toolu_A", "toolu_B"), ("secretlab-child-9d1a", "toolu_B", None)):
            (subagents / f"agent-{agent}.jsonl").write_text(assistant(f"a-{agent}", "claude-sonnet-5-5", 20, tool_use=spawns, agent=agent), encoding="utf-8")
            (subagents / f"agent-{agent}.meta.json").write_text(json.dumps({"agentType": "secretlab-feasibility", "toolUseId": spawned_by}))

    def tearDown(self):
        self.tmp.cleanup()

    def report(self):
        from agent_cost.scan import scan
        report = build(scan(self.projects, None, None, CONFIG["dispatch"]), self.projects, PRICES, CONFIG)
        report["billing"] = {"label": "api"}
        return report

    def run_cli(self, *args):
        import subprocess
        import sys
        out = Path(self.tmp.name) / "out" / "report.html"
        return subprocess.run([sys.executable, "-m", "agent_cost", "--projects-dir", str(self.projects), "--no-cache",
                               "--config", "/nonexistent", "--out", str(out), *args],
                              cwd=ROOT, capture_output=True, text=True, encoding="utf-8")

    def test_anonymize_hides_agent_ids_types_and_model_paths(self):
        from agent_cost.__main__ import anonymize
        report = self.report()
        anonymize(report)
        text = json.dumps(report, ensure_ascii=False)
        for secret in ("secretlab", "/workspace"):
            self.assertNotIn(secret, text)
        self.assertIn("qwen-local.gguf", report["unpriced_models"])
        leaves = {leaf["id"]: leaf for leaf in report["leaves"]}
        self.assertTrue(all(leaf["parent"] in leaves for leaf in leaves.values() if leaf["parent"]))
        self.assertEqual(sum(leaf["kind"] == "agent" and leaf["parent"].startswith("a:") for leaf in leaves.values()), 1)

    def test_anonymize_keeps_builtin_agent_types(self):
        from agent_cost.__main__ import anonymize
        report = self.report()
        for leaf in report["leaves"]:
            if leaf["kind"] == "agent":
                leaf["agent_type"] = "Explore"
        anonymize(report)
        self.assertEqual({leaf.get("agent_type") for leaf in report["leaves"] if leaf["kind"] == "agent"}, {"Explore"})

    def test_since_after_until_exits_nonzero(self):
        result = self.run_cli("--since", "2026-12-05", "--until", "2026-12-01")
        self.assertEqual(result.returncode, 2)
        self.assertIn("--since 2026-12-05 sau --until 2026-12-01", result.stderr)

    def test_empty_range_prints_one_line(self):
        result = self.run_cli("--since", "2020-01-01", "--until", "2020-01-02")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("không có dữ liệu: 0 lần gọi trong khoảng 2020-01-01 → 2020-01-02", result.stdout)
        self.assertNotIn("vai trò × model", result.stdout)
        self.assertNotIn("dự án", result.stdout.splitlines()[0])

    def test_total_line_has_cache_hit(self):
        from agent_cost.__main__ import _summary
        total = [line for line in _summary(self.report()).splitlines() if "tổng $" in line][0]
        self.assertIn(f"cache hit {3000 / (4 * 10 + 1000 + 3000):.1%}", total)

    def test_report_json_drops_unused_fields_and_rounds_cost(self):
        report = self.report()
        for leaf in report["leaves"]:
            for field in ("position", "model_tokens", "web_search", "spawn_depth", "bridge", "titled", "last"):
                self.assertNotIn(field, leaf)
            self.assertEqual("curve" in leaf, leaf["kind"] == "session")
            for value in [*leaf["cost"].values(), *leaf["by_model"].values(), *sum(leaf["daily"].values(), [])]:
                self.assertEqual(value, round(value, 6))

    def test_report_still_feeds_optimize(self):
        from agent_cost.optimize import recommend_all
        self.assertIn("all", recommend_all(self.report(), PRICES))

    def test_serve_uses_default_out_dir(self):
        from agent_cost import paths, serve
        from agent_cost.__main__ import _args
        with mock.patch("sys.argv", ["agent_cost"]):
            self.assertEqual(_args().out.parent, paths.report_dir())
        with serve.server(0) as httpd:
            self.assertEqual(httpd.server_address[0], "127.0.0.1")
            self.assertEqual(httpd.RequestHandlerClass.keywords["directory"], str(paths.report_dir()))
        launch = json.loads((ROOT / ".claude" / "launch.json").read_text(encoding="utf-8"))
        self.assertEqual(launch["configurations"][0]["runtimeArgs"][:2], ["-m", "agent_cost.serve"])

    def test_cost_report_rules(self):
        for path in (ROOT / "commands" / "cost-report.md", ROOT / "skills" / "cost-report" / "SKILL.md"):
            text = path.read_text(encoding="utf-8")
            self.assertIn("không có số thì bỏ ý đó", text, path)
            self.assertIn("Không khuyên thêm giá vào `pricing.json` ngoài giá trang pricing chính thức", text, path)
            self.assertIn("model local", text, path)
            self.assertIn("`curve` chỉ có ở `kind=session`", text, path)


NODE = shutil.which("node")
TEMPLATE = Path(__file__).resolve().parent.parent / "agent_cost" / "template.html"
DOM_STUB = """
const element = () => new Proxy({ style: {}, dataset: {}, options: [], value: "", innerHTML: "", textContent: "", clientWidth: 600,
  addEventListener() {}, querySelectorAll: () => [], closest: () => element(), appendChild() {} }, {
  get: (target, key) => key in target ? target[key] : element() });
const elements = new Map();
globalThis.document = { getElementById: id => elements.get(id) || elements.set(id, element()).get(id), querySelectorAll: () => [] };
globalThis.addEventListener = () => {};
"""


def leaf(id, kind, project, role, cost, calls=10, parent=None, model="claude-opus-5-5", daily=None, agent_type=None):
    parts = {"input": 0.0, "cache_write": 0.0, "cache_read": 0.0, "output": cost}
    node = {"id": id, "kind": kind, "project": project, "role": role, "name": id, "parent": parent, "session": parent or id,
            "cost": parts, "tokens": {key: 0 for key in parts}, "calls": calls, "by_model": {model: cost}, "model_calls": {model: calls},
            "daily": daily or {"2026-12-01": [0.0, 0.0, 0.0, cost]}, "first": "2026-12-01T00:00:00Z", "agent_type": agent_type,
            "requested_model": None, "role_source": "name"}
    if kind == "session":
        node["curve"] = [[0, 0.0, 0]] * 7
    return node


def run_template(leaves, body, links=(), model_ids=None):
    data = {"leaves": leaves, "links": list(links), "call_buckets": [25, 50, 100, 200, 400, 800], "range": {"since": None, "until": None},
            "unpriced_models": {}, "stats": {"files": 1, "calls": 1}, "generated_at": "now", "recommendations": {"all": [], "projects": {}}, "role_model": [],
            "model_ids": model_ids or {}, "anonymized": False, "billing": None}
    script = TEMPLATE.read_text(encoding="utf-8").split("<script>")[1].split("</script>")[0].replace("__DATA__", json.dumps(data))
    source = DOM_STUB + script + f"\nconsole.log(JSON.stringify((() => {{ {body} }})()));"
    done = subprocess.run([NODE, "-"], input=source, capture_output=True, text=True, encoding="utf-8", timeout=60)
    if done.returncode:
        raise AssertionError(done.stderr)
    return json.loads(done.stdout.strip().splitlines()[-1])


@unittest.skipUnless(NODE, "cần node để chạy script của template.html")
class TemplateCalcTest(unittest.TestCase):
    def pm_tree(self):
        return [leaf("pm", "session", "app", "PM", 5.0), leaf("dev", "session", "app", "Dev", 20.0),
                leaf("sub", "agent", "app", "Dev", 30.0, parent="dev", agent_type="general-purpose")]

    def test_pm_dispatch_only_counts_receivers_inside_filter(self):
        links = [{"from": "pm", "to": "dev", "count": 3, "first": "2026-12-01T00:00:00Z"}]
        result = run_template(self.pm_tree(), """
          const all = pmDispatch(DATA.links, DATA.leaves);
          const pmOnly = pmDispatch(DATA.links, DATA.leaves.filter(l => l.role === "PM"));
          const noSub = pmDispatch(DATA.links, DATA.leaves.filter(l => l.id !== "sub"));
          return { all, pmOnly, noSub };""", links)
        self.assertEqual((result["all"]["cost"], result["all"]["outside"], result["all"]["pmCost"]), (50.0, 0, 5.0))
        self.assertEqual((result["pmOnly"]["cost"], result["pmOnly"]["outside"]), (0, 1))
        self.assertEqual(result["noSub"]["cost"], 20.0)

    def test_daily_uses_real_components_and_fills_gaps(self):
        leaves = [leaf("s", "session", "app", "Dev", 10.0, daily={"2026-12-30": [1.0, 2.0, 3.0, 4.0], "2027-01-02": [0.5, 0.0, 0.0, 0.5]})]
        days = run_template(leaves, "return dailyByComponent(DATA.leaves);")
        self.assertEqual(list(days), ["2026-12-30", "2026-12-31", "2027-01-01", "2027-01-02"])
        self.assertEqual(days["2026-12-30"], {"input": 1.0, "cache_write": 2.0, "cache_read": 3.0, "output": 4.0})
        self.assertEqual(days["2027-01-01"], {"input": 0, "cache_write": 0, "cache_read": 0, "output": 0})

    def sessions(self, with_sub, without):
        leaves = []
        for i in range(with_sub):
            leaves += [leaf(f"w{i}", "session", "app", "Dev", 1.0 + i / 10, calls=10),
                       leaf(f"w{i}a", "agent", "app", "Dev", 0.5, calls=5, parent=f"w{i}")]
        leaves += [leaf(f"o{i}", "session", "app", "Dev", 2.0 + i / 10, calls=15) for i in range(without)]
        return leaves

    def test_length_comparison_needs_min_group_and_gives_interval(self):
        body = """state.model = "claude-opus-5-5";
          const rows = modelRows(sessionRows(DATA.leaves));
          return { table: lengthComparison(rows), series: rateSeries(rows) };"""
        small = run_template(self.sessions(9, 10), body)
        self.assertIsNone(small["table"][0]["ratio"])
        self.assertIsNone(small["table"][0]["interval"])
        self.assertEqual([len(s["points"]) for s in small["series"]], [1, 0])
        enough = run_template(self.sessions(10, 10), body)
        row = enough["table"][0]
        self.assertGreater(row["ratio"], 0)
        low, high = row["interval"]
        self.assertLessEqual(low, row["diff"])
        self.assertGreaterEqual(high, row["diff"])
        self.assertEqual([len(s["points"]) for s in enough["series"]], [1, 1])

    def test_compare_is_always_within_one_model(self):
        leaves = self.sessions(10, 10) + [leaf("x", "session", "app", "Dev", 3.0, model="us.anthropic.claude-opus-5-5-v1:0")]
        result = run_template(leaves, """
          const rows = sessionRows(DATA.leaves);
          refreshModels(rows);
          const picked = state.model;
          state.model = "";
          return { picked, mixed: modelRows(rows).length, options: $("f-model").innerHTML };""",
          model_ids={"us.anthropic.claude-opus-5-5-v1:0": "claude-opus-5-5"})
        self.assertEqual(result["picked"], "claude-opus-5-5")
        self.assertEqual(result["mixed"], 0)
        self.assertNotIn("Trộn", result["options"])
        self.assertIn("(21 session)", result["options"])


class DailyPartsTest(unittest.TestCase):
    def test_daily_splits_components_and_counts_fast_calls(self):
        fast = json.loads(assistant("m2", "claude-opus-5-5", 1000))
        fast["message"]["usage"]["speed"] = "fast"
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "-Users-x-workspace-demo"
            folder.mkdir()
            (folder / "s1.jsonl").write_text("\n".join([assistant("m1", "claude-opus-5-5", 1000, cache_1h=2000, read=3000), json.dumps(fast)]))
            parsed = {str(path): parse_file(str(path), CONFIG["dispatch"]) for path in folder.glob("*.jsonl")}
            report = build(parsed, Path(tmp), PRICES, CONFIG)
        session = next(l for l in report["leaves"] if l["kind"] == "session")
        parts = session["daily"]["2026-12-01"]
        self.assertEqual(len(parts), 4)
        self.assertAlmostEqual(sum(parts), sum(session["cost"].values()), places=5)
        self.assertAlmostEqual(parts[1], session["cost"]["cache_write"], places=6)
        self.assertEqual(session["fast"][0], 1)
        self.assertNotIn("regional", session)
        self.assertEqual(report["model_ids"], {"claude-opus-5-5": "claude-opus-5-5"})


class ReportNameTest(unittest.TestCase):
    def test_names(self):
        from datetime import date
        from agent_cost.__main__ import report_name
        today, d1, d9 = date(2026, 12, 9), date(2026, 12, 1), date(2026, 12, 9)
        cases = (
            ((None, None, None, False), "all_2026-12-09.html"),
            (("shop", None, None, False), "shop_2026-12-09.html"),
            (("shop", d1, d9, False), "shop_2026-12-01_2026-12-09.html"),
            (("shop", d1, None, False), "shop_2026-12-01_2026-12-09.html"),
            ((None, None, d9, False), "all_start_2026-12-09.html"),
            (("shop", d1, None, True), "anon_2026-12-01_2026-12-09.html"),
            (('a/b:c*?"<>|', None, None, False), "a-b-c_2026-12-09.html"),
            (("../..", None, None, False), "all_2026-12-09.html"),
            (("dự án", None, None, False), "dự-án_2026-12-09.html"),
        )
        for (project, since, until, anon), expected in cases:
            self.assertEqual(report_name(project, since, until, anon, today), expected, project)
