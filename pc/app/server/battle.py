"""Minimal server-authored battle for 超凡巴迪龙 (PJZBATTLE ext 1023).

The client is a replay player: the server pushes 1023_11 with `br`
(teams/fighters/bg) and then 1023_12 with `ar` action lists.  This module
builds a one-round PVE battle using 唐小妖 (race 1, skill 1000001) that is
present in the client's battle data.
"""

MY_UID = 100001
MY_NAME = "offline"

# ActionData constants
SKILL_USE = 1
DO_NOTHING = 3
TURN_READY = 5
INITED = 7
AFTER_PLAY_ACTION = 11
FINISHED_INIT = 13

# ActionEventType.AttackHp
ATTACK_HP = 4


def _fighter(fid, pid, name, race=1, hp=100, atk=30, df=5,
             skills="1000001_0", pos="0_0"):
    return {
        "id": fid, "cgi": 0, "name": name, "nname": "", "lvl": 1,
        "maxHp": hp, "raceId": race, "ps": pos, "skills": skills,
        "attr": "0,0,0,0,0,0", "bfs": "", "hp": hp, "hi": pid,
        "dg": atk, "df": df,
    }


def _team(tid, pid, name, fid=1, hp=100, atk=30, race=1, skills="1000001_0"):
    skill_id = str(skills).split("_")[0]
    return {
        "lid": tid, "te": 1,
        "rss": [{"ris": str(race), "sis": skill_id, "bis": ""}],
        "cts": [_fighter(fid, pid, name, race=race, hp=hp, atk=atk, skills=skills)],
        "pli": [{"id": pid, "name": name, "nn": name, "pw": 1,
                 "type": 0, "size": 1, "fm": ""}],
    }


def _action(at, tid, pid, fid, si=0, rn=1, trl=None, isjs=False,
            cer=None, pcg=None, cq=""):
    # ActionData always dereferences trl/pcg/cer, so they must exist.
    return {
        "at": at, "cli": tid, "cpi": pid, "cci": fid, "si": si,
        "rn": rn, "cer": cer or {}, "trl": trl or [], "pcg": pcg or [],
        "isjs": isjs, "cq": cq,
    }


def _hit(tid, pid, fid, dmg, crit=False, final_hp=None):
    # SkipAttackCourse applies hitResult.stageEvents.afterSkillEvents, so put
    # the AttackHp event there (el is only consumed by NormalAttack).
    ev = {"t": ATTACK_HP, "hp": dmg, "iah": False}
    er = {"bel": [], "el": [], "ael": [ev]}
    if final_hp is not None:
        er["ahp"] = final_hp
    return {"tli": tid, "tpi": pid, "tci": fid, "ishit": True,
            "iscr": crit, "er": er}


def build_start(enemy_race: int = 1, enemy_name: str = "野生唐小妖",
                enemy_skill: str = "1000001_0"):
    """Return the `br` object for a 1v1 PVE battle.

    DataManager maps pa -> near team (side A: the player) and pb -> far team
    (side B), so paw means the player's side won.
    """
    enemy = _team(2, 2, enemy_name, hp=100, atk=10,
                  race=enemy_race, skills=enemy_skill)
    mine = _team(1, MY_UID, MY_NAME, hp=100, atk=30, race=1,
                 skills="1000001_0")
    ors = {
        "bi": 1,
        "fp": "Default",
        "bm": 0,
        "cq": "",
        "pa": mine,
        "pb": enemy,
    }
    return {
        "ors": ors,
        "al": [],
        "sil": None,
        "isreplay": False,
        "attackerUserName": None,   # -> client falls back to UserInfo.userName
        "_@baok": "PVE_TEST",
    }


def build_finished_init():
    """First ar: opens the battlefield (countdown), no combat yet."""
    return {
        "seq": 1,
        "al": [_action(FINISHED_INIT, 1, MY_UID, 1)],
        "be": False,
    }


def build_round():
    """Second ar: apply HP results without waiting on attack animations.

    DoNothing uses SkipAttackCourse, which calls handleFinalState() and reads
    the hit result's `ahp` (final HP) - no missing skill-effect animation has
    to finish, so the round always advances.
    """
    enemy_attack = _action(
        DO_NOTHING, 2, 2, 1, si=0, rn=1,
        trl=[_hit(1, MY_UID, 1, 10, final_hp=90)],
    )
    my_attack = _action(
        DO_NOTHING, 1, MY_UID, 1, si=0, rn=1,
        trl=[_hit(2, 2, 1, 100, crit=True, final_hp=0)],
    )
    return {
        "seq": 2,
        "al": [enemy_attack, my_attack],
        "be": True,
        "paw": True,   # my team is A (near) -> paw means I win
        "pbw": False,
    }
