import hashlib
import json
import os
import re
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

CACHE_VERSION = 4
WINDOWS_MAX_WORKERS = 61
SPAWN_TOOLS = {"Agent", "Task"}
INTERESTING = ('"usage"', 'title"', '"agent-name"', '"tool_use"', '"bridge-session"')
KEY_LENGTH = 80
DEFAULT_DISPATCH = {"markers": ["tmux send-keys"], "brief_patterns": []}
MIN_MESSAGE = 30
QUOTED = re.compile(r'"((?:[^"\\]|\\.){%d,})"|\'([^\']{%d,})\'' % (MIN_MESSAGE, MIN_MESSAGE), re.DOTALL)


def message_key(text: str) -> str | None:
    text = re.sub(r"\s+", " ", re.sub(r"\\(.)", r"\1", text)).strip()
    return text[:KEY_LENGTH] if len(text) >= MIN_MESSAGE else None


def _prompt_text(entry: dict) -> str | None:
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list) and not any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
        text = " ".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    else:
        return None
    return None if text.lstrip().startswith("<") else text


def _sent_keys(command: str) -> list[str]:
    keys = (message_key(a or b) for a, b in QUOTED.findall(command))
    return [key for key in keys if key]


def _usage_row(entry: dict) -> list | None:
    message = entry.get("message")
    if not isinstance(message, dict):
        return None
    usage = message.get("usage")
    model = message.get("model")
    if not usage or not model or model == "<synthetic>":
        return None
    creation = usage.get("cache_creation") or {}
    write_total = usage.get("cache_creation_input_tokens") or 0
    write_1h = min(creation.get("ephemeral_1h_input_tokens") or 0, write_total)
    write_5m = write_total - write_1h
    server_tools = usage.get("server_tool_use") or {}
    return [
        message.get("id") or entry.get("requestId") or entry.get("uuid"),
        entry.get("timestamp"),
        model,
        usage.get("speed"),
        usage.get("input_tokens") or 0,
        write_5m,
        write_1h,
        usage.get("cache_read_input_tokens") or 0,
        usage.get("output_tokens") or 0,
        server_tools.get("web_search_requests") or 0,
        entry.get("sessionId"),
        entry.get("agentId"),
    ]


def parse_file(path: str, dispatch: dict | None = None) -> dict:
    dispatch = dispatch or DEFAULT_DISPATCH
    markers = dispatch["markers"]
    briefs = [re.compile(pattern, re.DOTALL) for pattern in dispatch["brief_patterns"]]
    calls: dict[str, list] = {}
    titles = {"custom": None, "ai": None, "agent": None}
    spawn_ids: list[str] = []
    prompts: list[list] = []
    sent: list[list] = []
    bridge = None
    cwd = None
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            is_prompt = ('"type":"user"' in line or '"type": "user"' in line) and '"tool_result"' not in line
            if not is_prompt and not any(marker in line for marker in INTERESTING):
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            kind = entry.get("type")
            if kind == "custom-title":
                titles["custom"] = entry.get("customTitle")
                continue
            if kind == "ai-title":
                titles["ai"] = entry.get("aiTitle")
                continue
            if kind == "agent-name":
                titles["agent"] = entry.get("agentName")
                continue
            if kind == "bridge-session":
                bridge = bridge or entry.get("bridgeSessionId") or None
                continue
            cwd = cwd or entry.get("cwd")
            if kind == "user":
                text = _prompt_text(entry)
                if text:
                    extracted = [m.group(1) for m in (b.search(text) for b in briefs) if m]
                    for key in {message_key(text), *map(message_key, extracted)} - {None}:
                        prompts.append([key, entry.get("timestamp")])
                continue
            row = _usage_row(entry)
            if row is None:
                continue
            previous = calls.get(row[0])
            if previous is None or row[8] >= previous[8]:
                calls[row[0]] = row
            content = entry["message"].get("content")
            if not isinstance(content, list):
                continue
            for block in content:
                if not isinstance(block, dict) or block.get("type") != "tool_use":
                    continue
                if block.get("name") in SPAWN_TOOLS:
                    spawn_ids.append(block.get("id"))
                command = str((block.get("input") or {}).get("command") or "")
                if any(marker in command for marker in markers):
                    sent += [[key, entry.get("timestamp")] for key in _sent_keys(command)]
    return {"calls": list(calls.values()), "titles": titles, "spawn_ids": spawn_ids, "cwd": cwd,
            "prompts": prompts, "sent": sent, "bridge": bridge}


def _cache_path(cache_dir: Path, path: Path) -> Path:
    return cache_dir / (hashlib.sha1(str(path).encode()).hexdigest() + ".json")


def _parse_cached(args: tuple[str, str | None, dict]) -> tuple[str, dict]:
    path_str, cache_dir_str, dispatch = args
    path = Path(path_str)
    stat = path.stat()
    stamp = [CACHE_VERSION, stat.st_size, stat.st_mtime_ns, json.dumps(dispatch, sort_keys=True)]
    cache_file = _cache_path(Path(cache_dir_str), path) if cache_dir_str else None
    if cache_file and cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if cached.get("stamp") == stamp:
                return path_str, cached["data"]
        except (json.JSONDecodeError, OSError):
            pass
    data = parse_file(path_str, dispatch)
    if cache_file:
        cache_file.write_text(json.dumps({"stamp": stamp, "data": data}), encoding="utf-8")
    return path_str, data


def scan(projects_dir: Path, name_filter: str | None, cache_dir: Path | None,
         dispatch: dict | None = None) -> dict[str, dict]:
    files = [
        str(path)
        for path in projects_dir.glob("*/**/*.jsonl")
        if not name_filter or name_filter.lower() in path.relative_to(projects_dir).parts[0].lower()
    ]
    if cache_dir:
        cache_dir.mkdir(parents=True, exist_ok=True)
    jobs = [(path, str(cache_dir) if cache_dir else None, dispatch or DEFAULT_DISPATCH) for path in files]
    with ProcessPoolExecutor(max_workers=min(os.cpu_count() or 1, WINDOWS_MAX_WORKERS)) as pool:
        return dict(pool.map(_parse_cached, jobs, chunksize=8))
