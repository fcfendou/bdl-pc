"""Pet level / exp model and per-level stat panel.

Three layers stack on top of the level-scaled race base:

  base(L)   petstats.stats_at(race, L)   linear through the origin, matches the
                                         7k panels: L1 43hp -> L30 1294 -> L50 2157
                                         -> L70 3020 for 唐小妖.  Percent rates
                                         (crit/hit/dodge/block/resist) do not grow.
  天赋      petelements.talent_bonus     +1% of base per talent point
  妖魂      petelements.stats_bonus      flat +crit/hit/dodge from equipped souls
  修炼      PRACTICE scaled by practice 6 = 六重修炼 (HP1000/ATK150/DEF100/SPD100)

Exp curve lives in data/pet_level_exp.json (see tools/build_level_exp.py); the
client never computes it, it asks the server for prefix sums (5_3_104 `lue`).
"""
from __future__ import annotations

import json
from pathlib import Path

import petelements
import petstats

MAX_LEVEL = 70
_DATA = Path(__file__).resolve().parent.parent / "data" / "pet_level_exp.json"
_RAW = json.loads(_DATA.read_text(encoding="utf-8"))
NEED = [0] + [int(x) for x in _RAW["need"]][:MAX_LEVEL - 1] + [0]   # NEED[L] -> L+1
CUM = [0] + [int(x) for x in _RAW["cum"]][:MAX_LEVEL]              # CUM[L] total exp to L

PRACTICE_FULL = petelements.PRACTICE          # 六重修炼
STAT_KEYS = ("hp", "atk", "def", "spd")
RATE_KEYS = petstats.RATE_KEYS


def clamp_level(level: int) -> int:
    return max(1, min(MAX_LEVEL, int(level or 1)))


def need(level: int) -> int:
    """Exp required to go from `level` to `level + 1`."""
    level = clamp_level(level)
    return NEED[level] if level < MAX_LEVEL else 0


def cum(level: int) -> int:
    """Total exp needed to reach `level` from level 1."""
    return CUM[clamp_level(level)]


def apply_exp(level: int, exp: int, gain: int) -> tuple[int, int, int]:
    """Add `gain` exp; returns (level, exp_inside_level, exp_actually_used)."""
    level = clamp_level(level)
    exp = max(0, int(exp))
    gain = max(0, int(gain))
    used = 0
    while gain > 0 and level < MAX_LEVEL:
        req = need(level)
        take = min(gain, max(0, req - exp))
        exp += take
        gain -= take
        used += take
        if exp >= req:
            level += 1
            exp = 0
    if level >= MAX_LEVEL:
        exp = 0
    return level, exp, used


def parse_souls(sg: str) -> list[tuple[int, int]]:
    """PetDetailInfo.sg = id:defineId:level:ce#... -> [(defineId, level)]"""
    out = []
    for part in str(sg or "").split("#"):
        arr = part.split(":")
        if len(arr) < 3:
            continue
        try:
            out.append((int(arr[1]), int(arr[2])))
        except ValueError:
            continue
    return out


def panel(race_id: int, level: int, souls=(), talent: str = "4:4:4:4",
          practice_level: int = 6) -> dict:
    """Full stat panel at `level` with 天赋 / 妖魂 / 修炼 applied."""
    level = clamp_level(level)
    base = petstats.stats_at(race_id, level)
    tal = petelements.talent_bonus(base, talent)
    soul = petelements.stats_bonus(list(souls))
    k = max(0, min(6, int(practice_level))) / 6.0
    practice = {key: int(round(PRACTICE_FULL[key] * k)) for key in STAT_KEYS}

    out = {"level": level, "name": base["name"]}
    for key in STAT_KEYS:
        out[key] = int(base[key] + tal[key] + soul[key] + practice[key])
    for key in RATE_KEYS:
        out[key] = round(base[key] + soul.get(key, 0.0), 2)
    out["power"] = petelements.pet_power(out["hp"], out["atk"], out["def"], out["spd"])
    return out


def panel_for_pet(pet: dict) -> dict:
    return panel(int(pet["ri"]), int(pet.get("L") or 1),
                 parse_souls(pet.get("sg") or ""),
                 str(pet.get("ta") or "4:4:4:4"),
                 int(pet.get("plv") if pet.get("plv") is not None else 6))


def write_panel(pet: dict, level: int, exp: int) -> dict:
    """Mutate a PetDetailInfo-shaped dict to `level`/`exp` and return it."""
    level, exp, _ = apply_exp(level, exp, 0)
    p = panel_for_pet({**pet, "L": level})
    pet["L"] = level
    pet["ole"] = int(exp)
    pet["nle"] = need(level) if level < MAX_LEVEL else 0
    pet["ce"] = cum(level) + exp
    pet["hp"] = pet["H"] = pet["chp"] = p["hp"]
    pet["atk"], pet["A"] = p["atk"], p["atk"]
    pet["def"], pet["D"] = p["def"], p["def"]
    pet["spd"], pet["S"] = p["spd"], p["spd"]
    pet["TP"] = p["power"]
    pet["CR"] = round(p["crit"] / 100.0, 4)
    pet["HR"] = round(p["hit"] / 100.0, 4)
    pet["DR"] = round(p["dodge"] / 100.0, 4)
    pet["BR"] = round(p["block"] / 100.0, 4)
    pet["RS"] = round(p["resist"] / 100.0, 4)
    return pet


def lue_window(level: int, span: int | None = None) -> list[int]:
    """Prefix sums for the client's 5_3_104 `lue`: exp to reach level+k."""
    level = clamp_level(level)
    span = span or (MAX_LEVEL - level + 1)
    return [cum(level + k) for k in range(span)]


def demo() -> None:
    for race_id in (1, 228):
        print(f"--- race {race_id}")
        for lv in (1, 30, 50, 70):
            p = panel(race_id, lv)
            print(f"  L{lv:02d} HP {p['hp']:5d} ATK {p['atk']:4d} DEF {p['def']:4d} "
                  f"SPD {p['spd']:4d} power {p['power']}")


if __name__ == "__main__":
    demo()
