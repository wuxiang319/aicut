"""Fix wrong Simplified Chinese strings in Shotcut's translation files (idempotent).

    python scripts\\fix_zh_translations.py

The .qm files are generated from these .ts files by build-shotcut.ps1.
"""
import re
import sys
from pathlib import Path

TS = Path(__file__).resolve().parents[1] / "third_party" / "shotcut" / "translations"
FILES = ["shotcut_zh_CN.ts", "shotcut_zh-Hans.ts"]

# source text -> correct translation
FIXES = {
    "Slow Zoom In": "缓慢放大",
    "Slow Zoom Out": "缓慢缩小",
    "Dissolve": "溶解",
    "Trails": "拖影",
    "Slow Zoom In, Move Up Left": "慢速放大，向左上移动",
}


def fix(text: str) -> tuple[str, int]:
    count = 0
    for src, good in FIXES.items():
        pat = re.compile(r"(<source>" + re.escape(src) + r"</source>\s*(?:<[^t][^>]*>[^<]*</[^>]+>\s*)*<translation)"
                         r"(?: type=\"[^\"]*\")?>([^<]*)(</translation>)")

        def repl(m):
            nonlocal count
            if m.group(2) != good:
                count += 1
            return f"{m.group(1)}>{good}{m.group(3)}"

        text = pat.sub(repl, text)
    return text, count


def main() -> int:
    for name in FILES:
        path = TS / name
        if not path.exists():
            continue
        old = path.read_text(encoding="utf-8")
        new, n = fix(old)
        if new != old:
            path.write_text(new, encoding="utf-8", newline="")
        print(f"{name}: {n} fixed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
