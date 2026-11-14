"""Makes a .txt copy of every code file, in txt_copies/ (same folder layout).

Run:  .venv/bin/python tools/make_txt_copies.py
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CODE_SUFFIXES = {".py", ".yaml", ".yml", ".html", ".css", ".js", ".md"}
SKIP_DIRS = {".venv", ".git", "txt_copies", "data", "out", "__pycache__", ".pytest_cache"}
EXTRA_FILES = {".env.example", "requirements.txt", "NOTICE"}


def main() -> None:
    out_root = ROOT / "txt_copies"
    count = 0
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file() or any(part in SKIP_DIRS for part in path.relative_to(ROOT).parts):
            continue
        if path.suffix not in CODE_SUFFIXES and path.name not in EXTRA_FILES:
            continue
        if path.name == "__init__.py" and not path.read_text(encoding="utf-8").strip():
            continue
        target = out_root / (str(path.relative_to(ROOT)) + ".txt")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        count += 1
    print(f"wrote {count} .txt copies to {out_root}")


if __name__ == "__main__":
    main()
