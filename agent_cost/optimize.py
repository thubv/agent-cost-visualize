from collections import defaultdict

from .pricing import PriceBook

TINY_AGENT_CALLS = 10
TINY_AGENT_MIN_COUNT = 10
TINY_AGENT_WRITE_SHARE = 0.4
HEAVY_SHARE = 0.8
LONG_CONTEXT_FROM_BUCKET = 4
BASELINE_BUCKETS = (1, 2)
COORDINATOR_RATIO = 1.5
HIGH_WRITE_SHARE = 0.35
MIN_SAVING = 1.0
ROLE_RATE_RATIO = 2.0
ROLE_MIN_SESSIONS = 10
ROLE_SHIFT_SHARE = 0.5


def _total(leaf: dict) -> float:
    return sum(leaf["cost"].values())


def _input_price(prices: PriceBook, model: str) -> float | None:
    model_id = prices.resolve(model)
    return prices.models[model_id]["input"] if model_id else None


def _inherited_heavy_agents(leaves, prices: PriceBook, config: dict) -> dict | None:
    light = _input_price(prices, config["light_model"])
    agents, cost, calls, saving = 0, 0.0, 0, 0.0
    for leaf in leaves:
        if leaf["kind"] != "agent" or leaf.get("requested_model") not in (None, "inherit"):
            continue
        heavy = {m: v for m, v in leaf["by_model"].items()
                 if any((prices.resolve(m) or "").startswith(f) for f in config["heavy_families"])}
        if not heavy or sum(heavy.values()) < HEAVY_SHARE * (_total(leaf) or 1):
            continue
        agents += 1
        cost += _total(leaf)
        calls += leaf["calls"]
        saving += sum(v * (1 - light / _input_price(prices, m)) for m, v in heavy.items() if _input_price(prices, m) > light)
    if saving < MIN_SAVING:
        return None
    return {
        "id": "inherited-heavy-model",
        "title": "Subagent không truyền model nên kế thừa Opus/Fable",
        "saving": saving, "saving_kind": "tối đa",
        "evidence": f"{agents} subagent, {calls:,} lượt gọi, ${cost:,.2f}.",
        "action": "Luôn truyền model khi gọi Agent: việc đã rõ cần làm gì → sonnet; điều tra, review, thiết kế → opus. "
                  "Con số là trần nếu chuyển hết sang Sonnet; thực tế chỉ phần việc đơn giản nên chuyển.",
    }


def _outdated_models(leaves, prices: PriceBook, config: dict) -> dict | None:
    by_model = defaultdict(float)
    for leaf in leaves:
        for model, value in leaf["by_model"].items():
            by_model[prices.resolve(model)] += value
    rows, saving = [], 0.0
    for model, value in by_model.items():
        successor = config["successors"].get(model or "")
        if not successor:
            continue
        ratio = _input_price(prices, successor) / _input_price(prices, model)
        if ratio < 1:
            saving += value * (1 - ratio)
            rows.append(f"{model} ${value:,.2f} → {successor}")
    if saving < MIN_SAVING:
        return None
    return {
        "id": "outdated-model",
        "title": "Đang dùng model cũ đắt hơn bản mới cùng dòng",
        "saving": saving, "saving_kind": "ước tính",
        "evidence": "; ".join(rows) + ".",
        "action": "Đổi model mặc định trong settings, agent definition và lệnh gọi Agent sang bản mới cùng dòng.",
    }


def _tiny_agents(leaves, prices: PriceBook, config: dict) -> dict | None:
    tiny = [l for l in leaves if l["kind"] == "agent" and 0 < l["calls"] <= TINY_AGENT_CALLS]
    cost = sum(map(_total, tiny))
    write = sum(l["cost"]["cache_write"] for l in tiny)
    if len(tiny) < TINY_AGENT_MIN_COUNT or not cost or write / cost < TINY_AGENT_WRITE_SHARE or write < MIN_SAVING:
        return None
    return {
        "id": "tiny-subagents",
        "title": f"Nhiều subagent chỉ làm ≤{TINY_AGENT_CALLS} lượt, phần lớn tiền là dựng ngữ cảnh",
        "saving": write * 0.5, "saving_kind": "ước tính",
        "evidence": f"{len(tiny)} subagent, ${cost:,.2f}, trong đó {write / cost:.0%} là cache ghi (${write:,.2f}).",
        "action": "Việc tra cứu ngắn để session tự làm; gộp nhiều câu hỏi nhỏ vào một subagent. Ước tính giả định bớt được một nửa phần cache ghi.",
    }


def _long_context(leaves, prices: PriceBook, config: dict) -> dict | None:
    sessions = [l for l in leaves if l["kind"] == "session"]
    base_count = sum(l["curve"][i][0] for l in sessions for i in BASELINE_BUCKETS)
    base_cost = sum(l["curve"][i][1] for l in sessions for i in BASELINE_BUCKETS)
    if not base_count:
        return None
    baseline = base_cost / base_count
    late = [(l["curve"][i][0], l["curve"][i][1]) for l in sessions for i in range(LONG_CONTEXT_FROM_BUCKET, len(l["curve"]))]
    late_calls = sum(c for c, _ in late)
    late_cost = sum(v for _, v in late)
    excess = late_cost - late_calls * baseline
    if not late_calls or excess < MIN_SAVING:
        return None
    edge = config["call_buckets"][LONG_CONTEXT_FROM_BUCKET - 1]
    return {
        "id": "long-context",
        "title": f"Lượt gọi sau lượt {edge} của session đắt hơn hẳn",
        "saving": excess, "saving_kind": "tối đa",
        "evidence": f"{late_calls:,} lượt sau lượt {edge}: ${late_cost / late_calls:.3f}/lượt, so với ${baseline:.3f}/lượt ở lượt 26–100.",
        "action": "/clear khi chuyển sang việc khác, /compact sớm hơn (hạ ngưỡng autocompact), giao phần đọc/điều tra dài cho subagent để session chính giữ ngữ cảnh ngắn.",
    }


def _coordinator(leaves, prices: PriceBook, config: dict) -> dict | None:
    rate = defaultdict(lambda: [0.0, 0])
    for leaf in leaves:
        if leaf["kind"] == "session" and leaf["calls"]:
            key = "PM" if leaf["role"].startswith("PM") else "other"
            rate[key][0] += _total(leaf)
            rate[key][1] += leaf["calls"]
    if not rate["PM"][1] or not rate["other"][1]:
        return None
    pm_rate, other_rate = rate["PM"][0] / rate["PM"][1], rate["other"][0] / rate["other"][1]
    if pm_rate < COORDINATOR_RATIO * other_rate:
        return None
    return {
        "id": "coordinator-context",
        "title": "Session điều phối (PM) tốn mỗi lượt nhiều hơn hẳn các session khác",
        "saving": None, "saving_kind": None,
        "evidence": f"PM ${pm_rate:.3f}/lượt ({rate['PM'][1]:,} lượt, ${rate['PM'][0]:,.2f}), các session khác ${other_rate:.3f}/lượt.",
        "action": "PM giữ ngữ cảnh ngắn: /compact hoặc /clear định kỳ, việc theo dõi lặp lại giao cho script/hook, PM chỉ xử lý ngoại lệ.",
    }


def _cache_write_share(leaves, prices: PriceBook, config: dict) -> dict | None:
    total = sum(map(_total, leaves))
    write = sum(l["cost"]["cache_write"] for l in leaves)
    if not total or write / total < HIGH_WRITE_SHARE:
        return None
    return {
        "id": "cache-write-share",
        "title": "Tiền ghi cache chiếm tỉ lệ cao",
        "saving": None, "saving_kind": None,
        "evidence": f"Cache ghi ${write:,.2f} = {write / total:.0%} tổng chi phí.",
        "action": "Mỗi lần mở session/subagent mới hoặc /clear là ghi lại toàn bộ system prompt + ngữ cảnh. Bớt mở mới cho việc nhỏ; giữ CLAUDE.md, skill, MCP gọn để phần ghi nhỏ.",
    }


def _is_heavy(prices: PriceBook, model: str, config: dict) -> bool:
    return any((prices.resolve(model) or "").startswith(family) for family in config["heavy_families"])


def _role_heavy_model(leaves, prices: PriceBook, config: dict) -> dict | None:
    light = _input_price(prices, config["light_model"])
    roles = defaultdict(lambda: {"cost": 0.0, "calls": 0, "heavy": defaultdict(float), "sessions": set()})
    for leaf in leaves:
        if not leaf["calls"]:
            continue
        role = roles[leaf["role"]]
        role["cost"] += _total(leaf)
        role["calls"] += leaf["calls"]
        role["sessions"].add(leaf.get("session") or leaf.get("id"))
        for model, value in leaf["by_model"].items():
            if _is_heavy(prices, model, config):
                role["heavy"][prices.resolve(model)] += value
    flagged, saving = [], 0.0
    for name, role in roles.items():
        heavy_cost = sum(role["heavy"].values())
        others = [r for other, r in roles.items() if other != name]
        other_calls = sum(r["calls"] for r in others)
        other_sessions = set().union(*(r["sessions"] for r in others)) if others else set()
        if (heavy_cost < HEAVY_SHARE * role["cost"] or len(role["sessions"]) < ROLE_MIN_SESSIONS
                or len(other_sessions) < ROLE_MIN_SESSIONS or not other_calls):
            continue
        rate = role["cost"] / role["calls"]
        other_rate = sum(r["cost"] for r in others) / other_calls
        if rate < ROLE_RATE_RATIO * other_rate:
            continue
        role_saving = ROLE_SHIFT_SHARE * sum(v * (1 - light / _input_price(prices, m)) for m, v in role["heavy"].items()
                                             if _input_price(prices, m) > light)
        saving += role_saving
        flagged.append(f"{name}: ${rate:.3f}/lượt ({role['calls']:,} lượt, {len(role['sessions'])} session, "
                       f"{heavy_cost / role['cost']:.0%} tiền ở model nặng) so với ${other_rate:.3f}/lượt ở vai trò khác "
                       f"({len(other_sessions)} session), gấp {rate / other_rate:.1f} lần")
    if not flagged or saving < MIN_SAVING:
        return None
    return {
        "id": "role-heavy-model",
        "title": f"Vai trò dùng model nặng tốn mỗi lượt gấp ≥{ROLE_RATE_RATIO:g} lần vai trò khác",
        "saving": saving, "saving_kind": "ước tính",
        "evidence": "; ".join(flagged) + ".",
        "action": f"Đặt model mặc định của session vai trò này là {config['light_model']} (/model hoặc --model khi mở session), "
                  f"chỉ đổi sang model nặng khi thiết kế/điều tra; subagent của vai trò này truyền model: sonnet. "
                  f"Ước tính giả định chuyển {ROLE_SHIFT_SHARE:.0%} lượt dùng model nặng sang {config['light_model']}, "
                  f"tiền giảm theo tỉ lệ giá input trong pricing.json.",
    }


RULES = (_inherited_heavy_agents, _outdated_models, _tiny_agents, _long_context, _coordinator, _cache_write_share,
         _role_heavy_model)


def recommend(leaves: list[dict], prices: PriceBook, config: dict) -> list[dict]:
    found = [tip for rule in RULES if (tip := rule(leaves, prices, config))]
    return sorted(found, key=lambda tip: -(tip["saving"] or 0))


def recommend_all(report: dict, prices: PriceBook) -> dict:
    context = {key: prices.data[key] for key in ("light_model", "successors", "heavy_families")}
    context["call_buckets"] = report["call_buckets"]
    by_project = defaultdict(list)
    for leaf in report["leaves"]:
        by_project[leaf["project"]].append(leaf)
    return {
        "all": recommend(report["leaves"], prices, context),
        "projects": {project: recommend(leaves, prices, context) for project, leaves in by_project.items()},
    }
