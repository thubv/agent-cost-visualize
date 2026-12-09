import json
from pathlib import Path

from . import paths

DEFAULTS = Path(__file__).with_name("defaults.json")
BILLING_LABELS = {
    "api": "Tiền tính theo giá API công khai: khớp hóa đơn nếu trả bằng API key; gói seat (Pro/Max, Team/Enterprise seat) không trả theo số này",
    "usage": "Tiền tính theo giá API: khớp hóa đơn gói Enterprise usage-based và phần extra usage",
    "seat": "Gói seat: hóa đơn là phí seat cố định, số này chỉ quy ra giá API để so sánh",
}


def load(path: Path | None = None) -> dict:
    config = json.loads(DEFAULTS.read_text(encoding="utf-8"))
    user_path = path or paths.user_config()
    if user_path.exists():
        user = json.loads(user_path.read_text(encoding="utf-8"))
        config["roles"]["rules"] = user.get("roles", {}).get("rules", []) + config["roles"]["rules"]
        config["roles"]["untitled_role"] = user.get("roles", {}).get("untitled_role", config["roles"]["untitled_role"])
        for key in ("markers", "brief_patterns"):
            config["dispatch"][key] = config["dispatch"][key] + user.get("dispatch", {}).get(key, [])
        for key in ("workspace_root", "worktree_suffixes"):
            if key in user:
                config[key] = user[key]
        config["billing"] = {**config["billing"], **user.get("billing", {})}
        config["model_aliases"] = {**config["model_aliases"], **user.get("model_aliases", {})}
    _check_billing(config["billing"])
    if config["workspace_root"]:
        config["workspace_root"] = str(Path(config["workspace_root"]).expanduser())
    return config


def _check_billing(billing: dict) -> None:
    if billing["plan"] not in BILLING_LABELS:
        raise ValueError(f"billing.plan phải là một trong {sorted(BILLING_LABELS)}, đang là {billing['plan']!r}")
    if not 0 <= billing["discount"] < 1:
        raise ValueError(f"billing.discount là tỉ lệ chiết khấu trong [0, 1), đang là {billing['discount']!r}")


def billing_label(billing: dict) -> str:
    label = BILLING_LABELS[billing["plan"]]
    if billing["discount"]:
        label += f"; đã trừ chiết khấu hợp đồng {billing['discount']:.0%} (theo config người dùng)"
    return label
