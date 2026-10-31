"""Builds the 创建 PPT layout gallery (sidecar/src/aicut_agent/pptmaker/gallery/).

Source: the 44 qualitative-structure templates that ppt-master 4.x removed (they are still in the
old skill copy at ~/.kiro/skills/ppt-master/templates/charts/). Each one is re-coloured to the IBM
Carbon palette of ibm-ppt-style-skill, switched to its fonts, and rewritten to pass the new
ppt-master Quick checker (filters on shapes instead of <g>, markers that match their line, ...).

    python scripts/build_ppt_gallery.py [--old <old charts dir>] [--new <ppt-master-new dir>]

Run it once after changing the mapping below; then check every page with the new checker
(the script does that at the end when --new is given) and look at them.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sidecar/src"))
from aicut_agent.pptmaker import svgfix  # noqa: E402

HOME = Path.home()
OLD = HOME / ".kiro/skills/ppt-master/templates/charts"
NEW = HOME / ".kiro/skills/ppt-master-new"
OUT = Path(__file__).resolve().parents[1] / "sidecar/src/aicut_agent/pptmaker/gallery"

# Tailwind (old templates) -> IBM Carbon (ibm-ppt-style-skill visual-system)
COLORS = {
    "#0F172A": "#161616", "#1E293B": "#161616", "#111827": "#161616", "#1F2937": "#262626",
    "#334155": "#393939", "#475569": "#525252", "#374151": "#393939", "#4B5563": "#525252",
    "#64748B": "#6F6F6F", "#6B7280": "#6F6F6F", "#94A3B8": "#8D8D8D", "#9CA3AF": "#8D8D8D",
    "#CBD5E1": "#C6C6C6", "#D1D5DB": "#C6C6C6", "#E5E7EB": "#E0E0E0",
    "#F1F5F9": "#F4F4F4", "#F3F4F6": "#F4F4F4", "#F0F0F0": "#F4F4F4", "#F9FAFB": "#F8FAFC",
    "#3B82F6": "#0F62FE", "#2563EB": "#0F62FE", "#1D4ED8": "#0043CE", "#1E40AF": "#0043CE",
    "#1E3A8A": "#002D9C", "#60A5FA": "#4589FF", "#93C5FD": "#A6C8FF", "#BFDBFE": "#D0E2FF",
    "#DBEAFE": "#D0E2FF", "#EFF6FF": "#EDF5FF",
    "#0EA5E9": "#1192E8", "#0284C7": "#0072C3", "#38BDF8": "#33B1FF", "#E0F2FE": "#E5F6FF",
    "#06B6D4": "#1192E8", "#14B8A6": "#009D9A", "#0D9488": "#007D79", "#CCFBF1": "#D9FBFB",
    "#6366F1": "#0043CE", "#4F46E5": "#0043CE", "#4338CA": "#002D9C", "#3730A3": "#002D9C",
    "#818CF8": "#4589FF", "#A5B4FC": "#A6C8FF", "#C7D2FE": "#D0E2FF", "#E0E7FF": "#D0E2FF",
    "#EEF2FF": "#EDF5FF",
    "#8B5CF6": "#8A3FFC", "#7C3AED": "#6929C4", "#A78BFA": "#A56EFF", "#DDD6FE": "#E8DAFF",
    "#EDE9FE": "#F6F2FF", "#F5F3FF": "#F6F2FF", "#A855F7": "#8A3FFC", "#EC4899": "#D02670",
    "#10B981": "#198038", "#059669": "#198038", "#047857": "#0E6027", "#34D399": "#42BE65",
    "#6EE7B7": "#6FDC8C", "#A7F3D0": "#A7F0BA", "#D1FAE5": "#DEFBE6", "#ECFDF5": "#DEFBE6",
    "#22C55E": "#24A148", "#16A34A": "#198038", "#DCFCE7": "#DEFBE6",
    "#F59E0B": "#FF832B", "#D97706": "#EB6200", "#FBBF24": "#F1C21B", "#FCD34D": "#F1C21B",
    "#FDE68A": "#FDDC69", "#FEF3C7": "#FFF8E1", "#FFFBEB": "#FFF8E1", "#F97316": "#FF832B",
    "#EA580C": "#EB6200", "#FED7AA": "#FFD9BE", "#FFF7ED": "#FFF2E8",
    "#F43F5E": "#DA1E28", "#E11D48": "#DA1E28", "#BE123C": "#A2191F", "#EF4444": "#DA1E28",
    "#DC2626": "#DA1E28", "#B91C1C": "#A2191F", "#FB7185": "#FF8389", "#FDA4AF": "#FFB3B8",
    "#FECDD3": "#FFD7D9", "#FFE4E6": "#FFF1F3", "#FFF1F2": "#FFF1F3", "#FEE2E2": "#FFF1F3",
    "#FEF2F2": "#FFF1F3",
}
HEAD = "Arial, 'Microsoft YaHei', sans-serif"
BODY = "Calibri, 'Microsoft YaHei', sans-serif"

# Which IBM-style components a structure is (for the planner); the rest keep their old summary.
IBM_HINTS = {
    "icon_grid": "3-6 个并列要点/能力/收益（无先后）",
    "kpi_cards": "4-8 个关键数字（KPI、指标）",
    "numbered_steps": "3-6 个有序步骤/阶段",
    "vertical_pillars": "3-5 个独立类别，每类若干要点",
    "consulting_table": "密集表格（行×列）",
    "comparison_table": "现状→目标→方式 转换链 / 多对象多维度对比",
    "agenda_list": "目录 / 议程",
    "layered_architecture": "分层架构（接入层、服务层、数据层…）",
    "client_server_flow": "系统间调用 / 端到端链路",
    "hub_spoke": "一个中心 + 多个周边（平台与能力、核心与生态）",
    "process_flow": "带分支或判断的流程",
    "pipeline_with_stages": "流水线 / 数据管道的阶段",
    "module_composition": "系统由哪些模块组成",
}


def _font(m: re.Match) -> str:
    tag = m.group(0)
    bold = re.search(r'font-weight="(bold|[6-9]00)"', tag)
    big = re.search(r'font-size="(\d+(?:\.\d+)?)"', tag)
    fam = HEAD if bold or (big and float(big.group(1)) >= 24) else BODY
    return re.sub(r'font-family="[^"]*"', f'font-family="{fam}"', tag)


PATCHES = {  # sample text that runs off the page in the original template
    "pyramid_isometric": [("Optimizes processes, mentors juniors, sets standards", "Optimizes processes, mentors juniors")],
}


def convert(svg: str) -> str:
    svg = re.sub(r"#[0-9A-Fa-f]{6}\b", lambda m: COLORS.get(m.group(0).upper(), m.group(0).upper()), svg)
    svg = re.sub(r"<text\b[^>]*>", _font, svg)
    svg = re.sub(r"<tspan\b[^>]*font-family=[^>]*>", _font, svg)
    return svgfix.repair(svg, "content")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--old", type=Path, default=OLD)
    ap.add_argument("--new", type=Path, default=NEW)
    ap.add_argument("--python", default=sys.executable)
    args = ap.parse_args()
    keep = {p.stem for d in ("charts", "tables") for p in (args.new / "templates" / d).glob("*.svg")}
    old_index = json.loads((args.old / "charts_index.json").read_text(encoding="utf-8")).get("charts", {})
    OUT.mkdir(parents=True, exist_ok=True)
    index = {}
    for src in sorted(args.old.glob("*.svg")):
        if src.stem in keep:
            continue
        text = src.read_text(encoding="utf-8")
        for a, b in PATCHES.get(src.stem, []):
            text = text.replace(a, b)
        svg = convert(text)
        (OUT / src.name).write_text(svg, encoding="utf-8", newline="\n")
        summary = (old_index.get(src.stem) or {}).get("summary", "")
        index[src.stem] = {"summary": summary, **({"ibm": IBM_HINTS[src.stem]} if src.stem in IBM_HINTS else {})}
    (OUT / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(index)} layouts -> {OUT}")
    return check(args.new, args.python)


def check(new: Path, python: str) -> int:
    """Runs the new Quick checker over the gallery (plus the hand-written IBM pages in ibm/)."""
    tmp = Path(tempfile.mkdtemp(prefix="gallery-"))
    try:
        subprocess.run([python, str(new / "scripts/project_manager.py"), "init", "g", "--format", "ppt169",
                        "--quick-generate"], cwd=tmp, check=True, capture_output=True)
        proj = next((tmp / "projects").iterdir())
        ibm = sorted((OUT / "ibm").glob("*.svg"))
        for f in ibm:  # hand-written IBM pages: only the bookkeeping (bounds) is filled in
            text = f.read_text(encoding="utf-8")
            role = re.search(r'data-pptx-page-role="(\w+)"', text)
            f.write_text(svgfix.repair(text, role.group(1) if role else None), encoding="utf-8", newline="\n")
        files = sorted(OUT.glob("*.svg")) + ibm
        icons: set[str] = set()
        for k, f in enumerate(files, 1):
            shutil.copy(f, proj / "svg_output" / f"{k:02d}_{f.stem}.svg")
            icons |= set(re.findall(r'data-icon="([^"]+)"', f.read_text(encoding="utf-8")))
        if icons:
            subprocess.run([python, str(new / "scripts/icon_sync.py"), str(proj), *sorted(icons)], check=True,
                           capture_output=True)
        r = subprocess.run([python, str(new / "scripts/svg_quality_checker.py"), str(proj), "--quick-generate",
                            "--stage", "final"], capture_output=True, text=True, encoding="utf-8", errors="replace")
        bad = 0
        for line in r.stdout.splitlines():
            if "[ERROR]" in line and "With errors" not in line:
                print(line)
                bad += line.strip().startswith("[ERROR] ") and line.strip().endswith("Failed")
        print(f"checker: {len(files)} files, {bad} failed")
        return 1 if bad else 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
