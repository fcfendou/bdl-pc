"""Server-authored 4v4 arena replay for the original battle UI (PJZBATTLE 1023).

The client is a replay player: it needs a `br` start object and `ar` action
lists.  This module builds a four-pet team from the player's saved formation
and an AI team, then simulates rounds with the same fields the guide-battle
recordings use (DoNothing + afterSkillEvents + ahp, which needs no missing
skill-effect animation to advance).
"""
from __future__ import annotations

import json
import random
import re
import time
from pathlib import Path

import battle
import skills
from petstats import full_build

PET_RACES = {int(r["RaceId"]): r for r in json.loads(
    Path("D:/bdlrev/data/pet_races.json").read_text(encoding="utf-8"))}

ELEMENT_MULT = {"weak": 1.3, "strong": 0.5, "none": 1.0}


def _element(att: int, dfn: int) -> float:
    d = (att - dfn + 5) % 5
    if d == 1:
        return 1.3       # 金→木→水→火→土→金
    if d == 4:
        return 0.5
    return 1.0


def _pet_stats(pet: dict) -> dict:
    if all(k in pet for k in ("hp", "atk", "def", "spd")):
        return {k: int(pet[k]) for k in ("hp", "atk", "def", "spd")}
    s = full_build(int(pet.get("ri", 1)))
    return {"hp": s["hp"], "atk": s["atk"], "def": s["def"], "spd": s["spd"]}


def _pet_meta(pet: dict) -> tuple[str, int, int, str]:
    race = int(pet.get("ri", 1))
    name = pet.get("rn") or pet.get("name") or f"妖怪{race}"
    attr = int(pet.get("el") or 1)
    skill = str(pet.get("sk") or f"10000{race:02d}")
    return name, race, attr, skill


def _fighter(pet: dict, idx: int, pos: str, owner: int) -> dict:
    st = _pet_stats(pet)
    name, race, attr, skill = _pet_meta(pet)
    skills = pet.get("skl") or f"{skill}_0"
    return {
        "id": idx, "cgi": 0, "name": name, "nname": "", "lvl": 70,
        "maxHp": st["hp"], "raceId": race, "ps": pos, "skills": skills,
        "attr": str(attr), "bfs": "", "hp": st["hp"], "hi": owner,
        "dg": st["atk"], "df": st["def"],
    }


def _team(pets: list[dict], lid: int, owner: int, name: str, kind: int,
          positions: list[str]) -> dict:
    cts = [_fighter(p, i + 1, positions[i], owner) for i, p in enumerate(pets)]
    races = ",".join(str(int(p.get("ri", 1))) for p in pets)
    skill_ids: list[str] = []
    for pet in pets:
        for part in str(pet.get("skl") or "").split(","):
            sid = part.split("_")[0]
            if sid and sid not in skill_ids:
                skill_ids.append(sid)
    skills = ",".join(skill_ids) or "1000001"
    return {
        "lid": lid, "te": 1,
        "rss": [{"ris": races, "sis": skills, "bis": ""}],
        "cts": cts,
        "pli": [{"id": owner, "name": name, "nn": name, "pw": 1,
                 "type": kind, "size": 1, "fm": ""}],
    }


def build_start(pets: list[dict], enemies: list[dict], uid: int,
                user_name: str, bg: str = "Arena") -> dict:
    mine = _team(pets[:4], 1, uid, user_name, 0, ["0_0", "1_0", "2_0", "3_0"])
    enemy = _team(enemies[:4], 2, 2, "AI队", 1, ["0_0", "1_0", "2_0", "3_0"])
    # mirror the simulator's race-power/passive boosts in the start payload so
    # the initial HP bars match the first round's ahp values
    for team_obj, side, team_no, pid in ((mine, pets[:4], 1, uid),
                                         (enemy, enemies[:4], 2, 2)):
        fighters = [_arena_fighter(p, team_no, i + 1, pid)
                    for i, p in enumerate(side)]
        skills.apply_race_power(fighters)
        skills.apply_passives(fighters)
        for cts, f in zip(team_obj["cts"], fighters):
            cts["maxHp"] = f["max_hp"]
            cts["hp"] = f["hp"]
            cts["dg"] = f["atk"]
            cts["df"] = f["def"]
    # DataManager maps pa -> near team (side A, the player's side) and
    # pb -> far team (side B); paw/pbw therefore mean "near/far wins".
    ors = {"bi": int(time.time()) & 0x7FFFFFFF, "fp": bg,
           "bm": 0, "cq": "", "pa": mine, "pb": enemy}
    return {"ors": ors, "al": [], "sil": None, "isreplay": False,
            "attackerUserName": None, "_@baok": "PVE_TEST"}


def _hit(tid: int, pid: int, fid: int, dmg: int, final_hp: int, crit=False) -> dict:
    ev = {"t": battle.ATTACK_HP, "hp": dmg, "iah": False}
    er = {"bel": [], "el": [], "ael": [ev], "ahp": final_hp}
    # isse (isSkillEffected) makes NormalAttack run the be-hit course and
    # dispatch the afterSkillEvents that carry the AttackHp event.
    return {"tli": tid, "tpi": pid, "tci": fid, "ishit": True,
            "isse": True, "iscr": crit, "er": er}


def _arena_fighter(pet: dict, team: int, idx: int, pid: int) -> dict:
    st = _pet_stats(pet)
    name, race, attr, skill = _pet_meta(pet)
    cfg = PET_RACES.get(int(race), {})
    ids = [x for x in str(cfg.get("Skills") or "").split(",") if x.isdigit()]
    normal = next((x for x in ids if x.startswith("1")), skill)
    ult = next((x for x in ids if x.startswith("2")), normal)
    passive = next((x for x in ids
                    if x.startswith("3")
                    and skills.META.get(x, {}).get("cat") == "被动"), None)
    fusion = next((x for x in ids if x.startswith("4")), None)
    # 封妖塔 BOSS rows use 4/5-prefixed skill ids (4040089 普攻,
    # 5040089 奥义「门神天降」); fall back to the skill metadata category
    # when the normal prefix convention does not apply.
    if not any(x.startswith("1") for x in ids):
        normal = next((x for x in ids
                       if skills.META.get(x, {}).get("cat") == "普攻"), skill)
    if not any(x.startswith("2") for x in ids):
        ult = next((x for x in ids
                    if skills.META.get(x, {}).get("cat") == "奥义"), normal)
    is_boss = str(cfg.get("Tag") or "") == "BOSS"
    # Tower/dungeon bosses are immune to crowd control and act before the
    # player's team, otherwise a maxed team stun-locks or one-rounds them and
    # the boss never gets an attack off.
    spd = max(int(st["spd"]), 999) if is_boss else int(st["spd"])
    return {"name": name, "race": race,
            "race_group": int(cfg.get("Race") or 0), "attr": attr,
            "atk": st["atk"], "def": st["def"], "spd": spd,
            "max_hp": st["hp"], "hp": st["hp"], "team": team,
            "id": idx, "pid": pid, "tid": team, "fid": idx,
            "side": "mine" if team == 1 else "foe",
            "skill": normal, "ult": ult, "passive": passive,
            "fusion": fusion, "buffs": [], "cd": {}, "shield": 0,
            "is_boss": is_boss}


def build_rounds(pets: list[dict], enemies: list[dict], uid: int,
                 rng: random.Random | None = None) -> list[dict]:
    rng = rng or random.Random(20261029)
    mine = [_arena_fighter(p, 1, i + 1, uid) for i, p in enumerate(pets[:4])]
    foe = [_arena_fighter(p, 2, i + 1, 2) for i, p in enumerate(enemies[:4])]
    fighters = mine + foe
    skills.apply_race_power(fighters)
    skills.apply_passives(mine)
    skills.apply_passives(foe)
    tokens = {1: 0, 2: 0}
    out = [battle.build_finished_init()]
    seq = 2
    for rnd in range(1, 21):
        if rnd > 1:
            skills.tick_round(fighters)
        actions = []
        order = sorted([f for f in fighters if f["hp"] > 0],
                       key=lambda f: -skills.stat(f, "spd"))
        for f in order:
            if f["hp"] <= 0:
                continue
            if f.get("fusion_skip") == rnd:
                f.pop("fusion_skip", None)
                continue
            enemies_alive = [t for t in fighters
                             if t["team"] != f["team"] and t["hp"] > 0]
            allies_alive = [t for t in fighters
                            if t["team"] == f["team"] and t["hp"] > 0]
            if not enemies_alive:
                break
            controlled = (f.get("stun", 0) or f.get("sleep", 0)
                          or (f.get("confuse", 0) and rng.random() < 0.5))
            controlled = controlled and not f.get("is_boss")
            if controlled:
                skill = "9000001"
                meta = skills.META.get(skill, {})
                eff = skills.effects_for(skill)
                targets = [f]
                for key in ("stun", "sleep", "confuse"):
                    if f.get(key):
                        f[key] -= 1
            else:
                ult = f["ult"]
                ume = skills.META.get(ult, {})
                ucost = (int(ume.get("tc") or 0)
                         if ume.get("cat") == "奥义" else 0)
                if (ume.get("cat") == "奥义"
                      and ucost <= tokens[f["team"]]
                      and f["cd"].get(ult, 0) <= 0
                      and rng.random() < 0.6):
                    skill = ult
                else:
                    skill = f["skill"]
                meta = skills.META.get(skill, {})
                if meta.get("cat") == "合力":
                    # first-version mechanic; this client uses shared energy
                    skill = f["skill"]
                    meta = skills.META.get(skill, {})
                if f["cd"].get(skill, 0) > 0:
                    skill = f["skill"]
                    meta = skills.META.get(skill, {})
                cat = meta.get("cat")
                cost = int(meta.get("tc") or 0) if cat == "奥义" else 0
                if cost > tokens[f["team"]]:
                    skill = f["skill"]
                    meta = skills.META.get(skill, {})
                    cat = meta.get("cat")
                    cost = 0
                tokens[f["team"]] = (max(0, tokens[f["team"]] - cost)
                                     if cost else min(10, tokens[f["team"]] + 5))
                if cat == "奥义":
                    mult = 2.2
                else:
                    mult = 1.0
                eff = skills.effects_for(skill)
                tgt = str(meta.get("tgt") or "")
                if tgt.strip() == "自己":
                    targets = [f]
                else:
                    ally_side = (tgt.startswith("己方")
                                 or tgt.startswith("队友"))
                    pool = allies_alive if ally_side else enemies_alive
                    rm = re.search(r"(妖|魔|鬼|怪|仙)族", tgt)
                    if ally_side and rm:
                        pool = [x for x in pool
                                if skills.RACE_NAME.get(x["race_group"])
                                == rm.group(1)]
                    if not pool:
                        pool = allies_alive if ally_side else enemies_alive
                    count = 9 if ("全体" in tgt or rm) else (
                        3 if "3只" in tgt else (2 if "2只" in tgt else 1))
                    rm2 = re.search(r"(\d+)\s*[~～\-]\s*(\d+)\s*(?:个|只)",
                                    tgt + str(meta.get("desc") or ""))
                    if rm2:
                        count = rng.randint(int(rm2.group(1)),
                                            int(rm2.group(2)))
                    if count >= len(pool):
                        targets = list(pool)
                    elif count <= 1:
                        targets = [rng.choice(pool)]
                    else:
                        targets = rng.sample(pool, count)
                cd = int(meta.get("cd") or 0)
                if cd:
                    f["cd"][skill] = max(1, min(4, round(cd / 3)))
            kind = meta.get("type")
            desc = meta.get("desc") or ""
            deals = (kind == "伤害" or ("造成" in desc and "伤害" in desc
                                       and kind != "治疗"
                                       and "等量的伤害" not in desc))
            trl = []
            total_heal = 0
            for t in targets:
                if eff.get("cleanse"):
                    skills.cleanse(t)
                if deals:
                    dmg, crit, miss = skills.attack(f, t, mult, eff, rng)
                    if dmg:
                        t["hp"] = max(0, t["hp"] - dmg)
                    trl.append(_hit(t["tid"], t["pid"], t["fid"], dmg,
                                    t["hp"], crit=crit and dmg > 0))
                    if crit:
                        skills.on_crit(f, t, rng)
                    if dmg:
                        skills.on_damaged(t, f, rng)
                    if dmg and int(t.get("reflect", 0)) > 0:
                        t["reflect"] = int(t["reflect"]) - 1
                        for ally in fighters:
                            if ally["team"] == t["team"] and ally["hp"] > 0:
                                ally["hp"] = min(ally["max_hp"],
                                                 ally["hp"] + dmg)
                        f["hp"] = max(0, f["hp"] - dmg)
                        trl.append(_hit(f["tid"], f["pid"], f["fid"], dmg,
                                        f["hp"]))
                else:
                    trl.append({"tli": t["tid"], "tpi": t["pid"],
                                "tci": t["fid"], "ishit": False, "isse": True,
                                "er": {"bel": [], "el": [], "ael": [],
                                       "ahp": t["hp"]}})
                if eff["heal_pct"] or eff["heal_flat"] or eff["heal_ally"]:
                    total_heal += skills.heal(f, t, eff)
                if (eff.get("stun") or eff.get("sleep")
                        or eff.get("confuse") or eff.get("taunt")):
                    if t is not f and t["hp"] > 0:
                        skills.apply_control(t, eff, f["team"], f["id"])
                if eff.get("immune") and t["hp"] > 0:
                    t["immune"] = int(t.get("immune", 0)) + int(eff["immune"])
                if eff.get("reflect") and t["hp"] > 0:
                    t["reflect"] = max(int(t.get("reflect", 0)),
                                       int(eff["reflect"]))
            if eff.get("revive") and not f.get("revive_used"):
                dead = [x for x in fighters
                        if x["team"] == f["team"] and x["hp"] <= 0]
                if dead:
                    risen = rng.choice(dead)
                    risen["hp"] = max(1, int(risen["max_hp"] * 0.5))
                    f["revive_used"] = True
                    trl.append(_hit(risen["tid"], risen["pid"], risen["fid"],
                                    0, risen["hp"]))
            if (eff["mods"] or eff.get("crit_mult")) and meta.get("cat") != "合力":
                skills.apply_scoped_mods(f, allies_alive, targets, eff, skill)
            if eff.get("dmg_equal_heal") and total_heal:
                for t in [x for x in fighters
                          if x["team"] != f["team"] and x["hp"] > 0]:
                    t["hp"] = max(0, t["hp"] - total_heal)
                    trl.append(_hit(t["tid"], t["pid"], t["fid"],
                                    total_heal, t["hp"]))
            skills.on_action(f)
            # SkillUse (1), not DoNothing (3): the client's DoNothing path is
            # SkipAttackCourse, which applies the hit events but plays no
            # attack animation.  NormalAttack also needs si for the skill
            # animation and vg for the 势气 bar.
            act = battle._action(
                battle.SKILL_USE, f["tid"], f["pid"], f["fid"],
                si=int(skill) if str(skill).isdigit() else 0,
                rn=rnd, trl=trl)
            act["sn"] = str(meta.get("n") or "")
            act["sc"] = str(meta.get("cat") or "")
            act["ra"] = int(f.get("race") or 0)
            act["vg"] = "%d_%d_2:%d" % (
                f["team"], f["pid"], tokens.get(f["team"], 0))
            actions.append(act)
        mine_alive = any(f["hp"] > 0 for f in mine)
        foe_alive = any(f["hp"] > 0 for f in foe)
        end = not mine_alive or not foe_alive
        out.append({"seq": seq, "al": actions, "be": end,
                    "paw": not foe_alive, "pbw": not mine_alive})
        seq += 1
        if end:
            break
    return out
