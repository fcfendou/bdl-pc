"""Data-driven skill effects for the turn-based battle engine.

The client's skill table (data/skill_meta.json) explains every skill in
Chinese prose; the old server only ever rolled damage.  This module parses the
common patterns (stat up/down, heal, control, cooldowns, race passives,
on-crit / on-hit triggers) into a small status engine so buffs, heals,
debuffs, passives and control actually do something.

The parser is intentionally conservative: unknown prose still produces a
normal damage/heal skill, but is never worse than the previous behaviour.
"""
from __future__ import annotations

import json
import random
import re
from pathlib import Path

META: dict[str, dict] = json.loads(
    Path("D:/bdlrev/data/skill_meta.json").read_text(encoding="utf-8"))

RACE_NAME = {1: "妖", 2: "魔", 3: "鬼", 4: "怪", 7: "仙", 8: "X"}

STAT_ALIASES = {
    "攻击力": "atk", "攻击": "atk",
    "防御力": "def", "防御": "def",
    "速度": "spd",
    "暴击率": "crit", "暴击": "crit",
    "闪避率": "dodge", "闪避": "dodge",
    "命中率": "hit", "命中": "hit",
}

MOD_RE = re.compile(
    r"(攻击力|攻击|防御力|防御|速度|暴击率|暴击|闪避率|闪避|命中率|命中)"
    r"\s*([+\-＋－]?)\s*(\d+(?:\.\d+)?)\s*(%|点)?")
ALL_RE = re.compile(r"全属性\s*([+\-＋－]?)\s*(\d+(?:\.\d+)?)\s*%")
HEAL_PCT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%\s*效果")
HEAL_FLAT_RE = re.compile(r"(?:恢复|回复|治疗)[^，。;；\d]{0,12}?(\d+)\s*点")
HEAL_ALLY_RE = re.compile(r"每有\s*1\s*个己方队友[，,]\s*回复\s*(\d+)\s*血量")
DUR_RE = re.compile(r"(\d+)\s*回合")
CHANCE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%\s*概率")
RANGE_RE = re.compile(r"(\d+)\s*[~～\-]\s*(\d+)\s*(?:个|只)")
DMG_TAKEN_RE = re.compile(r"(?:受到?伤害|受伤)\s*(减少|降低)\s*(\d+)\s*%")
CRITDMG_RE = re.compile(r"暴击伤害(?:变为|提升为|提高到)?\s*(\d+(?:\.\d+)?)\s*倍")

_effect_cache: dict[str, dict] = {}


def _clean(desc: str) -> str:
    return (desc or "").replace("\n", " ").replace("\r", " ")


def _duration(desc: str, default: int = 1) -> int:
    if "持续存在" in desc:
        return 99
    m = DUR_RE.search(desc)
    return int(m.group(1)) if m else default


def _sign(sign: str, before: str) -> int:
    if sign in ("-", "－"):
        return -1
    tail = before[-8:]
    if re.search(r"(降低|减少|下降|扣除)", tail):
        return -1
    return 1


def effects_for(skill: str) -> dict:
    """Parse (and cache) the effect description of one skill id."""
    if skill in _effect_cache:
        return _effect_cache[skill]
    meta = META.get(str(skill), {})
    desc = _clean(meta.get("desc", ""))
    eff = {
        "mods": [], "heal_pct": 0.0, "heal_flat": 0, "heal_ally": 0,
        "dmg_equal_heal": False, "stun": 0, "sleep": 0, "confuse": 0,
        "taunt": 0, "chance": 1.0, "ignore_def": False, "cleanse": False,
        "crit_mult": 0.0, "resist_confuse": 0.0, "resist_negative": 0.0,
        "on_crit": [], "on_hit": [], "on_action": [], "low_hp": None,
        "interrupt": 0.0, "random_hits": None, "duration": 1,
    }
    dur = _duration(desc)
    eff["duration"] = dur
    m = CHANCE_RE.search(desc)
    if m:
        eff["chance"] = min(1.0, float(m.group(1)) / 100.0)
    elif "概率" in desc and "100%概率抵抗" not in desc:
        eff["chance"] = 0.5

    # heal
    m = HEAL_PCT_RE.search(desc)
    if m:
        eff["heal_pct"] = float(m.group(1)) / 100.0
    m = HEAL_FLAT_RE.search(desc)
    if m:
        eff["heal_flat"] = int(m.group(1))
    m = HEAL_ALLY_RE.search(desc)
    if m:
        eff["heal_ally"] = int(m.group(1))
    if ("治疗" in desc or "回复" in desc) and not (
            eff["heal_pct"] or eff["heal_flat"] or eff["heal_ally"]):
        eff["heal_pct"] = 1.0
    if "等量的伤害" in desc:
        eff["dmg_equal_heal"] = True

    # stat changes, clause by clause so 自身/己方/敌方 scope is preserved
    for clause in re.split(r"[，,。;；\n]", desc):
        if not clause:
            continue
        if "自身" in clause or "自己" in clause:
            scope = "self"
        elif "己方" in clause or "队友" in clause:
            scope = "ally"
        else:
            scope = "target"
        for am in ALL_RE.finditer(clause):
            val = float(am.group(2)) / 100.0
            sgn = _sign(am.group(1), clause[:am.start()])
            for stat in ("atk", "def", "spd"):
                eff["mods"].append({"stat": stat, "mode": "pct",
                                    "value": sgn * val, "turns": dur,
                                    "scope": scope,
                                    "exclude_self": "其他" in clause})
        for mm in MOD_RE.finditer(clause):
            stat = STAT_ALIASES[mm.group(1)]
            raw = float(mm.group(3))
            mode = "pct" if mm.group(4) == "%" else "flat"
            if mode == "pct":
                raw /= 100.0
            sgn = _sign(mm.group(2), clause[:mm.start()])
            eff["mods"].append({"stat": stat, "mode": mode,
                                "value": sgn * raw, "turns": dur,
                                "scope": scope,
                                "exclude_self": "其他" in clause})
        m = DMG_TAKEN_RE.search(clause)
        if m:
            eff["mods"].append({"stat": "dmg_taken", "mode": "pct",
                                "value": -float(m.group(2)) / 100.0,
                                "turns": dur, "scope": scope})
        m = CRITDMG_RE.search(clause)
        if m:
            eff["crit_mult"] = float(m.group(1))
            eff["crit_mult_scope"] = scope

    # control
    if "催眠" in desc or "睡眠" in desc:
        eff["sleep"] = 1
    if "眩晕" in desc or "懒得出手" in desc or "晕眩" in desc:
        eff["stun"] = 1
    if "混乱" in desc and "抵抗混乱" not in desc and "负面" not in desc:
        eff["confuse"] = 1
    if "只能攻击" in desc:
        eff["taunt"] = 1
    if "无视防御" in desc:
        eff["ignore_def"] = True
    if "无法暴击" in desc:
        eff["no_crit"] = True
    if "免疫" in desc and "攻击" in desc:
        eff["immune"] = 1
    if "复活" in desc:
        eff["revive"] = 1
    if "反弹" in desc:
        eff["reflect"] = max(1, dur)
    if "清除负面" in desc or "清除所有负面" in desc:
        eff["cleanse"] = True
    if "打断" in desc and "合力" in desc:
        eff["interrupt"] = eff["chance"] if m else 0.5
    m = RANGE_RE.search(desc)
    if m:
        eff["random_hits"] = (int(m.group(1)), int(m.group(2)))

    # passive-specific patterns (parsed here, applied by apply_passives)
    if "每次暴击" in desc or "暴击时" in desc:
        eff["on_crit"].append({"kind": "mods", "mods": eff["mods"]})
    if "每次受到攻击" in desc or "受到攻击时" in desc:
        eff["on_hit"].append({"kind": "reflect_debuff"})
    if "每次出手后" in desc and (eff["heal_flat"] or "恢复" in desc
                                 or "回复" in desc):
        eff["on_action"].append({"kind": "heal", "flat": eff["heal_flat"]
                                 or 200})
    if "抵抗混乱" in desc:
        eff["resist_confuse"] = eff["chance"]
    if "抵抗" in desc and "负面" in desc:
        eff["resist_negative"] = eff["chance"] if m else 0.3
    if "低于" in desc:
        lm = re.search(r"低于\s*(\d+)\s*%", desc)
        if lm:
            eff["low_hp"] = {"below": int(lm.group(1)) / 100.0,
                             "mods": eff["mods"]}

    _effect_cache[str(skill)] = eff
    return eff


def base_stat(f: dict, key: str) -> float:
    if key in ("atk", "def", "spd"):
        return float(f.get(key) or 1)
    if key == "max_hp":
        return float(f.get("max_hp") or 1)
    return 0.0


def stat(f: dict, key: str) -> float:
    """Effective stat after active buffs/debuffs."""
    if key in ("atk", "def", "spd"):
        base = base_stat(f, key)
        pct = flat = 0.0
        for b in f.get("buffs", []):
            if b["stat"] == key:
                if b["mode"] == "pct":
                    pct += b["value"]
                else:
                    flat += b["value"]
        return max(1.0, base * (1 + pct) + flat)
    total = 0.0
    for b in f.get("buffs", []):
        if b["stat"] == key:
            total += b["value"]
    return total


def crit_chance(f: dict) -> float:
    return min(0.9, 0.12 + stat(f, "crit"))


def crit_multiplier(f: dict) -> float:
    mult = 1.5
    for b in f.get("buffs", []):
        if b["stat"] == "critdmg":
            mult = max(mult, float(b["value"]))
    return mult


def add_mod(f: dict, stat_name: str, mode: str, value: float, turns: int,
            source: str = "") -> None:
    if not value:
        return
    if stat_name == "max_hp":
        f["max_hp"] = int(round(f["max_hp"] * (1 + value)))
        f["hp"] = min(f["max_hp"], f["hp"] + max(0, int(round(
            f["max_hp"] * value / max(1e-6, 1 + value)))))
        return
    f.setdefault("buffs", []).append(
        {"stat": stat_name, "mode": mode, "value": value,
         "turns": max(1, int(turns)), "source": source})


def apply_mods(target: dict, eff: dict, source: str = "") -> None:
    """Apply every mod in eff to one target (legacy helper)."""
    for mod in eff["mods"]:
        add_mod(target, mod["stat"], mod["mode"], mod["value"],
                mod["turns"], source)
    if eff.get("crit_mult"):
        target.setdefault("buffs", []).append(
            {"stat": "critdmg", "mode": "flat", "value": eff["crit_mult"],
             "turns": max(1, eff["duration"]), "source": source})


def apply_scoped_mods(actor: dict, allies: list[dict], targets: list[dict],
                      eff: dict, source: str = "") -> None:
    """Apply a skill's stat changes to the side each clause names.

    scope='self' -> the caster, 'ally' -> living allies (己方/队友),
    'target' -> the skill's resolved targets (usually enemies).
    """
    pools = {
        "self": [actor],
        "ally": [f for f in allies if f["hp"] > 0],
        "target": targets,
    }
    for mod in eff["mods"]:
        for t in pools.get(mod.get("scope", "target"), targets):
            if mod.get("exclude_self") and t is actor:
                continue
            add_mod(t, mod["stat"], mod["mode"], mod["value"],
                    mod["turns"], source)
    if eff.get("crit_mult"):
        pool = pools.get(eff.get("crit_mult_scope", "target"), targets)
        for t in pool:
            t.setdefault("buffs", []).append(
                {"stat": "critdmg", "mode": "flat",
                 "value": eff["crit_mult"], "turns": max(1, eff["duration"]),
                 "source": source})


def apply_control(target: dict, eff: dict, source_team: int,
                  source_id: int) -> None:
    # 封妖塔/副本 BOSS: 免疫负面状态 (stun/sleep/confuse/taunt)
    if target.get("is_boss"):
        return
    if target.get("sleep", 0) or target.get("stun", 0):
        return
    if random.random() < float(target.get("resist_negative", 0)):
        return
    if eff.get("confuse") and random.random() < float(
            target.get("resist_confuse", 0)):
        return
    if random.random() > float(eff.get("chance", 1.0)):
        return
    if eff.get("sleep"):
        target["sleep"] = max(1, eff["sleep"])
    if eff.get("stun"):
        target["stun"] = max(1, eff["stun"])
    if eff.get("confuse"):
        target["confuse"] = max(1, eff["confuse"])
    if eff.get("taunt"):
        target["taunt"] = {"team": source_team, "id": source_id, "turns": 1}


def cleanse(target: dict) -> None:
    target["buffs"] = [b for b in target.get("buffs", []) if b["value"] >= 0]
    target["stun"] = target["sleep"] = target["confuse"] = 0


def heal(actor: dict, target: dict, eff: dict) -> int:
    if target["hp"] <= 0:
        return 0
    amount = eff["heal_pct"] * stat(actor, "atk") + eff["heal_flat"]
    if eff["heal_ally"]:
        amount += eff["heal_ally"] * max(0, len(actor.get("allies", [])))
    if eff["heal_pct"] and actor.get("dodge_heal"):
        amount *= 1 + max(0.0, stat(actor, "dodge"))
    amount = int(round(amount))
    if amount <= 0:
        return 0
    target["hp"] = min(target["max_hp"], target["hp"] + amount)
    return amount


def attack(actor: dict, target: dict, mult: float, eff: dict,
           rng: random.Random) -> tuple[int, bool, bool]:
    """Return (damage, crit, missed)."""
    if target["hp"] <= 0:
        return 0, False, True
    hit = 1.0 + stat(actor, "hit") - stat(target, "dodge")
    if rng.random() > max(0.05, min(1.0, hit)):
        return 0, False, True
    crit = (not eff.get("no_crit")) and rng.random() < crit_chance(actor)
    dfn_def = 0.0 if eff["ignore_def"] else stat(target, "def")
    base = max(1.0, stat(actor, "atk") * mult - dfn_def * 0.5)
    d = (int(actor.get("attr", 1)) - int(target.get("attr", 1)) + 5) % 5
    elem = 1.3 if d == 1 else (0.5 if d == 4 else 1.0)
    dmg = base * elem
    if crit:
        dmg *= crit_multiplier(actor)
    dmg *= max(0.1, 1.0 + stat(target, "dmg_taken"))
    dmg *= rng.uniform(0.9, 1.1)
    dmg = int(max(1, round(dmg)))
    if int(target.get("immune", 0)) > 0:
        target["immune"] = int(target["immune"]) - 1
        return 0, False, False
    shield = int(target.get("shield", 0))
    if shield:
        absorbed = min(shield, dmg)
        target["shield"] = shield - absorbed
        dmg -= absorbed
    return max(0, dmg), crit, False


def on_crit(actor: dict, target: dict, rng: random.Random) -> None:
    """Trigger passives that fire when this fighter lands a crit."""
    for p in actor.get("passives", []):
        eff = p.get("eff") or {}
        if p.get("type") != "on_crit":
            continue
        for mod in eff.get("mods", []):
            if mod.get("scope") not in (None, "self"):
                continue
            # stacking crit bonuses like 每次暴击提升40点攻击
            add_mod(actor, mod["stat"], mod["mode"], mod["value"] * 1.0,
                    99, "passive")
        if eff.get("interrupt") and rng.random() < eff["interrupt"]:
            target["tokens"] = max(0, int(target.get("tokens", 0)) - 2)


def on_damaged(target: dict, attacker: dict, rng: random.Random) -> None:
    for p in target.get("passives", []):
        eff = p.get("eff") or {}
        if p.get("type") != "on_hit":
            continue
        if rng.random() < eff.get("chance", 0.5):
            stat_name = rng.choice(("atk", "def", "spd"))
            add_mod(attacker, stat_name, "pct", -0.10, 1, "reflect")


def on_action(actor: dict) -> None:
    for p in actor.get("passives", []):
        eff = p.get("eff") or {}
        if p.get("type") != "on_action":
            continue
        amount = eff.get("heal_flat") or 0
        if not amount:
            continue
        for ally in actor.get("allies", []):
            if ally["hp"] > 0:
                ally["hp"] = min(ally["max_hp"], ally["hp"] + amount)


def apply_passives(fighters: list[dict]) -> None:
    """Attach passive definitions and their permanent stat bonuses."""
    by_race_name: dict[str, list[dict]] = {}
    for f in fighters:
        f.setdefault("buffs", [])
        f.setdefault("cd", {})
        by_race_name.setdefault(RACE_NAME.get(int(f.get("race_group", 0)), ""),
                                []).append(f)
    for f in fighters:
        f["allies"] = fighters
        f.setdefault("passives", [])
        sid = f.get("passive")
        if not sid:
            continue
        meta = META.get(str(sid), {})
        if meta.get("cat") != "被动":
            continue
        name = meta.get("n", "")
        if "族技" in name or name == "X族":
            continue
        eff = effects_for(sid)
        desc = _clean(meta.get("desc", ""))
        if eff.get("resist_confuse"):
            f["resist_confuse"] = max(float(f.get("resist_confuse", 0)),
                                      eff["resist_confuse"])
        if eff.get("resist_negative"):
            f["resist_negative"] = max(float(f.get("resist_negative", 0)),
                                       eff["resist_negative"])
        if "抵抗" in desc and not eff["on_crit"] and not eff["on_hit"]:
            continue
        if "每次暴击" in desc or "暴击时" in desc:
            f["passives"].append({"type": "on_crit", "eff": eff})
            continue
        if "每次受到攻击" in desc or "受到攻击时" in desc:
            f["passives"].append({"type": "on_hit", "eff": eff})
            continue
        if "每次出手后" in desc:
            f["passives"].append({"type": "on_action", "eff": eff})
            continue
        if "低于" in desc and eff.get("low_hp"):
            f["passives"].append({"type": "low_hp", "eff": eff})
            continue
        # plain passives: permanent stat changes that name the carrier
        for mod in eff["mods"]:
            if mod.get("scope") in (None, "self"):
                add_mod(f, mod["stat"], mod["mode"], mod["value"], 99,
                        "passive")


def apply_race_power(fighters: list[dict]) -> None:
    """同族 3 只/4 只：全属性与血量 +10%/+20%（妖族技等被动）。"""
    counts: dict[tuple[int, int], int] = {}
    for f in fighters:
        if f["hp"] > 0:
            key = (f["team"], f["race_group"])
            counts[key] = counts.get(key, 0) + 1
    for f in fighters:
        n = counts.get((f["team"], f["race_group"]), 0)
        ratio = 0.20 if n >= 4 else (0.10 if n >= 3 else 0.0)
        if not ratio or f["hp"] <= 0:
            continue
        f["race_power"] = ratio
        f["max_hp"] = int(round(f["max_hp"] * (1 + ratio)))
        f["hp"] = f["max_hp"]
        f["atk"] = int(round(f["atk"] * (1 + ratio)))
        f["def"] = int(round(f["def"] * (1 + ratio)))
        f["spd"] = int(round(f["spd"] * (1 + ratio)))


def tick_round(fighters: list[dict]) -> list[str]:
    """Age buffs/control at the end of a round; returns log lines."""
    logs = []
    for f in fighters:
        for b in list(f.get("buffs", [])):
            b["turns"] -= 1
            if b["turns"] <= 0:
                f["buffs"].remove(b)
        for sid in list(f.get("cd", {})):
            if f["cd"][sid] > 0:
                f["cd"][sid] -= 1
        ta = f.get("taunt")
        if ta:
            ta["turns"] = int(ta.get("turns", 1)) - 1
            if ta["turns"] <= 0:
                f.pop("taunt", None)
        # low-HP passives fire once
        for p in f.get("passives", []):
            if p.get("type") != "low_hp" or p.get("fired"):
                continue
            low = p["eff"].get("low_hp") or {}
            if f["hp"] > 0 and f["hp"] <= f["max_hp"] * low.get("below", 0):
                p["fired"] = True
                for mod in low.get("mods", []):
                    add_mod(f, mod["stat"], mod["mode"], mod["value"], 99,
                            "low_hp")
                logs.append("%s low_hp" % f.get("name"))
    return logs
