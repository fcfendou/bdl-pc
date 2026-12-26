"""Level-scaled pet stats reconstructed from the 7k7k/100bt 满级 panels.

Public 图鉴 gives the level-70 panel only (HP/ATK/DEF/SPD + rates).  The
client dump contains race metadata but no per-level table, so the level curve
is reconstructed as a straight line through the origin:

    stat(L) = round(max_stat * L / 70)

which matches the flat per-level scale implied by the 妖魂 bonuses (+10 HP,
+3 ATK, +2 DEF, +2 SPD per soul level).  Percentages (crit/hit/dodge/block/
resist) are treated as level-independent; 妖魂/修炼/装备 are separate layers.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

MAX_LEVEL = 70
DATA = Path(__file__).resolve().parent.parent / "data" / "pet_max_stats.json"

with DATA.open(encoding="utf-8") as fh:
    _ROWS = {int(r["race_id"]): r for r in json.load(fh)}

RATE_KEYS = ("crit", "hit", "dodge", "block", "resist")


def max_stats(race_id: int) -> dict:
    """Level-70 base panel for a race (source: 7k7k, else rank/job average)."""
    row = _ROWS[int(race_id)]
    return {"name": row["name"], "rank": row["rank"], "source": row["source"],
            **{k: int(v) for k, v in row["max"].items()}}


_GUIDE_PATH = DATA.parent / "guide_battle_stats.json"
_GUIDE = {}
if _GUIDE_PATH.exists():
    for rid, rec in json.loads(_GUIDE_PATH.read_text(encoding="utf-8")).items():
        if "70" in rec.get("levels", {}):
            _GUIDE[int(rid)] = rec["levels"]["70"]

# provisional full-build multipliers (median of the 8 recorded L70 panels)
_FULL = {"hp": 1.34, "atk": 2.71, "def": 1.37, "spd": 1.20}


def full_build(race_id: int) -> dict:
    """Level-70 fully-built panel for the arena (guides if recorded, else scaled)."""
    base = max_stats(race_id)
    if int(race_id) in _GUIDE:
        g = _GUIDE[int(race_id)]
        return {**base, "hp": g["hp"], "atk": g["atk"], "def": g["def"],
                "spd": base["spd"], "full": True}
    out = dict(base)
    for key, mul in _FULL.items():
        out[key] = int(round(base[key] * mul))
    out["full"] = False
    return out


def stats_at(race_id: int, level: int, soul_level: int = 0,
             base_ratio: float = 0.0) -> dict:
    """Stats at `level` (1..70).

    base_ratio > 0 lifts the level-1 floor: stat = max * (base_ratio +
    (1-base_ratio)*(L-1)/69).  Default 0 keeps a pure linear-through-origin
    curve, which is the best fit to the published 妖魂 scale.
    """
    level = max(1, min(MAX_LEVEL, int(level)))
    row = max_stats(race_id)
    t = level / MAX_LEVEL if base_ratio <= 0 else base_ratio + (1 - base_ratio) * (level - 1) / (MAX_LEVEL - 1)
    out = {"name": row["name"], "level": level, "source": row["source"]}
    for key in ("hp", "atk", "def", "spd"):
        out[key] = int(round(row[key] * t)) + soul_level * {"hp": 10, "atk": 3, "def": 2, "spd": 2}[key]
    for key in RATE_KEYS:
        out[key] = row[key]
    out["power"] = out["hp"] // 2 + (out["atk"] + out["def"] + out["spd"]) * 3 // 2
    return out


def demo() -> None:
    for race_id in (1, 6, 241, 228):
        print(f"--- {max_stats(race_id)['name']} (race {race_id})")
        for lv in (1, 10, 30, 50, 70):
            s = stats_at(race_id, lv)
            print(f"  L{lv:02d} HP {s['hp']:5d} ATK {s['atk']:4d} DEF {s['def']:4d} "
                  f"SPD {s['spd']:4d}  crit {s['crit']}% power {s['power']}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("race", nargs="?", type=int, help="race id; omit for demo")
    ap.add_argument("--level", type=int, default=70)
    a = ap.parse_args()
    if a.race is None:
        demo()
    else:
        print(json.dumps(stats_at(a.race, a.level), ensure_ascii=False, indent=1))
