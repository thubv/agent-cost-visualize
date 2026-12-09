import argparse
import json
import re
import sys
import urllib.request
from dataclasses import dataclass
from datetime import date
from pathlib import Path

PAGE_URL = "https://platform.claude.com/docs/en/about-claude/pricing"
MARKDOWN_URL = PAGE_URL + ".md"
PRICING_FILE = Path(__file__).resolve().parent.parent / "pricing.json"
MODEL_SECTION = "model pricing"
FAST_SECTION = "fast mode pricing"
MIN_SHARED_MODELS = 0.5
TOLERANCE = 1e-6

PRICE = re.compile(r"\$\s*([\d,]*\.?\d+)\s*(?:USD\s*)?/\s*MTok", re.IGNORECASE)
MODEL_NAME = re.compile(r"^Claude ([A-Za-z]+) (\d+(?:\.\d+)?)$")
PROMPT_TIER = re.compile(r"prompts (up to|over) ([\d,]+) tokens", re.IGNORECASE)
COLUMNS = {
    "input": ("base input", "input"),
    "cache_write_5m": ("5m",),
    "cache_write_1h": ("1h",),
    "cache_read": ("cache hit", "hits"),
    "output": ("output",),
}


class SyncError(Exception):
    pass


@dataclass(frozen=True)
class Row:
    model: str
    tier: str | None
    threshold: int | None
    prices: dict[str, float]


def fetch(url: str = MARKDOWN_URL) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "agent-cost-visualize pricing-sync"})
    with urllib.request.urlopen(request, timeout=30) as response:
        if response.status != 200:
            raise SyncError(f"{url} trả HTTP {response.status}")
        return response.read().decode("utf-8")


def clean(cell: str) -> str:
    cell = re.sub(r"<sup>.*?</sup>", "", cell, flags=re.DOTALL)
    cell = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", cell)
    cell = re.sub(r"<[^>]+>|\*\*", "", cell)
    return " ".join(cell.split())


def section(markdown: str, title: str) -> list[str]:
    lines, inside = [], False
    for line in markdown.splitlines():
        heading = re.match(r"^(#{2,4})\s+(.*)$", line)
        if heading:
            if inside:
                break
            inside = heading.group(2).strip().lower() == title
            continue
        if inside:
            lines.append(line)
    return lines


def first_table(lines: list[str]) -> list[list[str]]:
    rows = []
    for line in lines:
        if line.lstrip().startswith("|"):
            cells = [clean(cell) for cell in line.strip().strip("|").split("|")]
            if not all(re.fullmatch(r":?-+:?", cell) for cell in cells):
                rows.append(cells)
        elif rows:
            break
    return rows


def parse_price(cell: str, where: str) -> float:
    match = PRICE.search(cell)
    if not match:
        raise SyncError(f"Không đọc được giá '{cell}' ở {where}")
    return float(match.group(1).replace(",", ""))


def parse_name(cell: str) -> tuple[str, str | None, int | None]:
    tier, threshold = None, None
    match = PROMPT_TIER.search(cell)
    if match:
        tier, threshold = ("base" if match.group(1).lower() == "up to" else "long"), int(match.group(2).replace(",", ""))
    name = cell.split("(", 1)[0].strip()
    match = MODEL_NAME.match(name)
    if not match:
        raise SyncError(f"Tên model lạ trong bảng giá: '{cell}'")
    return f"claude-{match.group(1).lower()}-{match.group(2).replace('.', '-')}", tier, threshold


def column_index(header: list[str]) -> dict[str, int]:
    lowered = [cell.lower() for cell in header]
    index = {}
    for field, keys in COLUMNS.items():
        found = [i for i, cell in enumerate(lowered) if i and any(key in cell for key in keys)]
        if field == "input":
            found = [i for i in found if "cache" not in lowered[i]]
        if len(found) != 1:
            raise SyncError(f"Không xác định được cột '{field}' trong tiêu đề {header}")
        index[field] = found[0]
    return index


def parse_model_table(markdown: str) -> list[Row]:
    table = first_table(section(markdown, MODEL_SECTION))
    if len(table) < 2:
        raise SyncError(f"Không thấy bảng giá trong mục '{MODEL_SECTION}' hoặc bảng rỗng")
    index = column_index(table[0])
    rows = []
    for cells in table[1:]:
        model, tier, threshold = parse_name(cells[0])
        prices = {field: parse_price(cells[i], model) for field, i in index.items()}
        rows.append(Row(model, tier, threshold, prices))
    return rows


def parse_fast_table(markdown: str) -> dict[str, tuple[float, float]]:
    table = first_table(section(markdown, FAST_SECTION))
    if len(table) < 2:
        raise SyncError(f"Không thấy bảng giá trong mục '{FAST_SECTION}' hoặc bảng rỗng")
    header = [cell.lower() for cell in table[0]]
    try:
        input_at, output_at = header.index("input"), header.index("output")
    except ValueError as error:
        raise SyncError(f"Tiêu đề bảng fast mode lạ: {table[0]}") from error
    fast = {}
    for cells in table[1:]:
        model = parse_name(cells[0])[0]
        fast[model] = (parse_price(cells[input_at], model), parse_price(cells[output_at], model))
    return fast


def close(a: float, b: float) -> bool:
    return abs(a - b) <= TOLERANCE * max(1.0, abs(a), abs(b))


def check_cache_writes(row: Row, data: dict) -> None:
    for field, multiplier in (("cache_write_5m", data["cache_write_5m_multiplier"]), ("cache_write_1h", data["cache_write_1h_multiplier"])):
        if not close(row.prices[field], row.prices["input"] * multiplier):
            raise SyncError(f"{row.model}: giá {field} {row.prices[field]} khác input × {multiplier}; pricing.py chưa biểu diễn được")


def build_entry(model: str, rows: list[Row], fast: tuple[float, float] | None, old: dict, data: dict) -> dict:
    base = next((row for row in rows if row.tier in (None, "base")), None)
    long = next((row for row in rows if row.tier == "long"), None)
    if base is None:
        raise SyncError(f"{model}: chỉ có dòng giá prompt dài, thiếu giá cơ bản")
    for row in rows:
        check_cache_writes(row, data)
    entry = dict(old)
    entry["input"], entry["output"] = base.prices["input"], base.prices["output"]
    read = base.prices["cache_read"]
    if "cache_read" in old or not close(read, base.prices["input"] * data["default_cache_read_multiplier"]):
        entry["cache_read"] = read
    else:
        entry.pop("cache_read", None)
    if fast:
        ratios = fast[0] / base.prices["input"], fast[1] / base.prices["output"]
        if not close(*ratios):
            raise SyncError(f"{model}: hệ số fast mode input {ratios[0]} khác output {ratios[1]}")
        entry["fast_multiplier"] = round(ratios[0], 4)
    else:
        entry.pop("fast_multiplier", None)
    if long:
        scale = long.prices["input"] / base.prices["input"]
        if not close(long.prices["cache_read"], read * scale):
            raise SyncError(f"{model}: giá cache đọc khi prompt dài không theo cùng tỉ lệ với input")
        entry["long_context"] = {"threshold": long.threshold, "input": long.prices["input"], "output": long.prices["output"]}
    else:
        entry.pop("long_context", None)
    return entry


def sync(data: dict, markdown: str, today: str) -> tuple[dict, list[str]]:
    rows = parse_model_table(markdown)
    fast = parse_fast_table(markdown)
    by_model: dict[str, list[Row]] = {}
    for row in rows:
        by_model.setdefault(row.model, []).append(row)
    unknown_fast = sorted(set(fast) - set(by_model))
    if unknown_fast:
        raise SyncError(f"Bảng fast mode có model không nằm trong bảng giá: {unknown_fast}")
    old_models = data["models"]
    shared = set(old_models) & set(by_model)
    if len(shared) < MIN_SHARED_MODELS * len(old_models):
        raise SyncError(f"Chỉ khớp {len(shared)}/{len(old_models)} model cũ; nghi trang đổi cấu trúc, không ghi")

    models = {model: build_entry(model, model_rows, fast.get(model), old_models.get(model, {}), data) for model, model_rows in by_model.items()}
    notes = []
    for model, entry in models.items():
        if model not in old_models:
            notes.append(f"Thêm {model}: {json.dumps(entry, ensure_ascii=False)}")
        elif entry != old_models[model]:
            notes.append(f"Đổi {model}: {json.dumps(old_models[model], ensure_ascii=False)} -> {json.dumps(entry, ensure_ascii=False)}")
    for model in old_models:
        if model not in models:
            models[model] = old_models[model]
            notes.append(f"Giữ {model}: không còn trên trang giá, vẫn giữ để tính transcript cũ")
    new_models_without_successor = [model for model in models if model not in old_models and model not in data.get("successors", {})]
    if new_models_without_successor:
        notes.append(f"Model mới chưa có trong successors (sửa tay nếu cần): {', '.join(new_models_without_successor)}")

    if models == old_models and list(models) == list(old_models):
        return data, notes
    updated = dict(data)
    updated["source"] = f"{PAGE_URL} (fetched {today})"
    updated["models"] = models
    return updated, notes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Cập nhật pricing.json từ trang giá chính thức của Anthropic")
    parser.add_argument("--file", type=Path, default=PRICING_FILE)
    parser.add_argument("--page", type=Path, help="Đọc trang giá dạng Markdown từ file thay vì tải")
    parser.add_argument("--today", default=date.today().isoformat())
    args = parser.parse_args(argv)
    try:
        data = json.loads(args.file.read_text(encoding="utf-8"))
        markdown = args.page.read_text(encoding="utf-8") if args.page else fetch()
        updated, notes = sync(data, markdown, args.today)
    except (SyncError, OSError, ValueError, KeyError) as error:
        print(f"pricing-sync lỗi, không ghi {args.file}: {error}", file=sys.stderr)
        return 1
    for note in notes:
        print(f"- {note}")
    if updated is data:
        print("Giá không đổi.")
        return 0
    args.file.write_text(json.dumps(updated, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Đã cập nhật {args.file}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
