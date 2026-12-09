import argparse
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN_NAME = "agent-cost"
INCLUDED_FILES = ["LICENSE", "README.md", "pricing.json"]
INCLUDED_DIRS = [".claude-plugin", "agent_cost", "commands", "skills"]
EXCLUDED_PARTS = {"__pycache__", ".DS_Store"}
FIXED_ZIP_TIME = (1980, 1, 1, 0, 0, 0)


def plugin_version() -> str:
    manifest = ROOT / ".claude-plugin" / "plugin.json"
    return json.loads(manifest.read_text(encoding="utf-8"))["version"]


def plugin_files() -> list[Path]:
    files = [ROOT / name for name in INCLUDED_FILES]
    for directory in INCLUDED_DIRS:
        files += [
            path for path in (ROOT / directory).rglob("*")
            if path.is_file() and not EXCLUDED_PARTS & set(path.parts) and path.suffix != ".pyc"
        ]
    return sorted(files)


def build_zip(out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    archive = out_dir / f"{PLUGIN_NAME}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in plugin_files():
            info = zipfile.ZipInfo(f"{PLUGIN_NAME}/{path.relative_to(ROOT).as_posix()}", FIXED_ZIP_TIME)
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, path.read_bytes())
    return archive


def main() -> int:
    parser = argparse.ArgumentParser(description="Đóng gói plugin agent-cost thành file zip")
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    parser.add_argument("--tag", help="tag git dạng vX.Y.Z; phải khớp version trong plugin.json")
    args = parser.parse_args()

    version = plugin_version()
    if args.tag and args.tag.removeprefix("v") != version:
        print(f"tag {args.tag} không khớp version {version} trong .claude-plugin/plugin.json", file=sys.stderr)
        return 1
    print(build_zip(args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
