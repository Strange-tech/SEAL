#!/usr/bin/env python3
"""Generate viewer_config.json listing all 5 rooms for the left-bar switcher."""
import json
from pathlib import Path

BASE = Path("/mnt/sda/johnli/SEAL/BaseAgent")
OUT = BASE / "output" / "layoutagent"

ROOMS = [
    ("kitchen", "kitchen"),
    ("living room", "living-room"),
    ("bedroom", "bedroom"),
    ("dining room", "dining-room"),
    ("study room", "study-room"),
]

def latest_matching(keyword, suffix):
    files = [p for p in OUT.glob(f"*{suffix}") if keyword in p.name]
    return max(files, key=lambda p: p.stat().st_mtime) if files else None

rooms = []
for name, keyword in ROOMS:
    layout = latest_matching(keyword, "_refined.json")
    placements = latest_matching(keyword, "_placements.json")
    if layout is None and placements is None:
        continue
    entry = {"name": name}
    if layout:
        entry["layout"] = str(layout.relative_to(BASE))
    if placements:
        entry["placements"] = str(placements.relative_to(BASE))
    rooms.append(entry)

cfg = {"rooms": rooms}
(BASE / "viewer_config.json").write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print(f"[rooms-config] wrote viewer_config.json with {len(rooms)} rooms")
for r in rooms:
    print(f"  - {r['name']}")
