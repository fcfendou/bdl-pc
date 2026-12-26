"""王者排位赛 (HighLadder) — PVPExtension ext 7 (7_0_x) state and payloads.

Client module: highladder.swf -> mmo.highladder.*
  HighLadderClient:  7_0_0 info, 7_0_1 detail, 7_0_2 match, 7_0_3 cancel,
                     7_0_101 rank, 7_0_102 period bonus,
                     7_0_103 exchange detail, 7_0_104 exchange prize.
  HLBattleManager:   push 7_0_A (match ok) / 7_0_B (fight end).

HighLayerInfo.parseServerInfo reads: id, l, s, cw, tct, wm, hg, lml.
Rank rows (HLRankTileSp): info_r, info_nn, info_un, info_l, info_psd.
Fight records (HighLadderFightRecord): pi, ri, l, r, isWin, rt, bi
  where r = "uid|nickName|layer|power".
"""
from __future__ import annotations

import random
import time

PVP_1V1 = 1001
PVP_2V2 = 1002
MAX_LAYER = 36
LAYER_SCORE_MAX = 100

# HighLadderLayerConfigs.data
LAYER_NAMES = {
    0: "新手",
    1: "青铜7", 2: "青铜6", 3: "青铜5", 4: "青铜4", 5: "青铜3",
    6: "青铜2", 7: "青铜1",
    8: "白银7", 9: "白银6", 10: "白银5", 11: "白银4",
    12: "白银3", 13: "白银2", 14: "白银1",
    15: "黄金7", 16: "黄金6", 17: "黄金5", 18: "黄金4",
    19: "黄金3", 20: "黄金2", 21: "黄金1",
    22: "铂金7", 23: "铂金6", 24: "铂金5", 25: "铂金4",
    26: "铂金3", 27: "铂金2", 28: "铂金1",
    29: "钻石7", 30: "钻石6", 31: "钻石5", 32: "钻石4",
    33: "钻石3", 34: "钻石2", 35: "钻石1",
    36: "王者",
}

# HighLadderConfig.RandomNames — used for the offline matchmaking pool.
NICK_NAMES = [
    "输不起的玩家", "你的克星", "你的协会会长", "小编—小火车", "大土豪",
    "一代宗师", "神秘的妖怪", "吃货零食鼠", "杯具", "有关专家",
    "扫地僧", "你的同桌", "班长", "有爱的美术姐姐", "作弊的程序员",
    "菜鸟同学", "铁拳少林", "捣乱的熊孩子", "S阶同学", "喝醉的酒鬼",
    "有钱任性的土豪", "学霸·100分鸡", "嚣张的猫老大", "竞技场第一名",
    "超级宅男", "神秘的M先生", "黑王！",
]

_rng = random.Random(20160930)

# Stable NPC ladder used for rank / buddy lists.  (layer, score, nick)
_LADDER: list[dict] = []


def _build_ladder() -> None:
    if _LADDER:
        return
    layer_plan = (
        [36] * 2 + [35] * 2 + [34, 33, 33, 32, 32, 31] +
        [30, 29, 29, 28, 27, 26, 25, 24, 23, 22, 21] +
        [20, 19, 18, 17, 16, 15, 14, 13, 12, 11, 10, 9, 8, 7, 6, 5, 4, 3]
    )
    names = NICK_NAMES[:]
    _rng.shuffle(names)
    for i, layer in enumerate(layer_plan):
        _LADDER.append({
            "un": f"npc_{i:03d}",
            "nn": names[i % len(names)],
            "l": layer,
            "s": _rng.randint(0, LAYER_SCORE_MAX - 1),
        })
    _LADDER.sort(key=lambda e: (e["l"], e["s"]), reverse=True)


def new_profile(pvp_id: int = PVP_1V1) -> dict:
    """A fresh ladder profile: 青铜5 / 40 分."""
    return {
        "id": pvp_id,
        "l": 3,
        "s": 40,
        "cw": 0,
        "tct": 0,
        "wm": 0,
        "hg": True,
        "lml": 0,
        "records": [],
    }


def info(state: dict) -> dict:
    """HighLayerInfo.parseServerInfo payload."""
    return {k: state[k] for k in ("id", "l", "s", "cw", "tct", "wm",
                                  "hg", "lml")}


def layer_name(layer: int) -> str:
    return LAYER_NAMES.get(int(layer), "新手")


def _player_entry(state: dict, nick: str, un: str) -> dict:
    return {"un": un, "nn": nick, "l": int(state["l"]),
            "s": int(state["s"]), "me": True}


def _full_ladder(state: dict, nick: str, un: str) -> list[dict]:
    _build_ladder()
    rows = [dict(e) for e in _LADDER]
    rows.append(_player_entry(state, nick, un))
    rows.sort(key=lambda e: (e["l"], e["s"]), reverse=True)
    return rows


def rank_of(state: dict, nick: str, un: str) -> int:
    rows = _full_ladder(state, nick, un)
    for i, row in enumerate(rows):
        if row.get("me"):
            return i + 1
    return len(rows)


def opponent(state: dict, rng: random.Random | None = None) -> dict:
    """A ladder rival within ±1 layer of the player."""
    rng = rng or random
    layer = max(1, min(MAX_LAYER, int(state["l"]) + rng.choice((-1, 0, 0, 1))))
    return {
        "nn": rng.choice(NICK_NAMES),
        "l": layer,
        "pw": rng.randint(9000, 60000),
        "ai": 0,
        "un": "npc_rival",
    }


def settle(state: dict, win: bool, rng: random.Random | None = None) -> dict:
    """Apply one ranked result; returns the fields the client needs."""
    rng = rng or random
    old_layer = int(state["l"])
    if win:
        state["s"] = int(state["s"]) + rng.randint(25, 35)
        state["cw"] = int(state["cw"]) + 1
        state["tct"] = int(state.get("tct", 0)) + 1
        state["wm"] = int(state.get("wm", 0)) + 10
        if state["l"] < MAX_LAYER and state["s"] >= LAYER_SCORE_MAX:
            state["l"] += 1
            state["s"] = 0
        elif state["l"] >= MAX_LAYER:
            state["s"] = min(int(state["s"]), LAYER_SCORE_MAX)
    else:
        state["s"] = int(state["s"]) - rng.randint(10, 18)
        state["cw"] = 0
        if state["s"] < 0:
            if state["l"] > 0:
                state["l"] -= 1
                state["s"] = 70
            else:
                state["s"] = 0
    return {
        "old_layer": old_layer,
        "new_layer": int(state["l"]),
        "old_score": None,  # filled by caller when needed
        "win": bool(win),
    }


def record_fight(state: dict, rival: dict, win: bool, battle_id: int) -> dict:
    """Append a HighLadderFightRecord; keeps the newest ten."""
    records = state.setdefault("records", [])
    rec = {
        "pi": int(state["id"]),
        "ri": len(records) + 1,
        "l": int(state["l"]),
        "r": f"npc|{rival['nn']}|{rival['l']}|{rival['pw']}#",
        "isWin": 1 if win else 2,
        "rt": int(time.time() * 1000),
        "bi": int(battle_id),
    }
    records.append(rec)
    del records[:-10]
    return rec


def match_notify(rival: dict) -> dict:
    """Push 7_0_A: HLBattleManager.CounterTipsPanel shows the rival card."""
    return {"msg": {"mt": 1, "rvl": [rival]}}


def fight_end(state: dict, rival: dict, win: bool, battle_id: int,
              change_set_id: int = 0, valuation: int = 3) -> dict:
    """Push 7_0_B: HLBalancePanelBase reads these top-level `fr` fields."""
    return {"fr": {
        "bi": int(battle_id),
        "bs": 1 if win else 2,
        "ai": int(rival.get("ai") or 0),
        "rvl": [rival],
        "vc": valuation,
        "info": info(state),
        "rk": rank_of(state, "", ""),
        "cs": int(change_set_id),
    }}


def detail(state: dict, nick: str, un: str,
           rng: random.Random | None = None) -> dict:
    """7_0_1 `di`: info + my rank + fight records + buddy list."""
    rng = rng or random
    rows = _full_ladder(state, nick, un)
    buddies = []
    for row in rows:
        if row.get("me"):
            continue
        if abs(int(row["l"]) - int(state["l"])) <= 2 and len(buddies) < 6:
            buddies.append({"un": row["un"], "nn": row["nn"],
                            "l": row["l"], "s": row["s"]})
    return {
        "info": info(state),
        "rk": rank_of(state, nick, un),
        "rl": list(state.get("records") or [])[-10:],
        "dl": buddies,
    }


def rank_rows(state: dict, nick: str, un: str,
              frm: int = 1, limit: int = 20) -> list[dict]:
    """7_0_101 rows for HLRankTileSp."""
    rows = _full_ladder(state, nick, un)
    frm = max(1, int(frm))
    limit = max(1, min(50, int(limit)))
    out = []
    for i, row in enumerate(rows[frm - 1:frm - 1 + limit]):
        out.append({
            "info_r": frm + i,
            "info_nn": row["nn"],
            "info_un": row["un"],
            "info_l": row["l"],
            "info_psd": None,
        })
    return out
