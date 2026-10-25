"""Copy API keys from another tool's .env file (e.g. OpenMontage) into AICut's config.toml.

    python -m aicut_agent.import_keys [path\\to\\.env] [--overwrite]

Only keys AICut uses are copied, and by default only into settings that are still empty.
Values are never printed.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from .config import Config

DEFAULT_ENV = Path(r"C:\WuXiang\Dev\OpenMontage\.env")

# env name -> (section, key)
MAPPING: dict[str, tuple[str, str]] = {
    "PEXELS_API_KEY": ("stock", "pexels_key"),
    "PIXABAY_API_KEY": ("stock", "pixabay_key"),
    "FREESOUND_API_KEY": ("stock", "freesound_key"),
    "JAMENDO_CLIENT_ID": ("stock", "jamendo_client_id"),
    "AZURE_SPEECH_KEY": ("tts", "azure_key"),
    "AZURE_SPEECH_REGION": ("tts", "azure_region"),
}


def parse_env(text: str) -> dict[str, str]:
    """KEY=VALUE lines; '#' comments (whole line or after whitespace) and quotes are dropped."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        m = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$", line)
        if not m:
            continue
        value = m.group(2).strip()
        if value[:1] in ("'", '"'):
            q = value[0]
            end = value.find(q, 1)
            value = value[1:end] if end > 0 else value[1:]
        else:
            value = re.sub(r"(^|\s+)#.*$", "", value).strip()
        if value:
            out[m.group(1)] = value
    return out


def import_keys(cfg: Config, env: dict[str, str], overwrite: bool = False) -> tuple[list[str], list[str]]:
    """Returns (copied, skipped) as 'ENV -> section.key' strings."""
    changes: dict[str, dict[str, str]] = {}
    copied, skipped = [], []
    for name, (section, key) in MAPPING.items():
        if name not in env:
            continue
        label = f"{name} -> {section}.{key}"
        current = cfg._data.get(section, {}).get(key)  # the file only; env fallbacks do not count
        if current and not overwrite:
            skipped.append(label + "（已有值）")
            continue
        changes.setdefault(section, {})[key] = env[name]
        copied.append(label)
    if changes:
        cfg.update(changes)
    return copied, skipped


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("env", nargs="?", default=str(DEFAULT_ENV))
    ap.add_argument("--overwrite", action="store_true", help="replace values AICut already has")
    a = ap.parse_args(argv)
    path = Path(a.env)
    if not path.exists():
        print(f"找不到 {path}")
        return 1
    cfg = Config()
    copied, skipped = import_keys(cfg, parse_env(path.read_text(encoding="utf-8-sig")), a.overwrite)
    for line in copied:
        print("已导入", line)
    for line in skipped:
        print("跳过", line)
    if not copied and not skipped:
        print("没有找到 AICut 用得上的 key")
    print("配置文件：", cfg.path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
