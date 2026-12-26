"""妖魂 (pet soul) definitions and the 猎取 (hunt) roll.

The client ships the full table in PetElementData/PetElementLevelData; the
shutdown server never implemented the system.  data/pet_elements.json holds the
same table (items + per-level properties).  This module adds the missing
"obtain a soul" half: a weighted roll over the four soul families
(战魂/守魂/命魂/速魂) and their four quality tiers (蓝/紫/橙/金).
"""
from __future__ import annotations

import json
from pathlib import Path

_DATA = json.loads((Path(__file__).resolve().parent.parent
                    / "data" / "pet_elements.json").read_text(encoding="utf-8"))
ITEMS: dict[int, dict] = {int(k): v for k, v in _DATA["items"].items()}
LEVELS: dict[int, dict] = {int(k): v for k, v in _DATA["levels"].items()}

SOUL_TYPES = ("战魂", "守魂", "命魂", "速魂")
# 出货权重：蓝 60 / 紫 25 / 橙 12 / 金 3
QUALITY_WEIGHT = {"蓝色": 60, "紫色": 25, "橙色": 12, "红色": 12, "金色": 3}
QUALITY_ORDER = ("蓝色", "紫色", "橙色", "金色")
MAX_LEVEL = 6


def souls() -> dict[int, dict]:
    return {di: v for di, v in ITEMS.items() if v.get("type") in SOUL_TYPES}


def name(define_id: int) -> str:
    return str(ITEMS.get(int(define_id), {}).get("name") or f"妖魂{define_id}")


def property_at(define_id: int, level: int) -> str:
    lv = LEVELS.get(int(define_id), {}).get(str(int(level)))
    return str((lv or {}).get("property") or "")


def label(define_id: int, level: int) -> str:
    prop = property_at(define_id, level)
    return f"{name(define_id)} Lv{level}" + (f"（{prop}）" if prop else "")


def roll(rng) -> tuple[int, int]:
    """Roll one soul: (defineId, level).  Cheap tiers and low levels are common."""
    pool = souls()
    weights = []
    for di, info in pool.items():
        weights.append((di, QUALITY_WEIGHT.get(str(info.get("quality")), 10)))
    total = sum(w for _, w in weights)
    r = rng.random() * total
    acc = 0.0
    di = weights[-1][0]
    for cand, w in weights:
        acc += w
        if r <= acc:
            di = cand
            break
    # level 1-6, biased low
    level = rng.choices((1, 2, 3, 4, 5, 6),
                        weights=(34, 26, 18, 12, 7, 3), k=1)[0]
    return int(di), int(level)


def new_soul(rng, next_sid: int, define_id: int | None = None,
             level: int | None = None) -> dict:
    if define_id is None or level is None:
        di, lv = roll(rng)
        define_id = define_id if define_id is not None else di
        level = level if level is not None else lv
    return {"sid": int(next_sid), "di": int(define_id), "lv": int(level)}
