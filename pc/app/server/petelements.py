"""Pet element (妖魂) configuration and helpers.

The client ships the full table in PetElementData/PetElementLevelData; the
shutdown server never implemented the system, so every pet had no souls and
the displayed 妖力 was a hard-coded 60.  This module turns the client table
into server data and applies the equipped souls' stats.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

_DATA_PATH = Path(__file__).resolve().parent.parent / "data" / "pet_elements.json"
_RAW = json.loads(_DATA_PATH.read_text(encoding="utf-8"))

ITEMS: dict[int, dict] = {int(k): v for k, v in _RAW["items"].items()}
LEVELS: dict[int, dict[str, dict]] = {
    int(k): v for k, v in _RAW["levels"].items()}

FLAT = {"攻击": "atk", "防御": "def", "血量": "hp", "速度": "spd"}
RATE = {"暴击": "crit", "命中": "hit", "闪避": "dodge"}
SPECIAL = {"吸血": "lifesteal", "回血": "regen"}
_PROP = re.compile(r"(攻击|防御|血量|速度|暴击|命中|闪避|吸血|回血)\s*\+\s*(\d+)")


def level_info(define_id: int, level: int) -> dict | None:
    return LEVELS.get(int(define_id), {}).get(str(int(level)))


def stats_bonus(souls: list[tuple[int, int]]) -> dict:
    """Sum the stat part of a pet's equipped souls."""
    out = {"hp": 0, "atk": 0, "def": 0, "spd": 0,
           "crit": 0.0, "hit": 0.0, "dodge": 0.0,
           "lifesteal": 0.0, "regen": 0.0}
    for define_id, level in souls:
        info = level_info(define_id, level)
        if not info:
            continue
        for name, value in _PROP.findall(str(info.get("property") or "")):
            value = int(value)
            if name in FLAT:
                out[FLAT[name]] += value
            elif name in RATE:
                out[RATE[name]] += value
            else:
                out[SPECIAL[name]] += value
    return out


def soul_power(souls: list[tuple[int, int]]) -> int:
    total = 0
    for define_id, level in souls:
        info = level_info(define_id, level)
        if info:
            total += int(info.get("power") or 0)
    return total


def souls_for(race: dict, role: str) -> list[tuple[int, int]]:
    """Prefer the race table's own recommendEquip (19#11#11 ...), else role."""
    rec = str(race.get("recommendEquip") or "")
    ids = [int(x) for x in rec.split("#") if x.isdigit()]
    if len(ids) >= 3:
        return [(ids[0], 5), (ids[1], 5), (ids[2], 5)]
    if role == "ghost":      # 原版鬼王: 隐魂 + 隐魂 + 红隐魂
        return [(35, 5), (35, 5), (34, 5)]
    if role == "attack":     # 原版炎皇: 战魂 + 命魂 + 战魂
        return [(11, 5), (19, 5), (11, 5)]
    if role == "support":    # 治疗/辅助: 命魂 + 命魂 + 守魂
        return [(19, 5), (19, 5), (15, 5)]
    if role == "control":    # 控制: 瞳魂 + 瞳魂 + 命魂
        return [(31, 5), (31, 5), (19, 5)]
    return [(11, 5), (19, 5), (15, 5)]


# 天赋是 攻击:防御:血量:速度 四向分配，总和固定 16（阶段 11/15/16）
TALENT_BY_ROLE = {
    "attack": "6:6:4:0",   # 原版炎皇/超凡这类输出面板
    "ghost": "4:4:4:4",
    "support": "0:6:6:4",
    "control": "4:4:4:4",
}


# Builds taken from the original panels: 炎皇/超凡/战神少林 use attack souls,
# 鬼王 uses dodge souls.  Everything else follows the race job.
ROLE_BY_RACE = {
    266: "attack", 10266: "attack",   # 炎皇
    241: "attack", 10241: "attack",   # 超凡巴迪龙
    245: "attack", 10245: "attack",   # 战神少林
    224: "ghost", 10224: "ghost",     # 鬼王·伯爵六世
}


def role_for(race: dict, base: dict) -> str:
    try:
        rid = int(race.get("RaceId") or 0)
    except (TypeError, ValueError):
        rid = 0
    if rid in ROLE_BY_RACE:
        return ROLE_BY_RACE[rid]
    try:
        group = int(race.get("Race") or 0)
    except (TypeError, ValueError):
        group = 0
    job = str(race.get("Job") or "")
    if group == 3:
        return "ghost"
    if job == "3":
        return "attack"
    if job == "4":
        return "control"
    if job in ("1", "5"):
        return "support"
    return "attack"


def talent_for(role: str) -> str:
    return TALENT_BY_ROLE.get(role, "4:4:4:4")


def talent_bonus(base: dict, talent: str) -> dict:
    """Each talent point adds 1% of the matching base stat (total 16%)."""
    try:
        atk, defence, hp, spd = (int(x) for x in talent.split(":"))
    except (TypeError, ValueError):
        atk = defence = hp = spd = 0
    return {
        "atk": int(round(base["atk"] * atk / 100.0)),
        "def": int(round(base["def"] * defence / 100.0)),
        "hp": int(round(base["hp"] * hp / 100.0)),
        "spd": int(round(base["spd"] * spd / 100.0)),
    }


def build_sg(pet_id: int, souls: list[tuple[int, int]]) -> str:
    """PetDetailInfo.parseElements reads id:defineId:level:exp#..."""
    parts = []
    for i, (define_id, level) in enumerate(souls):
        parts.append(f"{pet_id * 10 + i + 1}:{define_id}:{level}:0")
    return "#".join(parts)


_WORK_PATH = Path(__file__).resolve().parent.parent / "data" / "pet_work_abilities.json"
try:
    WORK = json.loads(_WORK_PATH.read_text(encoding="utf-8"))
except (OSError, ValueError):
    WORK = {}

# Most pets use one of four 1.0-4.0 work patterns; A is the common one.
WORK_DEFAULT = {"gold": 4.0, "cook": 3.0, "heal": 2.0, "build": 1.0,
                "coins": {"妖": 4.0, "魔": 3.0, "鬼": 2.0, "怪": 1.0, "仙": 2.0}}


def work_for(race: dict) -> dict:
    return WORK.get(str(race.get("Name") or ""), WORK_DEFAULT)


def pet_power(hp: int, atk: int, defence: int, spd: int) -> int:
    """Single-pet 妖力, calibrated on the original panels:
    炎皇 8204/1370/481/636 -> 6020, 鬼王 6288/962/398/607 -> 4680.
    """
    return int(round(hp / 2.5 + (atk + defence + spd) * 1.1))


# 六重修炼满值 (PetQualityLevel.Myth: HP1000/ATK150/DEF100/SPD100)
PRACTICE = {"hp": 1000, "atk": 150, "def": 100, "spd": 100}
QUALITY_STR = "5#0#1000:150:100:100"
