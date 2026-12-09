import json
import re
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path

from .pricing import COMPONENTS, PriceBook, Usage
from .scan import MIN_MESSAGE

WORKTREE_MARKERS = ("/.claude/worktrees/", "\\.claude\\worktrees\\", "--claude-worktrees-")
LINK_WINDOW = timedelta(minutes=30)
INFERRED_COORDINATOR = "PM (suy ra)"
LINK_SLACK = timedelta(minutes=1)
CALL_BUCKETS = (25, 50, 100, 200, 400, 800)
COST_DIGITS = 6
INTERNAL_FIELDS = ("position", "model_tokens", "bridge", "titled")


class RoleMapper:
    def __init__(self, data: dict):
        self.rules = [(re.compile(rule["pattern"]), rule["role"]) for rule in data["rules"]]
        self.untitled = data["untitled_role"]

    def role(self, title: str | None) -> str:
        if not title:
            return self.untitled
        for pattern, role in self.rules:
            match = pattern.search(title.strip())
            if match:
                return match.expand(role)
        return title.strip()


def _strip_worktree(text: str) -> str:
    for marker in WORKTREE_MARKERS:
        text = text.split(marker)[0]
    return text


@lru_cache(maxsize=None)
def _git_root(path: Path) -> Path | None:
    for candidate in (path, *path.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def _project_from_cwd(cwd: str, workspace_root: Path | None, suffixes: tuple[str, ...]) -> str:
    path = Path(_strip_worktree(cwd))
    name = None
    if workspace_root:
        try:
            name = path.relative_to(workspace_root).parts[0]
        except (ValueError, IndexError):
            name = None
    if name is None:
        root = _git_root(path)
        name = (root or path).name
    for suffix in suffixes:
        name = name.removesuffix(suffix)
    return name or path.name


def _project_names(parsed: dict[str, dict], projects_dir: Path, workspace_root: Path | None,
                   suffixes: tuple[str, ...]) -> dict[str, str]:
    cwds: dict[str, Counter] = defaultdict(Counter)
    for path, data in parsed.items():
        folder = Path(path).relative_to(projects_dir).parts[0]
        if data["cwd"]:
            cwds[folder][_project_from_cwd(data["cwd"], workspace_root, suffixes)] += 1
    names = {}
    for folder in {Path(p).relative_to(projects_dir).parts[0] for p in parsed}:
        if cwds[folder]:
            names[folder] = cwds[folder].most_common(1)[0][0]
        else:
            names[folder] = _strip_worktree(folder).split("-")[-1] or folder
    return names


def _parse_time(timestamp: str | None) -> datetime | None:
    return datetime.fromisoformat(timestamp.replace("Z", "+00:00")) if timestamp else None


def _dispatch_links(parsed: dict[str, dict], session_of_leaf: dict[str, str]) -> list[dict]:
    received: dict[str, list[tuple[datetime, str, str]]] = defaultdict(list)
    for data in parsed.values():
        receiver = session_of_leaf[data["leaf"]]
        if data["leaf"].startswith("s:"):
            for key, timestamp in data["prompts"]:
                when = _parse_time(timestamp)
                if when:
                    received[key[:MIN_MESSAGE]].append((when, receiver, key))
    edges: dict[tuple[str, str], dict] = {}
    for data in parsed.values():
        sender = session_of_leaf[data["leaf"]]
        for key, timestamp in data["sent"]:
            sent_at = _parse_time(timestamp)
            if not sent_at:
                continue
            matches = sorted(
                (when, receiver) for when, receiver, full in received.get(key[:MIN_MESSAGE], ())
                if receiver != sender and (full.startswith(key) or key.startswith(full))
                and sent_at - LINK_SLACK <= when <= sent_at + LINK_WINDOW
            )
            if not matches:
                continue
            when, receiver = matches[0]
            edge = edges.setdefault((sender, receiver), {"from": sender, "to": receiver, "count": 0, "first": when.isoformat()})
            edge["count"] += 1
    return list(edges.values())


def _local_day(timestamp: str | None) -> str | None:
    if not timestamp:
        return None
    return datetime.fromisoformat(timestamp.replace("Z", "+00:00")).astimezone().date().isoformat()


def _empty_leaf(**fields) -> dict:
    return {
        **fields,
        "tokens": dict.fromkeys(COMPONENTS, 0),
        "cost": dict.fromkeys(COMPONENTS, 0.0),
        "calls": 0,
        "by_model": {},
        "model_calls": {},
        "model_tokens": {},
        "position": 0,
        "daily": {},
        "curve": [[0, 0.0, 0] for _ in range(len(CALL_BUCKETS) + 1)],
        "first": None,
    }


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def build(parsed: dict[str, dict], projects_dir: Path, prices: PriceBook, config: dict,
          since: date | None = None, until: date | None = None) -> dict:
    roles = RoleMapper(config["roles"])
    workspace_root = Path(config["workspace_root"]) if config.get("workspace_root") else None
    project_of_folder = _project_names(parsed, projects_dir, workspace_root, tuple(config["worktree_suffixes"]))
    leaves: dict[str, dict] = {}
    session_titles: dict[str, str | None] = {}
    spawn_owner: dict[str, str] = {}
    agent_files: list[tuple[str, Path]] = []

    for path_str, data in parsed.items():
        path = Path(path_str)
        rel = path.relative_to(projects_dir)
        project = project_of_folder[rel.parts[0]]
        if len(rel.parts) == 2:
            session_id = path.stem
            title_file = _read_json(path.parent / session_id / "custom-title.json")
            custom = data["titles"]["custom"] or title_file.get("customTitle") or data["titles"]["agent"]
            session_titles[session_id] = custom
            leaves[f"s:{session_id}"] = _empty_leaf(
                id=f"s:{session_id}", parent=None, kind="session", project=project, session=session_id,
                role=roles.role(custom), name=custom or data["titles"]["ai"] or session_id[:8],
                titled=bool(custom), bridge=data["bridge"],
            )
        else:
            agent_files.append((path_str, path))
            for tool_use_id in data["spawn_ids"]:
                spawn_owner[tool_use_id] = _agent_key(rel.parts[1], path)

    for path_str, path in agent_files:
        rel = path.relative_to(projects_dir)
        session_id = rel.parts[1]
        project = project_of_folder[rel.parts[0]]
        session_key = f"s:{session_id}"
        if session_key not in leaves:
            custom = _read_json(path.parents[1] / "custom-title.json").get("customTitle")
            session_titles[session_id] = custom
            leaves[session_key] = _empty_leaf(
                id=session_key, parent=None, kind="session", project=project, session=session_id,
                role=roles.role(custom), name=custom or session_id[:8], titled=bool(custom), bridge=None,
            )
        meta = _read_json(path.parent / (path.stem + ".meta.json"))
        agent_key = _agent_key(session_id, path)
        parent_agent = meta.get("parentAgentId")
        fallback = f"a:{session_id}:{parent_agent}" if parent_agent else session_key
        parent = spawn_owner.get(meta.get("toolUseId"), fallback)
        leaves[agent_key] = _empty_leaf(
            id=agent_key, parent=parent if parent != agent_key else session_key, kind="agent",
            project=project, session=session_id, role=leaves[session_key]["role"],
            name=meta.get("description") or meta.get("agentType") or agent_key,
            agent_type=meta.get("agentType"), requested_model=meta.get("model"),
        )

    for leaf in leaves.values():
        if leaf["kind"] == "agent" and leaf["parent"] not in leaves:
            leaf["parent"] = f"s:{leaf['session']}"

    _inherit_bridge_roles(leaves)
    for leaf in leaves.values():
        if leaf["kind"] == "agent":
            leaf["role"] = leaves[f"s:{leaf['session']}"]["role"]

    for path_str, data in parsed.items():
        path = Path(path_str)
        rel = path.relative_to(projects_dir)
        data["leaf"] = f"s:{path.stem}" if len(rel.parts) == 2 else _agent_key(rel.parts[1], path)
    links = _dispatch_links(parsed, {key: f"s:{leaf['session']}" for key, leaf in leaves.items()})
    _infer_coordinator_roles(leaves, links)

    seen: set[str] = set()
    stats = Counter()
    owner: dict[str, tuple] = {}
    for data in parsed.values():
        leaf_key = data["leaf"]
        for row in data["calls"]:
            message_id, output, session_id, agent_id = row[0], row[8], row[10], row[11]
            own = agent_id == leaf_key[2:] if leaf_key.startswith("a:") else session_id == leaf_key[2:] and not agent_id
            score = (own, output)
            current = owner.get(message_id)
            if current is None or score > current[0]:
                owner[message_id] = (score, leaf_key)
            if current is not None:
                stats["duplicate_copies"] += 1

    unpriced = Counter()
    for data in sorted(parsed.values(), key=lambda d: min((c[1] or "~" for c in d["calls"]), default="~")):
        leaf = leaves[data["leaf"]]
        for message_id, timestamp, model, speed, inp, w5, w1h, read, out, _web, _session, _agent in data["calls"]:
            if owner[message_id][1] != data["leaf"] or message_id in seen:
                continue
            seen.add(message_id)
            position = leaf["position"]
            leaf["position"] += 1
            day = _local_day(timestamp)
            if day and ((since and day < since.isoformat()) or (until and day > until.isoformat())):
                continue
            usage = Usage(inp, w5, w1h, read, out)
            cost = prices.cost(model, usage, speed)
            if cost is None:
                unpriced[model] += 1
                cost = dict.fromkeys(COMPONENTS, 0.0)
            total = sum(cost.values())
            point = leaf["curve"][bisect_right(CALL_BUCKETS, position)]
            point[0] += 1
            point[1] += total
            point[2] += usage.prompt_tokens
            leaf["calls"] += 1
            for component, tokens in zip(COMPONENTS, (inp, w5 + w1h, read, out)):
                leaf["tokens"][component] += tokens
                leaf["cost"][component] += cost[component]
            leaf["by_model"][model] = leaf["by_model"].get(model, 0.0) + total
            leaf["model_calls"][model] = leaf["model_calls"].get(model, 0) + 1
            model_tokens = leaf["model_tokens"].setdefault(model, [0, 0])
            model_tokens[0] += usage.prompt_tokens
            model_tokens[1] += read
            if day:
                parts = leaf["daily"].setdefault(day, [0.0] * len(COMPONENTS))
                for index, component in enumerate(COMPONENTS):
                    parts[index] += cost[component]
            if speed == "fast":
                _add_call(leaf, "fast", total)
            if prices.is_regional(model):
                _add_call(leaf, "regional", total)
            if timestamp:
                leaf["first"] = min(filter(None, (leaf["first"], timestamp)))
            stats["calls"] += 1

    kept = {key: leaves[key] for key in _with_ancestors(leaves)}
    role_rows = role_model(kept.values(), prices)
    for leaf in kept.values():
        _slim(leaf)
    return {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "range": {"since": since.isoformat() if since else None, "until": until.isoformat() if until else None},
        "stats": {**stats, "files": len(parsed)},
        "unpriced_models": dict(unpriced),
        "call_buckets": list(CALL_BUCKETS),
        "links": [link for link in links if link["from"] in kept and link["to"] in kept],
        "leaves": list(kept.values()),
        "role_model": role_rows,
        "model_ids": model_ids(kept.values(), prices),
    }


def _add_call(leaf: dict, field: str, cost: float) -> None:
    calls, total = leaf.get(field, (0, 0.0))
    leaf[field] = [calls + 1, total + cost]


def model_ids(leaves, prices: PriceBook) -> dict[str, str]:
    return {raw: prices.resolve(raw) or raw for leaf in leaves for raw in leaf["by_model"]}


def _slim(leaf: dict) -> None:
    for field in INTERNAL_FIELDS:
        leaf.pop(field, None)
    if leaf["kind"] == "agent":
        del leaf["curve"]
    else:
        leaf["curve"] = [[count, round(cost, COST_DIGITS), tokens] for count, cost, tokens in leaf["curve"]]
    for field in ("cost", "by_model"):
        leaf[field] = {key: round(value, COST_DIGITS) for key, value in leaf[field].items()}
    leaf["daily"] = {day: [round(value, COST_DIGITS) for value in parts] for day, parts in leaf["daily"].items()}
    for field in ("fast", "regional"):
        if field in leaf:
            leaf[field][1] = round(leaf[field][1], COST_DIGITS)


ROLE_MODEL_PARTS = {"session": "self", "agent": "subagent"}


def role_model(leaves, prices: PriceBook) -> list[dict]:
    groups: dict[tuple, dict] = {}
    for leaf in leaves:
        for raw_model, cost in leaf["by_model"].items():
            model = prices.resolve(raw_model) or raw_model
            key = (leaf["project"], leaf["role"], model, ROLE_MODEL_PARTS[leaf["kind"]])
            row = groups.setdefault(key, {
                "project": key[0], "role": key[1], "model": key[2], "part": key[3], "priced": model in prices.models,
                "cost": 0.0, "calls": 0, "prompt_tokens": 0, "cache_read_tokens": 0, "sessions": set(), "agents": set(),
            })
            prompt, read = leaf["model_tokens"].get(raw_model, (0, 0))
            row["cost"] += cost
            row["calls"] += leaf["model_calls"].get(raw_model, 0)
            row["prompt_tokens"] += prompt
            row["cache_read_tokens"] += read
            row["sessions"].add(leaf["session"])
            if leaf["kind"] == "agent":
                row["agents"].add(leaf["id"])
    rows = []
    for row in groups.values():
        sessions, agents = row.pop("sessions"), row.pop("agents")
        rows.append({
            **row, "sessions": len(sessions), "agents": len(agents),
            "cost_per_call": row["cost"] / row["calls"] if row["calls"] else 0.0,
            "cache_hit": row["cache_read_tokens"] / row["prompt_tokens"] if row["prompt_tokens"] else 0.0,
        })
    return sorted(rows, key=lambda row: (-row["cost"], row["project"], row["role"], row["model"], row["part"]))


def _agent_key(session_id: str, path: Path) -> str:
    return f"a:{session_id}:{path.stem.removeprefix('agent-')}"


def _inherit_bridge_roles(leaves: dict[str, dict]) -> None:
    roles_by_bridge: dict[str, Counter] = defaultdict(Counter)
    for leaf in leaves.values():
        if leaf["kind"] == "session" and leaf["titled"] and leaf["bridge"]:
            roles_by_bridge[leaf["bridge"]][leaf["role"]] += 1
    for leaf in leaves.values():
        if leaf["kind"] == "session" and not leaf["titled"] and roles_by_bridge.get(leaf["bridge"]):
            leaf["role"] = roles_by_bridge[leaf["bridge"]].most_common(1)[0][0]
            leaf["role_source"] = "bridge"


def _infer_coordinator_roles(leaves: dict[str, dict], links: list[dict]) -> None:
    partners: dict[str, set[str]] = defaultdict(set)
    for link in links:
        partners[link["from"]].add(leaves[link["to"]]["role"])
        partners[link["to"]].add(leaves[link["from"]]["role"])
    for key, roles_seen in partners.items():
        leaf = leaves[key]
        if not leaf["titled"] and leaf.get("role_source") != "bridge" and len({r for r in roles_seen if r.startswith("Dev ")}) >= 2:
            leaf["role"] = INFERRED_COORDINATOR
            leaf["role_source"] = "link"
    for leaf in leaves.values():
        if leaf["kind"] == "agent":
            leaf["role"] = leaves[f"s:{leaf['session']}"]["role"]


def _with_ancestors(leaves: dict[str, dict]) -> list[str]:
    keep: set[str] = set()
    for key, leaf in leaves.items():
        if not leaf["calls"]:
            continue
        while key in leaves and key not in keep:
            keep.add(key)
            key = leaves[key]["parent"]
    return [key for key in leaves if key in keep]
