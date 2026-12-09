import argparse
import json
import re
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

from .console import use_utf8
from . import config as config_module
from . import paths
from .model import build
from .optimize import recommend_all
from .pricing import PriceBook
from .scan import scan

ROOT = Path(__file__).resolve().parent.parent
BUILTIN_AGENT_TYPES = {"general-purpose", "Explore", "Plan", "fork", "web-fetch", "claude-code-guide", "statusline-setup", "output-style-setup"}


def _args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="agent_cost", description="Chi phí Claude Code theo dự án, session, subagent")
    parser.add_argument("--projects-dir", type=Path, default=Path.home() / ".claude" / "projects")
    parser.add_argument("--project", help="lọc theo chuỗi con của tên thư mục dự án")
    parser.add_argument("--since", type=date.fromisoformat)
    parser.add_argument("--until", type=date.fromisoformat)
    parser.add_argument("--out", type=Path, help=f"mặc định {paths.report_dir()}/<dự án|all>_<từ>_<đến>.html, tự đặt theo bộ lọc")
    parser.add_argument("--pricing", type=Path, default=ROOT / "pricing.json")
    parser.add_argument("--config", type=Path, help=f"mặc định {paths.user_config()}")
    parser.add_argument("--cache-dir", type=Path, default=paths.cache_dir())
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("--anonymize", action="store_true", help="ẩn tên dự án, session, subagent để gửi report cho người khác")
    parser.add_argument("--workspace-root", type=Path, help="tên dự án = thư mục cấp 1 dưới đây")
    args = parser.parse_args()
    if args.since and args.until and args.since > args.until:
        parser.error(f"--since {args.since} sau --until {args.until}: khoảng ngày rỗng")
    args.out = args.out or paths.report_dir() / report_name(args.project, args.since, args.until, args.anonymize, date.today())
    return args


def report_name(project: str | None, since: date | None, until: date | None, anonymize: bool, today: date) -> str:
    scope = "anon" if project and anonymize else re.sub(r"[^\w.-]+", "-", project or "").strip("-.") or "all"
    span = f"{since or 'start'}_{until or today}" if since or until else str(today)
    return f"{scope}_{span}.html"


def _summary(report: dict) -> str:
    by_role: dict[tuple[str, str], dict] = defaultdict(lambda: {"cost": 0.0, "calls": 0, "agents": 0})
    for leaf in report["leaves"]:
        row = by_role[(leaf["project"], leaf["role"])]
        row["cost"] += sum(leaf["cost"].values())
        row["calls"] += leaf["calls"]
        row["agents"] += leaf["kind"] == "agent"
    rows = sorted(by_role.items(), key=lambda item: -item[1]["cost"])[:15]
    total = sum(row["cost"] for _, row in by_role.items())
    tokens = defaultdict(int)
    for leaf in report["leaves"]:
        for component, value in leaf["tokens"].items():
            tokens[component] += value
    prompt = tokens["input"] + tokens["cache_write"] + tokens["cache_read"]
    hit = tokens["cache_read"] / prompt if prompt else 0.0
    lines = [f"{'#':>2}  {'dự án':<22} {'vai trò':<18} {'$':>10} {'gọi':>8} {'subagent':>8}"]
    for index, ((project, role), row) in enumerate(rows, 1):
        lines.append(f"{index:>2}  {project[:22]:<22} {role[:18]:<18} {row['cost']:>10.2f} {row['calls']:>8} {row['agents']:>8}")
    lines.append(f"    {report['billing']['label']}")
    lines.append(f"    tổng ${total:,.2f} · {report['stats'].get('calls', 0)} lần gọi · cache hit {hit:.1%} · {report['stats']['files']} file")
    if report["unpriced_models"]:
        lines.append(f"    model chưa có giá: {report['unpriced_models']}")
    return "\n".join(lines)


ROLE_MODEL_TOP = 8
PART_LABELS = {"self": "tự tiêu", "subagent": "subagent"}


def _role_model_summary(rows: list[dict]) -> str:
    lines = ["", f"vai trò × model (top {ROLE_MODEL_TOP} theo $):",
             f"{'#':>2}  {'dự án':<16} {'vai trò':<14} {'model':<20} {'phần':<8} {'$':>10} {'gọi':>8} {'$/lượt':>8} {'hit':>6}"]
    for index, row in enumerate(rows[:ROLE_MODEL_TOP], 1):
        model = row["model"].split("/")[-1].removeprefix("claude-")
        lines.append(f"{index:>2}  {row['project'][:16]:<16} {row['role'][:14]:<14} {model[:20]:<20} {PART_LABELS[row['part']]:<8} "
                     f"{row['cost']:>10.2f} {row['calls']:>8} {row['cost_per_call']:>8.3f} {row['cache_hit']:>6.1%}")
    return "\n".join(lines)


def _tips(tips: list[dict]) -> str:
    if not tips:
        return "    gợi ý tối ưu: không thấy chỗ hở đáng kể"
    lines = ["", "gợi ý tối ưu:"]
    for index, tip in enumerate(tips, 1):
        saving = f" · tiết kiệm {tip['saving_kind']} ${tip['saving']:,.0f}" if tip["saving"] else ""
        lines.append(f"{index:>2}. {tip['title']}{saving}")
        lines.append(f"    {tip['evidence']}")
        lines.append(f"    → {tip['action']}")
    return "\n".join(lines)


def _model_label(model: str) -> str:
    return re.split(r"[\\/]", model)[-1]


def _relabel_models(values: dict) -> dict:
    merged: dict = {}
    for model, value in values.items():
        label = _model_label(model)
        merged[label] = merged.get(label, 0) + value
    return merged


def anonymize(report: dict) -> None:
    aliases: dict[tuple[str, str], str] = {}

    def alias(kind: str, value: str) -> str:
        key = (kind, value)
        if key not in aliases:
            aliases[key] = f"{kind}-{sum(1 for k in aliases if k[0] == kind) + 1}"
        return aliases[key]

    def role(value: str) -> str:
        return value if value.startswith(("PM", "Dev ")) else alias("role", value)

    new_ids = {}
    for leaf in report["leaves"]:
        leaf["name"] = alias(leaf["kind"], leaf["id"])
        new_ids[leaf["id"]] = f"a:{leaf['session']}:{leaf['name']}" if leaf["kind"] == "agent" else leaf["id"]
    for leaf in report["leaves"]:
        leaf["id"] = new_ids[leaf["id"]]
        leaf["parent"] = new_ids.get(leaf["parent"], leaf["parent"])
        leaf["project"] = alias("project", leaf["project"])
        leaf["role"] = role(leaf["role"])
        if leaf.get("agent_type") and leaf["agent_type"] not in BUILTIN_AGENT_TYPES:
            leaf["agent_type"] = alias("agent-type", leaf["agent_type"])
        leaf["by_model"] = _relabel_models(leaf["by_model"])
        leaf["model_calls"] = _relabel_models(leaf["model_calls"])
    for link in report["links"]:
        link["from"], link["to"] = new_ids.get(link["from"], link["from"]), new_ids.get(link["to"], link["to"])
    for row in report.get("role_model", []):
        row["project"] = alias("project", row["project"])
        row["role"] = role(row["role"])
        row["model"] = _model_label(row["model"])
    report["unpriced_models"] = _relabel_models(report["unpriced_models"])
    report["model_ids"] = {_model_label(raw): _model_label(model) for raw, model in report.get("model_ids", {}).items()}
    report["anonymized"] = True


def _empty_note(report: dict, args: argparse.Namespace) -> str:
    scope = [f"dự án chứa '{args.project}'"] if args.project else []
    if args.since or args.until:
        scope.append(f"khoảng {args.since or '…'} → {args.until or '…'}")
    where = ", ".join(scope) or "toàn bộ transcript"
    return f"    không có dữ liệu: 0 lần gọi trong {where} ({report['stats']['files']} file transcript)"


def main() -> None:
    use_utf8()
    args = _args()
    config = config_module.load(args.config)
    if args.workspace_root:
        config["workspace_root"] = str(args.workspace_root.expanduser())
    parsed = scan(args.projects_dir, args.project, None if args.no_cache else args.cache_dir, config["dispatch"])
    prices = PriceBook.load(args.pricing, config["model_aliases"], config["billing"]["discount"])
    report = build(parsed, args.projects_dir, prices, config, args.since, args.until)
    report["billing"] = {**config["billing"], "label": config_module.billing_label(config["billing"])}
    if args.anonymize:
        anonymize(report)
    report["recommendations"] = recommend_all(report, prices)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    template = (ROOT / "agent_cost" / "template.html").read_text(encoding="utf-8")
    payload = json.dumps(report, ensure_ascii=False).replace("</", "<\\/")
    args.out.write_text(template.replace("__DATA__", payload), encoding="utf-8")
    args.out.with_suffix(".json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    if report["leaves"]:
        print(_summary(report))
        print(_role_model_summary(report["role_model"]))
        print(_tips(report["recommendations"]["all"]))
    else:
        print(_empty_note(report, args))
    print(f"    report: {args.out}")


if __name__ == "__main__":
    main()
