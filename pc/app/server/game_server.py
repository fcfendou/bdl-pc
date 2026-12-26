"""超凡巴迪龙 offline game server (protocol emulation).

Wire format (client -> server):
    int32  length  = 4 + len(payload)
    int32  packetNum
    byte[] payload XOR packetNum-bytes   (big-endian int32 key, repeating)

Wire format (server -> client):
    int32  length
    byte[] payload
        payload[0] = 0 (sys) | 1 (ext) | 2 (extB)
        sys:  short action, int roomId, ...
        ext:  AMF3 object (must carry _cmd)
        extB: raw bytes

Extension requests (sys 10033):
    short extId, UTF command, AMF3 {data: ByteArray(encrypted AMF3 param object)}
The param object XOR/byte-swap obfuscation is keyed by the per-extension
sequence number that lives *inside* the encrypted blob, so we recover the key
from the known AMF3 object prefix instead of replaying the client RNG.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import struct
import time
import traceback
from pathlib import Path

import gamedata

import amf3
import battle
import arena
import highladder
import petstats
import petelements
import petlevel
import random
import re
import skills
import searchmon
import souls

LOG_PATH = Path("D:/bdlrev/logs/game_server.jsonl")
STATE_PATH = Path("D:/bdlrev/data/player_state.json")
BATTLE_STATE_PATH = Path("D:/bdlrev/data/battle_state.json")
LAST_ERROR_PATH = Path("D:/bdlrev/data/last_error.json")
AVATAR_OVERRIDE_PATH = Path("D:/bdlrev/data/avatar_override.json")

# HeadPortraitConfig: 0 and 8 are free; the 24/32/34/38/44/46/48 art is the
# only set that survived in this dump, so they are granted on login.  Border
# 1000/1001 are the two free frames.
HEAD_OWNED = {0, 8, 24, 32, 34, 38, 44, 46, 48}
HEAD_SPECIAL_OWNED = {24, 32, 34, 38, 44, 46, 48}
HEAD_BORDERS = {1000, 1001}


def set_battle_state(on: bool, user: str | None = None) -> None:
    """Track battle visibility per user.  Several test accounts can be
    connected at once, so a global flag would flip when an alt logs in."""
    try:
        data = {}
        try:
            loaded = json.loads(BATTLE_STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, ValueError):
            pass
        users = data.get("users")
        if not isinstance(users, dict):
            users = {}
        if user:
            users[user] = bool(on)
            data["users"] = users
            data["on"] = bool(on)
        else:
            data["on"] = bool(on)
        data["t"] = round(time.time(), 3)
        BATTLE_STATE_PATH.write_text(
            json.dumps(data), encoding="utf-8")
    except OSError:
        pass


def report_error(context: str, trace: str, user: str | None = None) -> None:
    """Persist the most recent real exception so the H5 page can show the
    reason instead of failing silently (the Flash client swallows it)."""
    lines = [ln for ln in trace.strip().splitlines() if ln.strip()]
    reason = lines[-1] if lines else context
    where = None
    for ln in reversed(lines):
        if ln.lstrip().startswith('File "'):
            where = ln.strip()
            break
    rec = {"t": round(time.time(), 3), "context": context,
           "reason": reason, "where": where, "user": user,
           "trace": trace[-4000:]}
    try:
        LAST_ERROR_PATH.parent.mkdir(parents=True, exist_ok=True)
        LAST_ERROR_PATH.write_text(
            json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
FLAG_DIR = Path("D:/bdlrev/data")


def bdl_flag(name: str) -> bool:
    """Debug switches flip at runtime by creating data/<name>.flag."""
    return (FLAG_DIR / (name + ".flag")).exists()
KNOWN_SKILLS_PATH = Path("D:/bdlrev/data/known_skills.json")
try:
    KNOWN_SKILLS = {int(x) for x in json.loads(
        KNOWN_SKILLS_PATH.read_text(encoding="utf-8"))}
except (OSError, ValueError):
    KNOWN_SKILLS = set()
try:
    SKILL_META = json.loads(
        Path("D:/bdlrev/data/skill_meta.json").read_text(encoding="utf-8"))
except (OSError, ValueError):
    SKILL_META = {}
POLICY = b'<cross-domain-policy><allow-access-from domain="*" to-ports="*"/></cross-domain-policy>\x00'

# VipService keeps this object and VipMainStack dereferences ved during
# panel init; the original server sent a structured vif even for non-VIPs.
VIP_INFO = {"ved": 0, "cn": 0, "fod": 0, "lv": 0}

UP_LOGIN = 10016
UP_LOGOUT = 10017
UP_JOIN_ROOM = 10012
UP_LEAVE_ROOM = 10013
UP_HIT = 10011
UP_PUB_MSG = 10020
UP_SET_UVARS = 10028
UP_SET_RVARS = 10027
UP_XT_REQ = 10033
UP_XT_REQ_B = 10034
UP_AS_OBJ = 10002

DN_JOIN_OK = 20019
DN_JOIN_KO = 20018
DN_LOG_KO = 20021
DN_LEAVE_ROOM = 20020
DN_UVARS = 20039
DN_RVARS = 20034
DN_PUB_MSG = 20026
DN_USER_ENTER = 20036
DN_USER_GONE = 20037
DN_EXT = 20041
DN_EXTB = 20043


def log(event: str, **kw) -> None:
    rec = {"t": round(time.time(), 3), "event": event, **kw}
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False, default=repr) + "\n")
    print(f"[{event}] " + json.dumps({k: v for k, v in kw.items() if k not in ('raw',)}, ensure_ascii=False, default=repr)[:400])
    if event in ("error", "manual_action_error", "manual_auto_error",
                 "hl_result_error") and kw.get("trace"):
        report_error(event, kw["trace"], kw.get("user"))


# --------------------------------------------------------------------------
# request decryption
# --------------------------------------------------------------------------
MERSENNE = 2147483647


def lcg(x: int) -> int:
    """Park-Miller minimal standard step used by mmo.msgseq.getMyNextSeq."""
    test = 16807 * (x % 127773) - 2836 * (x // 127773)
    return test if test > 0 else test + MERSENNE


def next_seq(state: int, prev: int, uid: int) -> tuple[int, int]:
    """Return (new_rng_state, seq) mirroring getMyNextSeq()."""
    base = 72
    if prev != 0:
        n = (uid % 108) + ((prev >> 1) & 0x0FFFFFFE)
        base = 816 if n >= 123216728 else n * 4
    r1 = lcg(state)
    r2 = lcg(r1)
    r3 = lcg(r2)
    seq = ((r3 & 3) | base | (((r2 << 2) + (r1 << 17)) & 0xE0000000)) & 0xFFFFFFFF
    if seq >= 0x80000000:
        seq -= 0x100000000
    return r3, seq


def key_of(seq: int) -> bytes:
    s = seq
    if s != 0:
        s = (s & 0x1FFFFFFC) >> 2
    return bytes([(s >> 22) & 0xFF, (s >> 18) & 0xFF, (s >> 9) & 0xFF, (s >> 2) & 0xFF])


def key_from_prev(prev: int, uid: int) -> bytes:
    """Key for the next request with this ext id, from the previous seq.

    getMyNextSeq derives the low bits from the previous sequence for the same
    extension id; the RNG only randomizes bits 0-1 and 29-31, which the
    encryption key ignores.  So the key chain is deterministic and does not
    need the client RNG at all.
    """
    if prev == 0:
        base = 72
    else:
        n = (uid % 108) + ((prev & 0xFFFFFFFF) >> 1 & 0x0FFFFFFE)
        base = 816 if n >= 123216728 else n * 4
    s = base >> 2
    return bytes([(s >> 22) & 0xFF, (s >> 18) & 0xFF, (s >> 9) & 0xFF, (s >> 2) & 0xFF])


def _swap_dwords(buf: bytearray) -> bytearray:
    for i in range(len(buf) // 4):
        o = i * 4
        if i & 1:
            buf[o + 1], buf[o + 3] = buf[o + 3], buf[o + 1]
        else:
            buf[o + 0], buf[o + 2] = buf[o + 2], buf[o + 0]
    return buf


def decrypt(cipher: bytes, key: bytes) -> bytes:
    """Inverse of encryptByteArray: un-swap dwords, then XOR the repeating key."""
    out = _swap_dwords(bytearray(cipher))
    for i in range(len(out)):
        out[i] ^= key[i % 4]
    return bytes(out)


def encrypt(plain: bytes, key: bytes) -> bytes:
    out = bytearray(plain)
    for i in range(len(out)):
        out[i] ^= key[i % 4]
    return bytes(_swap_dwords(out))


# --------------------------------------------------------------------------
# packet helpers
# --------------------------------------------------------------------------
def pkt(payload: bytes) -> bytes:
    return struct.pack(">i", len(payload)) + payload


def sys_packet(action: int, room_id: int = -1, body: bytes = b"") -> bytes:
    return pkt(bytes([0]) + struct.pack(">hi", action, room_id) + body)


def ext_packet(obj: dict) -> bytes:
    return pkt(bytes([1]) + amf3.encode(obj))


def utf(s: str) -> bytes:
    raw = s.encode("utf-8")
    return struct.pack(">h", len(raw)) + raw


def read_utf(buf: bytes, pos: int) -> tuple[str, int]:
    n = struct.unpack(">h", buf[pos:pos + 2])[0]
    return buf[pos + 2:pos + 2 + n].decode("utf-8", "replace"), pos + 2 + n


# --------------------------------------------------------------------------
# world state (deliberately tiny; grows as commands get implemented)
# --------------------------------------------------------------------------
# Starter outfit materials for the scene avatar.  The dump has two copies of
# several skins: an album-only _B copy under others/a0 and the real scene _C
# skin at the dump root.  4 (base head) + 5 (base body) supply the skin colour;
# without them the transparent body 1 leaves only a blue ghost under the
# clothes.  6..11 (male newbie) are absent, 12..16 are the complete female set.
STARTER_CLOTHES = (4, 5, 12, 13, 14, 15, 16)
STARTER_AVATAR = ";".join(str(i) for i in STARTER_CLOTHES)

# Two complete, original-config outfits.  4/5 are the shared skin head+body,
# 12..16 are the female newbie set and 158/284/60/110/257 the black male
# school uniform available in the dump.  Every id below has a real _C scene
# SWF, so the wardrobe never leaves a part missing.
OUTFITS = {
    "female": {
        "label": "女生·新手装",
        "clothes": [4, 5, 12, 13, 14, 15, 16],
    },
    "male": {
        "label": "男生·黑系校服",
        "clothes": [4, 5, 215, 284, 60, 287, 285],
    },
    # 男装变体：dump 里的男发只有 215（橙发+头带）和 158（橙色尖刺），
    # 280/253 是偏女性的发型；裤子只有 287 是真长裤（295/274 是裙子）。
    "male_spiky": {
        "label": "男生·尖刺发",
        "clothes": [4, 5, 158, 284, 60, 287, 285],
    },
    "male_coat": {
        "label": "男生·外套长裤",
        "clothes": [4, 5, 215, 284, 198, 287, 285, 272],
    },
}
OWNED_CLOTHES = sorted({i for o in OUTFITS.values() for i in o["clothes"]} | set(STARTER_CLOTHES))

PET_RACES = {int(r["RaceId"]): r for r in json.loads(
    Path("D:/bdlrev/data/pet_races.json").read_text(encoding="utf-8"))}

# Exp food (material type 4 / Item.type 4).  Values are the client's own
# M_MaterialUse table (MaterialUseConfigXML), so the preview in 等级 tab and
# the server result agree:
#   1 小饼干 500  2 大饼干 1000  3 超级饼干 2000  86 星星饼干 10000
#   88 十万经验饼干 100000
EXP_FOOD = {1: 500, 2: 1000, 3: 2000, 86: 10000, 88: 100000}
EXP_FOOD_NAMES = {1: "小饼干", 2: "大饼干", 3: "超级饼干",
                  86: "星星饼干", 88: "十万经验饼干"}
# Fresh accounts get a stack of each so the 等级 tab grid is not empty.
STARTER_ITEMS = {1: 200, 2: 100, 3: 50, 86: 10, 88: 2}


def _scene_skin_races() -> set[int]:
    """Races that really have an a02<race> scene skin (dump + stubs).

    The client maps raceId -> clothesId 20000+raceId -> a02xxxx.swf.  Its
    ClothesPartsDatas has entries for far more races than the dump ships
    skins for, so following one of those loads nothing and the pet shows up
    as a ghost.  Only let the player follow races that have the asset.
    """
    races = set()
    for root in ("D:/bdl", "D:/bdlrev/stubs"):
        try:
            for name in os.listdir(root):
                low = name.lower()
                if not low.startswith("a02"):
                    continue
                digits = "".join(ch for ch in name.split("[")[0][3:]
                                 if ch.isdigit())
                if len(digits) >= 4:
                    try:
                        races.add(int(digits))
                    except ValueError:
                        pass
        except OSError:
            continue
    return races


FOLLOW_RACES = _scene_skin_races()

# 妖魂: free install/remove.  Three slots per pet (SubPanel_element.
# PetElementNum), unlocked at pet level 0/15/30.  New accounts get a few souls
# to try the system with; ids come from data/pet_elements.json "levels".
SOUL_SLOTS = 3
SOUL_SLOT_LEVELS = (0, 15, 30)
STARTER_SOULS = [(8, 5), (9, 5), (10, 5), (11, 5), (12, 5), (13, 5)]
# 在线奖励：分钟阈值 -> (金币, 道具)
ONLINE_AWARD = {
    1: (5, 300, {}),
    2: (15, 0, {1: 2}),          # 小饼干 x2
    3: (25, 600, {}),
    4: (40, 0, {2: 3}),          # 大饼干 x3
    5: (60, 1200, {3: 1}),       # 超级饼干 x1
    6: (80, 0, {86: 1}),         # 星星饼干 x1
    100: (600, 5000, {}),        # 月度
    101: (1200, 0, {88: 1}),     # 十万经验蛋糕 x1
}
SOUL_GACHA_COST = 300         # 金币抽妖魂单价
TALENT_TOTAL = 16            # 天赋总数（4 项合计）
TALENT_MAX = 6               # 单项上限

# Newbie mainline.  Task 100 ("第三版主线", autoOpen) is the only starter that
# is not date-gated in TaskService.isTaskCanStart today, and it loads the
# School FB scene (task 50/51 would load the missing NewComer map).
TASK_ID = 100
TASK_STEPS = 7
# Task100's ext script runs its own guided battles (playGuideBattle) and asks
# the server to advance with cmdRunTaskStep once each scene finishes; the
# server must not inject 1023_11 into that flow.
TASK_STEP_BATTLES: dict[int, tuple[int, str]] = {}
# 100_2 is the client's scripted guide battle (playGuideBattle(3)); its
# tutorial assets are absent from the dump, so it cannot finish.  Skip it and
# let Task100Initialler.onStep2Finish run (task bonus + NPC talk for 100_3).
# 100_6's sceneinit comic (task100_comic4/task100_matchmv) is missing too; the
# patched task100 SWF drops the action and the step advances straight to 7.
SKIP_STEPS = {2, 6}
TASK_STEP_TEXT = {
    1: "新手任务：去学校看看。",
    2: "新手任务：在学校里走走，熟悉一下环境。",
    3: "新手任务：四处看看，找找有没有妖怪的踪迹。",
    4: "新手任务：准备好你的妖怪，马上要战斗了。",
    5: "新手任务：打败出现的零食鼠！",
    6: "新手任务：暴食蛤蟆出现了，打败它！",
    7: "新手任务：战斗胜利！领取你的第一只妖怪吧。",
}


TOWER_FLOORS: dict[int, dict] = {}


def _load_tower_floors() -> dict[int, dict]:
    """Parse the client's 25-floor FengYaoTaData table (read-only)."""
    import re as _re
    path = Path("D:/bdlrev/src/interfaces/scripts/mmo/interfaces/fengyaota/FengYaoTaData.as")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    out = {}
    for chunk in text.split("new FengYaoTaConfig(")[1:]:
        m = _re.match(r"(\d+),(\d+),(\d+),(\d+)", chunk)
        if not m:
            continue
        tail = _re.findall(r',"([^"]+)",(\d+)\)', chunk)
        if not tail:
            continue
        name, power = tail[-1]
        out[int(m.group(1))] = {
            "race": int(m.group(2)), "star": int(m.group(3)),
            "boss_id": int(m.group(4)), "name": name,
            "power": int(power),
        }
    return out


TOWER_FLOORS = _load_tower_floors()
KO_BOSSES: dict[int, dict] = gamedata.ko_bosses()


class Player:
    def __init__(self, uid: int, name: str):
        self.uid = uid
        self.name = name
        self.display_name = name      # 玩家改名只改显示名，存档 key 不变
        self.room_id = -1
        self.room_name = ""
        self.last_login = int(time.time() * 1000)
        self.task_step = 1          # current 100_<step>
        self.task_state = 1         # UserTaskState.NOT_ACCEPT until 3_6
        self.guide_started = False
        self.pets: list[dict] = []
        self.pets_granted = False
        self.formation: list[int] = []
        # 阵容槽位: fi -> {name, ps(12 slots), fbt}.  The client's formation
        # bars are 0-based and its "create" button uses the bar index as the
        # new id, so ids must start at 0 (otherwise the second bar collides
        # with id 1 and shows the same team).
        self.formations: dict[int, dict] = {}
        self.formation_id = 0
        self.formation_name = "阵型1"
        self.hl = {highladder.PVP_1V1: highladder.new_profile(highladder.PVP_1V1),
                   highladder.PVP_2V2: highladder.new_profile(highladder.PVP_2V2)}
        self.arena_auto = False
        self.rank_auto = False
        self.wild_auto = False
        self.clothes: list[int] = list(STARTER_CLOTHES)
        self.items: dict[int, int] = dict(STARTER_ITEMS)   # material type 4
        self.souls: list[dict] = [{"sid": 100 + i, "di": di, "lv": lv}
                                  for i, (di, lv) in enumerate(STARTER_SOULS)]
        self.favor: dict[int, int] = {}          # raceId -> 好感度 (0-100)
        self.fengyao: dict[int, int] = {}        # 封妖塔层 id -> 星数
        self.ko: dict[int, int] = {}             # 怪物KO id -> 已通关
        self.gold = 1000                 # 金币 (money id 1)
        self.online_since = int(time.time())
        self.online_claimed: list[int] = []
        self.head_aid = 0           # HeadPortrait: icon + border*1000
        self.follow_pet_id = 0      # PJZExtension 5_3_8: scene follow pet
        self.task_battle_step = 0   # battle in progress for this step

    @property
    def task_key(self) -> str:
        return f"{TASK_ID}_{self.task_step}"

    def task_obj(self) -> dict:
        return {
            "tsk": self.task_key,
            "s": self.task_state,
            "ed": "",
            "edb": "",
            "t": 0,
            "at": self.last_login,
            "ft": 0,
        }

    def follow_var(self) -> str:
        """Room user variable `fp`: petId,raceId,nickname (empty = no follow)."""
        if not self.follow_pet_id:
            return ""
        for pet in self.pets:
            try:
                if int(pet.get("id") or 0) == int(self.follow_pet_id):
                    race = int(pet.get("ri") or 0)
                    if race > 0:
                        return "%d,%d,%s" % (
                            int(self.follow_pet_id), race,
                            str(pet.get("rn") or ""))
            except (TypeError, ValueError):
                continue
        self.follow_pet_id = 0
        return ""

    def to_user_vars(self) -> dict:
        # DefaultPlayerGenerator reads "nn" (nickname) and "avatar" (clothes
        # ids).  Other players' avatars come from the "c" var.
        outfit = ";".join(str(i) for i in self.clothes) or STARTER_AVATAR
        male_sets = [set(o["clothes"]) for k, o in OUTFITS.items()
                     if k.startswith("male")]
        sex = "1" if set(self.clothes) in male_sets else "2"
        return {"uid": self.uid, "nn": self.display_name or self.name,
                "avatar": outfit,
                "c": outfit, "sex": sex, "fp": self.follow_var()}


class Session:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, server: "GameServer"):
        self.reader = reader
        self.writer = writer
        self.server = server
        self.player: Player | None = None
        self.pending = b""
        self.seq_history: list[tuple[int, bytes]] = []
        self.rng_state: int | None = None
        self.rng_solved = False
        self.seq_prev: dict[int, int] = {}
        self.last_seq: int | None = None
        self.battle_sent = False
        self.battle_round_sent = False
        self.search_race = 1
        self.search_fight = 4
        self.search_name = "野生唐小妖"
        self.guide_task: asyncio.Task | None = None
        self.arena_rounds: list[dict] | None = None
        self.arena_sent = False
        self.hl_matching = False
        self.hl_battle: dict | None = None
        self.manual: dict | None = None
        self.manual_task: asyncio.Task | None = None
        self.auto_rank_done = False

    async def chat(self, text: str) -> None:
        """PUB_MSG from the player: int senderId + prefixed message."""
        if self.player is None or self.player.room_id <= 0:
            return
        if os.environ.get("BDL_NO_CHAT") == "1":
            return
        body = struct.pack(">i", self.player.uid) + utf(text)
        await self.send(sys_packet(DN_PUB_MSG, self.player.room_id, body))

    async def push_task_change(self, ct: int) -> None:
        if self.player is None:
            return
        await self.reply("3_4", ut=self.player.task_obj(), ct=ct, x={})

    async def join_room(self, name: str) -> int:
        """Send the SmartFox JOIN_OK packet for `name` and track the room."""
        room_id = 100 + self.server.room_seq()
        if self.player:
            self.player.room_id = room_id
            self.player.room_name = name
        out = struct.pack(">i", room_id) + utf(name) + struct.pack(">i", 100) + utf("")
        out += struct.pack(">h", 0)          # room variables
        out += struct.pack(">h", 1)          # users
        pid = self.player.uid if self.player else 0
        pname = self.player.name if self.player else ""
        out += struct.pack(">i", pid) + utf(pname)
        uv = self.player.to_user_vars() if self.player else {"uid": 0, "nn": ""}
        out += struct.pack(">h", len(uv))
        for k, v in uv.items():
            out += utf(k) + (b"n" if k == "uid" else b"s") + utf(str(v))
        await self.send(sys_packet(DN_JOIN_OK, room_id, out))
        if os.environ.get("BDL_AUTO_ARENA") == "1" and self.player \
                and not self.player.arena_auto:
            self.player.arena_auto = True
            asyncio.create_task(self.server._auto_arena(self))
        if os.environ.get("BDL_AUTO_RANK") in ("1", "loop") and self.player \
                and not self.auto_rank_done:
            self.auto_rank_done = True
            asyncio.create_task(self.server._auto_rank(self))
        if bdl_flag("auto_match") and self.player and not self.auto_rank_done:
            self.auto_rank_done = True
            asyncio.create_task(self.server._auto_rank(self, delay=10.0))
        if os.environ.get("BDL_AUTO_FENGYAO") == "1" and self.player                 and not getattr(self.player, "fengyao_auto", False):
            self.player.fengyao_auto = True
            asyncio.create_task(self.server._auto_fengyao(self))
        if os.environ.get("BDL_AUTO_WILD") == "1" and self.player                 and not self.player.wild_auto:
            self.player.wild_auto = True
            asyncio.create_task(self.server._auto_wild(self))
        return room_id


    async def _battle_later(self) -> None:
        """Push a test PVE battle a few seconds after entering School."""
        await asyncio.sleep(8)
        if self.battle_sent or self.player is None:
            return
        self.battle_sent = True
        await self.server.push_battle(self)

    async def send(self, data: bytes) -> None:
        log("send", hex=data[:80].hex(), size=len(data))
        self.writer.write(data)
        await self.writer.drain()

    async def run(self) -> None:
        peer = self.writer.get_extra_info("peername")
        log("connect", peer=str(peer))
        # The original server pushes the socket policy immediately after accept;
        # the client strips a leading '<...>\0' block before parsing packets.
        await self.send(POLICY)
        try:
            while True:
                head = await self.reader.readexactly(4)
                size = struct.unpack(">i", head)[0]
                if size <= 0 or size > 8 * 1024 * 1024:
                    log("bad_frame", size=size)
                    break
                body = await self.reader.readexactly(size)
                await self.handle_frame(body)
        except (asyncio.IncompleteReadError, ConnectionResetError):
            pass
        except Exception:
            log("error", trace=traceback.format_exc())
        finally:
            if self.player is not None:
                try:
                    self.server.save_player_state(self.player)
                except Exception:
                    log("state_save_disconnect_fail",
                        trace=traceback.format_exc())
            log("disconnect", peer=str(peer), user=self.player.name if self.player else None)
            set_battle_state(False, self.player.name if self.player else None)
            self.writer.close()
            try:
                await self.writer.wait_closed()
            except Exception:
                pass

    async def handle_frame(self, body: bytes) -> None:
        if len(body) < 4:
            log("short_frame", hex=body.hex())
            return
        packet_num = struct.unpack(">i", body[:4])[0]
        cipher = body[4:]
        key = struct.pack(">i", packet_num)
        payload = bytes(b ^ key[i % 4] for i, b in enumerate(cipher))
        if not payload:
            return
        kind = payload[0]
        log("recv", packet=packet_num, kind=kind, hex=payload[:120].hex())
        if kind == 0:
            await self.on_sys(payload)
        elif kind == 1:
            await self.on_ext(payload[1:])
        elif kind == 2:
            log("extB", hex=payload[1:200].hex())
        else:
            log("unknown_kind", kind=kind)

    # -- sys ---------------------------------------------------------
    async def on_sys(self, payload: bytes) -> None:
        action, room_id = struct.unpack(">hi", payload[1:7])
        body = payload[7:]
        if action == UP_LOGIN:
            zone, p = read_utf(body, 0)
            user, p = read_utf(body, p)
            password, p = read_utf(body, p)
            log("login", zone=zone, user=user, password=password)
            self.player = self.server.login_user(user)
            self.server.ensure_pets(self.player)
            self.server.by_name[self.player.name] = self
            await self.send(ext_packet({
                "_cmd": "logOK",
                "id": self.player.uid,
                "n": self.player.name,
                "lastLoginTime": self.player.last_login,
            }))
        elif action == UP_JOIN_ROOM:
            name, p = read_utf(body, 0)
            log("join_room", room=name)
            await self.join_room(name)
        elif action == UP_HIT:
            pass
        elif action == UP_LEAVE_ROOM:
            pass
        elif action == UP_SET_UVARS:
            pass
        elif action == UP_PUB_MSG:
            msg, _ = read_utf(body, 0)
            log("pub_msg", msg=msg)
            low = msg.strip().lower()
            if low in ("/fight", "fight"):
                self.battle_sent = True
                asyncio.create_task(self.server.push_battle(self))
            elif low in ("/scanfight", "/wildfight"):
                self.battle_sent = True
                asyncio.create_task(self.server.push_battle(self))
            elif low in ("/arena", "arena"):
                asyncio.create_task(self.server.start_arena_from_player(self))
            elif low.startswith("/newpet"):
                argv = msg.split()
                try:
                    race = int(argv[1]) if len(argv) > 1 else 1
                except (ValueError, IndexError):
                    race = 1
                await self.server.add_test_pet(self, race)
            elif low.startswith("/talent"):
                argv = msg.split()
                ta = ":".join(argv[1:5]) if len(argv) >= 5 else ""
                await self.server.chat_talent(self, ta)
            elif low.startswith("/fengyao"):
                argv = msg.split()
                try:
                    floor = int(argv[1]) if len(argv) > 1 else 1
                except (ValueError, IndexError):
                    floor = 1
                asyncio.create_task(self.server.push_fengyao(self, floor))
            elif low.startswith("/souls"):
                await self.server.chat_souls(self)
            elif low.startswith("/equip"):
                argv = msg.split()
                sid = int(argv[1]) if len(argv) > 1 and argv[1].isdigit() else 0
                await self.server.chat_soul_equip(self, sid)
            elif low.startswith("/unequip"):
                argv = msg.split()
                idx = int(argv[1]) if len(argv) > 1 and argv[1].isdigit() else 0
                await self.server.chat_soul_unequip(self, idx)
        elif action == UP_AS_OBJ:
            log("as_obj", hex=body[:200].hex())
        elif action == UP_XT_REQ:
            await self.on_xt_req(body, room_id)
        else:
            log("sys_unhandled", action=action, hex=body[:120].hex())

    # -- ext ---------------------------------------------------------
    async def on_xt_req(self, body: bytes, room_id: int) -> None:
        ext_id = struct.unpack(">h", body[0:2])[0]
        cmd, p = read_utf(body, 2)
        rest = body[p:]
        try:
            outer = amf3.decode(rest)
        except Exception:
            log("xt_outer_decode_fail", ext=ext_id, cmd=cmd, hex=rest[:64].hex())
            return
        raw = outer.get("data") if isinstance(outer, dict) else None
        params: dict = {}
        if isinstance(raw, (bytes, bytearray)):
            raw = bytes(raw)
            self.seq_history.append((ext_id, raw))
            uid = self.player.uid if self.player else 0
            got = self.server.decode_xt(self, ext_id, raw, uid)
            if got is None:
                log("xt_inner_fail", ext=ext_id, cmd=cmd, hex=raw[:48].hex())
            else:
                params = got
        log("xt", ext=ext_id, cmd=cmd, params=params)
        await self.server.dispatch_ext(self, ext_id, cmd, params)

    async def reply(self, cmd: str, **fields) -> None:
        obj = {"_cmd": cmd}
        obj.update(fields)
        await self.send(ext_packet(obj))

    async def on_ext(self, payload: bytes) -> None:
        """Ext message from the client: it still carries the sys-style header."""
        if len(payload) < 6:
            log("ext_short", hex=payload[:40].hex())
            return
        action, room_id = struct.unpack(">hi", payload[0:6])
        body = payload[6:]
        if action == UP_XT_REQ:
            await self.on_xt_req(body, room_id)
        elif action == UP_XT_REQ_B:
            log("xtB", hex=body[:200].hex())
        else:
            try:
                obj = amf3.decode(body)
            except Exception:
                log("ext_decode_fail", action=action, hex=body[:100].hex())
                return
            log("ext_in", action=action, obj=obj)


class GameServer:
    def __init__(self):
        set_battle_state(False)
        self.room_counter = 0
        self.users: dict[str, Player] = {}
        self.by_name: dict[str, "Session"] = {}
        self.handlers: dict[str, object] = {}
        self._register()
        self.seq_prev: dict[int, int] = {}
        self.last_seq_by_ext: dict[int, int] = {}
        self.rng_state: int | None = None
        self.rng_solved = False
        self.last_seq: int | None = None

    # -- external control queue (browser panel) ----------------------
    def _push_user_vars(self, name: str, player) -> None:
        sess = self.by_name.get(name)
        if sess is None or player.room_id <= 0:
            return
        body = struct.pack(">i", player.uid) + struct.pack(">h", 1)
        body += utf("nn") + b"s" + utf(player.display_name or player.name)
        try:
            asyncio.create_task(sess.send(sys_packet(DN_UVARS, player.room_id, body)))
        except RuntimeError:
            pass

    def _ui_push(self, name: str, pet: dict) -> None:
        sess = self.by_name.get(name)
        if sess is None:
            return
        try:
            asyncio.create_task(sess.reply("5_3_0", pts=[self.pet_update(pet)]))
        except RuntimeError:
            pass

    def apply_ui_command(self, cmd: dict) -> bool:
        """Apply one browser-panel command; True when consumed."""
        name = str(cmd.get("user") or "")
        player = self.users.get(name)
        if player is None:
            return False
        action = str(cmd.get("action") or "")
        if action == "claim_online":
            try:
                aid = int(cmd.get("gi") or 0)
            except (TypeError, ValueError):
                aid = 0
            row = ONLINE_AWARD.get(aid)
            minutes = int((time.time() - player.online_since) / 60)
            if row is None or aid in player.online_claimed or minutes < row[0]:
                return True
            _, gold, items = row
            player.online_claimed.append(aid)
            if gold:
                player.gold += gold
            for iid, cnt in items.items():
                player.items[iid] = int(player.items.get(iid, 0)) + cnt
            self.save_player_state(player)
            sess = self.by_name.get(name)
            if sess is not None:
                try:
                    if gold:
                        asyncio.create_task(sess.reply("2_0", t=9, c=0,
                                                       l=[{"i": 1, "n": gold}]))
                    if items:
                        asyncio.create_task(sess.reply(
                            "2_0", t=4, c=0,
                            l=[{"i": k, "n": v} for k, v in items.items()]))
                except RuntimeError:
                    pass
            log("online_award", user=name, id=aid, gold=gold, items=items)
            return True
        if action == "fengyao":
            try:
                floor = int(cmd.get("floor") or 1)
            except (TypeError, ValueError):
                floor = 1
            sess = self.by_name.get(name)
            if sess is not None:
                asyncio.create_task(self.push_fengyao(sess, floor))
            return True
        if action == "ko":
            try:
                ko_id = int(cmd.get("ko") or 0)
            except (TypeError, ValueError):
                ko_id = 0
            sess = self.by_name.get(name)
            if sess is not None:
                asyncio.create_task(self.push_ko(sess, ko_id))
            return True
        if action == "rename_player":
            new = str(cmd.get("name") or "").strip()
            if new and len(new) <= 12:
                player.display_name = new
                self.save_player_state(player)
                self._push_user_vars(name, player)
                log("player_rename", user=name, nn=new)
            return True
        pet = self.find_pet(player, self._int_param(cmd, "pet"))
        if pet is None:
            return True
        if action == "rename_pet":
            new = str(cmd.get("name") or "").strip()
            if new and len(new) <= 12:
                pet["nna"] = new
                self.save_player_state(player)
                self._ui_push(name, pet)
                log("pet_rename", user=name, pet=pet["id"], nn=new)
            return True
        if action == "talent":
            ta = str(cmd.get("ta") or "")
            try:
                vals = [int(x) for x in ta.split(":")]
            except ValueError:
                return True
            if len(vals) != 4 or any(v < 0 or v > TALENT_MAX for v in vals)                     or sum(vals) != TALENT_TOTAL:
                return True
            pet["ta"] = ":".join(str(v) for v in vals)
            petlevel.write_panel(pet, int(pet.get("L") or 1),
                                 int(pet.get("ole") or 0))
            self.save_player_state(player)
            self._ui_push(name, pet)
            log("ui_talent", user=name, pet=pet["id"], ta=pet["ta"])
            return True
        if action == "equip":
            sid = self._int_param(cmd, "sid")
            soul = next((x for x in player.souls
                         if int(x.get("sid") or 0) == sid), None)
            if soul is None:
                return True
            slots = petlevel.parse_souls(pet.get("sg") or "")
            level = int(pet.get("L") or 1)
            if len(slots) >= SOUL_SLOTS or level < SOUL_SLOT_LEVELS[len(slots)]:
                return True
            slots.append((int(soul["di"]), int(soul["lv"])))
            player.souls = [x for x in player.souls if x is not soul]
            self._write_souls(pet, slots)
            self.save_player_state(player)
            self._ui_push(name, pet)
            log("ui_soul_equip", user=name, pet=pet["id"], sid=sid)
            return True
        if action == "hunt":
            soul = self.hunt_soul(player)
            sess = self.by_name.get(name)
            if sess is not None:
                try:
                    asyncio.create_task(sess.chat(
                        f"猎取到 {souls.label(soul['di'], soul['lv'])}"))
                except RuntimeError:
                    pass
            return True
        if action == "swap":
            sid = self._int_param(cmd, "sid")
            idx = self._int_param(cmd, "i")
            soul = next((x for x in player.souls
                         if int(x.get("sid") or 0) == sid), None)
            slots = petlevel.parse_souls(pet.get("sg") or "")
            if soul is None or not (0 <= idx < len(slots)):
                return True
            old_di, old_lv = slots[idx]
            slots[idx] = (int(soul["di"]), int(soul["lv"]))
            player.souls = [x for x in player.souls if x is not soul]
            player.souls.append({"sid": self.next_soul_sid(player),
                                 "di": old_di, "lv": old_lv})
            self._write_souls(pet, slots)
            self.save_player_state(player)
            self._ui_push(name, pet)
            log("ui_soul_swap", user=name, pet=pet["id"], i=idx, sid=sid)
            return True
        if action == "unequip":
            idx = self._int_param(cmd, "i")
            slots = petlevel.parse_souls(pet.get("sg") or "")
            if not (0 <= idx < len(slots)):
                return True
            di, lv = slots.pop(idx)
            sid = max((int(x.get("sid") or 0) for x in player.souls),
                      default=100) + 1
            player.souls.append({"sid": sid, "di": di, "lv": lv})
            self._write_souls(pet, slots)
            self.save_player_state(player)
            self._ui_push(name, pet)
            log("ui_soul_unequip", user=name, pet=pet["id"], i=idx)
            return True
        return True

    def next_soul_sid(self, player) -> int:
        return max((int(x.get("sid") or 0) for x in player.souls), default=100) + 1

    @staticmethod
    def best_soul(player, exclude_sid: int = 0) -> dict | None:
        """Highest quality first, then highest level."""
        order = {"金色": 4, "橙色": 3, "红色": 3, "紫色": 2, "蓝色": 1}
        pool = [x for x in player.souls
                if int(x.get("sid") or 0) != int(exclude_sid)]
        if not pool:
            return None
        return max(pool, key=lambda x: (order.get(
            str(souls.ITEMS.get(int(x.get("di") or 0), {}).get("quality")), 0),
            int(x.get("lv") or 0)))

    def hunt_soul(self, player) -> dict:
        """猎取妖魂: roll one soul into the bag."""
        soul = souls.new_soul(random, self.next_soul_sid(player))
        player.souls.append(soul)
        self.save_player_state(player)
        log("soul_hunt", user=player.name, di=soul["di"], lv=soul["lv"])
        return soul

    async def ui_queue_worker(self) -> None:
        """Poll data/ui_queue.json written by http_server (/api/petui)."""
        path = Path("D:/bdlrev/data/ui_queue.json")
        while True:
            await asyncio.sleep(0.8)
            try:
                if not path.exists():
                    continue
                cmds = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(cmds, list) or not cmds:
                    continue
                path.write_text("[]", encoding="utf-8")
                for cmd in cmds:
                    try:
                        self.apply_ui_command(cmd)
                    except Exception:
                        log("ui_cmd_error", trace=traceback.format_exc())
            except (OSError, ValueError):
                continue
            except asyncio.CancelledError:
                raise

    # -- request decoding -------------------------------------------
    def decode_xt(self, session: "Session", ext_id: int, raw: bytes, uid: int) -> dict | None:
        """Find the key for an ext request and return its decoded params.

        The client keeps its previous seq per extension id.  A reconnect keeps
        the map, a reload resets it, so try both plus the fresh-start value.
        """
        cands = [session.seq_prev.get(ext_id, 0), self.last_seq_by_ext.get(ext_id, 0), 0]
        seen: set[int] = set()
        for prev in cands:
            if prev in seen:
                continue
            seen.add(prev)
            key = key_from_prev(prev, uid)
            plain = decrypt(raw, key)
            try:
                inner = amf3.decode(plain)
            except Exception:
                continue
            if not isinstance(inner, dict) or ":ext_seq;" not in inner:
                continue
            try:
                seq = int(inner[":ext_seq;"])
            except Exception:
                continue
            if key_of(seq) != key:
                continue
            session.seq_prev[ext_id] = seq
            self.last_seq_by_ext[ext_id] = seq
            params = dict(inner)
            params.pop("__class__", None)
            for v in params.values():
                if isinstance(v, dict):
                    v.pop("__class__", None)
            return params
        return None

    # -- sequence/obfuscation ---------------------------------------
    def _candidate_seed_check(self, seed: int, history: list[tuple[int, bytes]], uid: int):
        state = seed
        prev: dict[int, int] = {}
        seqs = []
        for eid, raw in history:
            state, seq = next_seq(state, prev.get(eid, 0), uid)
            prev[eid] = seq
            plain = decrypt(raw, key_of(seq))
            try:
                obj = amf3.decode(plain)
            except Exception:
                return None
            if not isinstance(obj, dict) or ":ext_seq;" not in obj:
                return None
            try:
                if int(obj[":ext_seq;"]) != seq:
                    return None
            except Exception:
                return None
            seqs.append(seq)
        return state, prev, seqs

    def seq_for(self, session: "Session", ext_id: int, raw: bytes) -> int | None:
        uid = session.player.uid if session.player else 0
        if not session.rng_solved:
            now = int(time.time())
            for seed in range(now - 25, now + 3):
                got = self._candidate_seed_check(seed, session.seq_history, uid)
                if got:
                    session.rng_state, session.seq_prev, seqs = got
                    session.rng_solved = True
                    session.last_seq = seqs[-1] if seqs else None
                    log("seq_solved", seed=seed, offset=seed - now, msgs=len(seqs))
                    break
            if not session.rng_solved:
                return None
            return session.last_seq
        state, seq = next_seq(session.rng_state, session.seq_prev.get(ext_id, 0), uid)
        session.rng_state = state
        session.seq_prev[ext_id] = seq
        session.last_seq = seq
        return seq

    def room_seq(self) -> int:
        self.room_counter += 1
        return self.room_counter

    def login_user(self, name: str) -> Player:
        if name not in self.users:
            p = Player(100000 + len(self.users) + 1, name)
            self.users[name] = p
        # always re-read the save on a new connection so an outfit changed
        # through the H5 API (or another tab) is not masked by the in-memory
        # player object left over from the previous session
        self.load_player_state(self.users[name])
        self.refresh_pets(self.users[name])
        set_battle_state(False, name)
        return self.users[name]

    # -- persistence (pets, formation, task, ranked ladder) ----------
    def load_player_state(self, p: Player) -> None:
        try:
            raw = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        data = raw.get(p.name)
        if not isinstance(data, dict):
            return
        pets = data.get("pets")
        if isinstance(pets, list) and pets:
            p.pets = [dict(x) for x in pets if isinstance(x, dict)]
            p.pets_granted = True
        p.formation = [int(i) for i in data.get("formation") or [] if int(i) > 0][:4]
        p.formation_name = str(data.get("formation_name") or "阵型1")
        p.formations = {}
        saved_formations = data.get("formations")
        if isinstance(saved_formations, dict):
            for key, value in saved_formations.items():
                try:
                    fi = int(key)
                except (TypeError, ValueError):
                    continue
                if isinstance(value, dict):
                    p.formations[fi] = {
                        "name": str(value.get("name") or f"阵型{fi + 1}"),
                        "ps": str(value.get("ps") or ""),
                        "fbt": int(value.get("fbt") or 0),
                    }
        if p.formations:
            try:
                wanted = int(data.get("formation_id") or 0)
            except (TypeError, ValueError):
                wanted = 0
            p.formation_id = wanted if wanted in p.formations else min(p.formations)
            active = p.formations[p.formation_id]
            pets = self._slots_pets(active.get("ps"))
            if pets:
                p.formation = pets
            p.formation_name = str(active.get("name") or p.formation_name)
        else:
            # migrate the old single-formation save to slot 0
            p.formation_id = 0
            slots = self._formation_slots(p.formation)
            if any(int(x) > 0 for x in slots):
                p.formations[0] = {"name": p.formation_name,
                                   "ps": "#".join(slots), "fbt": 0}
        p.task_step = int(data.get("task_step") or p.task_step)
        p.task_state = int(data.get("task_state") or p.task_state)
        clothes = data.get("clothes")
        if isinstance(clothes, list) and clothes:
            p.clothes = [int(x) for x in clothes if str(x).isdigit()]
        try:
            p.head_aid = int(data.get("head_aid") or 0)
        except (TypeError, ValueError):
            p.head_aid = 0
        try:
            p.follow_pet_id = int(data.get("follow_pet_id") or 0)
        except (TypeError, ValueError):
            p.follow_pet_id = 0
        try:
            p.online_since = int(data.get("online_since") or p.online_since)
        except (TypeError, ValueError):
            pass
        dn = data.get("display_name")
        if isinstance(dn, str) and dn.strip():
            p.display_name = dn.strip()[:12]
        try:
            p.gold = int(data.get("gold") if data.get("gold") is not None else p.gold)
        except (TypeError, ValueError):
            pass
        claimed = data.get("online_claimed")
        if isinstance(claimed, list):
            p.online_claimed = [int(x) for x in claimed if str(x).isdigit()]
        saved_ko = data.get("ko")
        if isinstance(saved_ko, dict):
            p.ko = {int(k): int(v) for k, v in saved_ko.items()
                    if str(k).lstrip("-").isdigit()}
        saved_fyao = data.get("fengyao")
        if isinstance(saved_fyao, dict):
            p.fengyao = {int(k): int(v) for k, v in saved_fyao.items()
                         if str(k).lstrip("-").isdigit()}
        saved_favor = data.get("favor")
        if isinstance(saved_favor, dict):
            p.favor = {int(k): int(v) for k, v in saved_favor.items()
                       if str(k).lstrip("-").isdigit()}
        saved_souls = data.get("souls")
        if isinstance(saved_souls, list) and saved_souls:
            p.souls = [dict(x) for x in saved_souls if isinstance(x, dict)]
        saved_items = data.get("items")
        if isinstance(saved_items, dict):
            try:
                p.items = {int(k): int(v) for k, v in saved_items.items()
                           if int(v) > 0}
            except (TypeError, ValueError):
                pass
        try:
            ov = json.loads(Path("D:/bdlrev/data/outfit_override.json")
                            .read_text(encoding="utf-8"))
        except (OSError, ValueError):
            ov = {}
        forced = ov.get(p.name)
        if isinstance(forced, list) and forced:
            p.clothes = [int(x) for x in forced]
        try:
            av = json.loads(AVATAR_OVERRIDE_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            av = {}
        forced_aid = av.get(p.name)
        if isinstance(forced_aid, int):
            p.head_aid = forced_aid
        for key, state in (data.get("hl") or {}).items():
            try:
                pid = int(key)
            except (TypeError, ValueError):
                continue
            if pid in p.hl and isinstance(state, dict):
                p.hl[pid].update(state)
        log("state_load", user=p.name, pets=len(p.pets),
            formation=p.formation, task=p.task_step,
            layer=p.hl[highladder.PVP_1V1]["l"])

    def save_player_state(self, p: Player) -> None:
        try:
            raw = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        # the H5 outfit switch writes outfit_override.json; another stale
        # session may still hold the old clothes in memory and save them back
        # on disconnect, so the override always wins here
        clothes = list(p.clothes)
        try:
            ov = json.loads(Path("D:/bdlrev/data/outfit_override.json")
                            .read_text(encoding="utf-8"))
            forced = ov.get(p.name)
            if isinstance(forced, list) and forced:
                clothes = [int(x) for x in forced]
                p.clothes = list(clothes)
        except (OSError, ValueError):
            pass
        head_aid = p.head_aid
        try:
            av = json.loads(AVATAR_OVERRIDE_PATH.read_text(encoding="utf-8"))
            forced_aid = av.get(p.name)
            if isinstance(forced_aid, int):
                head_aid = forced_aid
                p.head_aid = forced_aid
        except (OSError, ValueError):
            pass
        raw[p.name] = {
            "pets": p.pets,
            "formation": list(p.formation),
            "formation_id": p.formation_id,
            "formation_name": p.formation_name,
            "formations": {str(fi): dict(fm) for fi, fm in p.formations.items()},
            "task_step": p.task_step,
            "task_state": p.task_state,
            "clothes": clothes,
            "head_aid": head_aid,
            "follow_pet_id": p.follow_pet_id,
            "items": {str(k): int(v) for k, v in p.items.items() if int(v) > 0},
            "souls": list(p.souls),
            "favor": {str(k): int(v) for k, v in p.favor.items()},
            "fengyao": {str(k): int(v) for k, v in p.fengyao.items()},
            "ko": {str(k): int(v) for k, v in p.ko.items()},
            "gold": int(p.gold),
            "display_name": p.display_name or p.name,
            "online_since": int(p.online_since),
            "online_claimed": list(p.online_claimed),
            "hl": {str(k): v for k, v in p.hl.items()},
        }
        try:
            STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
            STATE_PATH.write_text(json.dumps(raw, ensure_ascii=False, indent=1),
                                  encoding="utf-8")
        except OSError as exc:
            log("state_save_fail", user=p.name, error=str(exc))

    def _register(self) -> None:
        h = self.handlers
        h["getCurrentTime"] = self.h_time
        h["getStartInfo"] = self.h_start_info
        h["2_11"] = self.h_generic
        h["3_0"] = self.h_generic
        h["getOnlineState"] = self.h_generic
        h["getState"] = self.h_generic
        h["12_3"] = self.h_user_display
        h["5_2_1"] = self.h_player_info
        h["11_7"] = self.h_house_level
        h["13_1"] = self.h_one_off
        h["15_1"] = self.h_anti_addiction
        h["15_2"] = self.h_anti_shift
        h["3_0"] = self.h_tasks
        h["3_1"] = self.h_open_starter
        h["3_2"] = self.h_run_step
        h["3_3"] = self.h_give_up_task
        h["3_6"] = self.h_open_starters
        h["3_7"] = self.h_task_client_data
        h["3_8"] = self.h_run_step
        h["creatJoinRoom"] = self.h_create_join_room
        h["2_11"] = self.h_materials
        h["2_0_3"] = self.h_wear_clothes
        h["5_2_1"] = self.h_player_sex
        h["12_1"] = self.h_user_card_self
        h["12_2"] = self.h_user_card
        h["12_3"] = self.h_user_display_stats
        h["5_3_1"] = self.h_pet_infos
        h["16_1"] = self.h_online_info
        h["16_2"] = self.h_online_gift
        h["5_3_104"] = self.h_pet_level_info
        h["5_3_105"] = self.h_pet_level_up
        h["5_3_150"] = self.h_talent_alloc
        h["5_3_151"] = self.h_soul_list
        h["5_3_152"] = self.h_soul_equip
        h["5_3_153"] = self.h_soul_unequip
        h["5_3_154"] = self.h_soul_hunt
        h["5_3_155"] = self.h_soul_swap
        h["5_3_156"] = self.h_soul_gacha
        h["5_3_157"] = self.h_fengyao
        h["5_3_158"] = self.h_fengyao_info
        h["5_3_8"] = self.h_pet_follow
        h["5_3_9"] = self.h_lock_pet
        h["5_3_4"] = self.h_move_pet
        h["5_3_3"] = self.h_pets_by_ids
        h["5_3_11"] = self.h_view_pet
        h["5_3_114"] = self.h_sup_pets
        h["5_3_121"] = self.h_rename_pet
        h["5_3_10"] = self.h_recycle_pet
        h["5_4_1"] = self.h_package_ack
        h["5_4_2"] = self.h_package_info
        h["5_4_3"] = self.h_package_ack
        h["5_4_4"] = self.h_package_ack
        h["5_11_1"] = self.h_extra_package
        h["5_1_0"] = self.h_formations
        h["5_1_1"] = self.h_change_formation
        h["5_1_2"] = self.h_change_formation_id
        h["14_1"] = self.h_pokedex
        h["10_1"] = self.h_message_info
        h["12_4"] = self.h_head_change
        h["12_5"] = self.h_head_info
        h["12_6"] = self.h_head_ids
        h["1025_A"] = self.h_building_info
        h["28_1"] = self.h_vip_info
        h["28_2"] = self.h_vip_record
        h["28_2_0"] = self.h_vip_gift_info
        h["28_2_1"] = self.h_vip_claim
        h["28_2_2"] = self.h_vip_claim
        h["28_3_0"] = self.h_pay_extension
        h["1025_1010"] = self.h_family_buildings
        h["5_20_0"] = self.h_msgbox
        h["9_3"] = self.h_buddy_list
        h["7_1_4"] = self.h_arena_challenge
        h["1023_2"] = self.h_battle_action
        h["1023_5"] = self.h_battle_end
        h["1023_438"] = self.h_battle_auto
        h["5_6_0"] = self.h_search_info
        h["5_6_1"] = self.h_search_monster
        h["5_6_2"] = self.h_search_fight
        h["1008_20160708_ckf_0"] = self.h_child_info
        h["1008_20160708_ckf_1"] = self.h_child_fight
        h["1008_20160708_ckf_2"] = self.h_child_fight
        h["20_1"] = self.h_survey_stat
        h["20_2"] = self.h_survey_env
        h["7_0_0"] = self.h_hl_info
        h["7_0_1"] = self.h_hl_detail
        h["7_0_2"] = self.h_hl_match
        h["7_0_3"] = self.h_hl_cancel
        h["7_0_101"] = self.h_hl_rank
        h["7_0_102"] = self.h_hl_period_bonus
        h["7_0_103"] = self.h_hl_exchange_info
        h["7_0_104"] = self.h_hl_exchange_prize

    async def dispatch_ext(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        handler = self.handlers.get(cmd)
        if handler is None:
            if cmd.startswith("1008_"):
                # Activity extensions (anti-addiction ping, monster road, ...)
                # are fire-and-forget probes at login; ack them explicitly so
                # they do not show up as unhandled stalls.
                log("activity_ack", ext=ext_id, cmd=cmd,
                    params={k: v for k, v in params.items() if k != ":ext_seq;"})
                await s.reply(cmd)
                return
            log("cmd_unhandled", ext=ext_id, cmd=cmd, params=params)
            await s.reply(cmd)
            return
        await handler(s, ext_id, cmd, params)

    # -- battle (server-authoritative 1023) --------------------------
    async def push_battle(self, s: Session, enemy_race: int | None = None,
                          enemy_name: str = "野生妖怪") -> None:
        """Wild battle: the player's formation vs 1-3 wild pets of a near level.

        The replay is driven by the server exactly like arena, and on a win the
        surviving lineup gains exp (see award_wild_exp) which is pushed back
        with 5_3_0 so the 等级 tab / level-up panels stay in sync.
        """
        p = s.player
        if p is None:
            return
        self.ensure_pets(p)
        by_id = {pet["id"]: pet for pet in p.pets}
        mine = [by_id[pid] for pid in p.formation if pid in by_id][:4]
        if not mine:
            mine = p.pets[:4]
        if not mine:
            return
        scene = (p.room_name or "School").strip()
        if enemy_race is None:
            row = searchmon.pick_for_scene(scene, "A", random)
            if row is None:
                log("wild_no_table", scene=scene)
                await s.chat(f"这个场景（{scene}）没有野怪配置")
                return
            enemy_race = int(row["race"])
            enemy_name = str(row.get("name") or enemy_name)
        log("wild_pick", scene=scene, race=enemy_race, name=enemy_name)
        lvl = max(1, int(sum(int(x.get("L") or 1) for x in mine) / len(mine)))
        count = random.choice((1, 1, 2, 3))
        enemies = []
        for i in range(count):
            elvl = max(1, min(petlevel.MAX_LEVEL, lvl + random.randint(-2, 1)))
            enemies.append(self.make_pet(9000 + i, enemy_race, 0, 2,
                                         level=elvl, practice_level=0,
                                         with_souls=False))
        br = arena.build_start(mine, enemies, p.uid, p.name)
        rounds = arena.build_rounds(mine, enemies, p.uid)
        won = bool(rounds and rounds[-1].get("be") and rounds[-1].get("paw"))
        set_battle_state(True, p.name)
        await s.reply("1023_11", br=br, **{"_@baok": "DEFAULT"})
        log("battle_push", user=p.name, enemy_race=enemy_race,
            enemies=[(e["ri"], e["L"]) for e in enemies], mine=len(mine))
        s.arena_sent = True     # h_battle_end must not push its own round
        bar = None
        if won:
            bar = await self.build_wild_result(s, mine, enemies)
        await asyncio.sleep(6.0)
        await self._send_arena_rounds(s, rounds, baok="DEFAULT", bar=bar)
        if won:
            if random.random() < 0.35:
                soul = self.hunt_soul(p)
                await s.chat(f"猎取到 {souls.label(soul['di'], soul['lv'])}")
        else:
            log("battle_lost", user=p.name)
        s.arena_sent = False
        set_battle_state(False, p.name)

    async def build_wild_result(self, s: Session, mine: list[dict],
                                enemies: list[dict]) -> dict | None:
        """Original-protocol settlement: exp rows + favor gain + no drops.

        The client's BattleBalance parses bar.exp / bar.gp / bar.dm; all three
        keys must exist even when empty.  Favor is persisted per race (0-100);
        the 2_0 t=121 update makes the result card show the post-battle value.
        """
        p = s.player
        if p is None:
            return None
        base = sum(20 + 8 * int(e.get("L") or 1) for e in enemies)
        entries = []
        changed = []
        for pet in mine:
            level = int(pet.get("L") or 1)
            old_exp = int(pet.get("ole") or 0)
            gain = max(10, int(round(base * (0.6 + 0.4 * level
                                             / petlevel.MAX_LEVEL))))
            new_level, new_exp, used = petlevel.apply_exp(level, old_exp, gain)
            if new_level != level or new_exp != old_exp:
                petlevel.write_panel(pet, new_level, new_exp)
                changed.append(pet)
            race = int(pet.get("ri") or 0)
            entries.append({
                "pi": int(pet.get("id") or 0),
                "u": int(p.uid),
                "unn": str(p.name),
                "ri": race,
                "nn": str(pet.get("nn")
                          or arena.PET_RACES.get(race, {}).get("Name") or ""),
                "dlv": new_level,
                "slv": level,
                "be": used,
                "ee": 0,
                "lvce": new_exp,
                "lvupe": petlevel.need(new_level),
            })
        if changed:
            self.save_player_state(p)
            await s.reply("5_3_0", pts=[self.pet_update(x) for x in changed])
        race = int(enemies[0].get("ri") or 0) if enemies else 0
        gain = 20
        cur = int(p.favor.get(race, 0))
        new_favor = min(100, cur + gain)
        p.favor[race] = new_favor
        await s.reply("2_0", t=121, c=0, l=[{"i": race, "n": gain}])
        if race and new_favor >= 100:
            # 好感度集满：获得一只（允许重复同名），然后清零重新累计
            new_id = max((int(x.get("id") or 0) for x in p.pets), default=0) + 1
            p.pets.append(self.make_pet(new_id, race, 0, p.uid, level=1,
                                        practice_level=0, with_souls=False))
            p.favor[race] = 0
            log("favor_pet", user=p.name, race=race, pet_id=new_id)
            asyncio.create_task(self._favor_reset_later(s, race, 100))
        self.save_player_state(p)
        pls = "#".join(str(int(x.get("ri") or 0)) for x in mine)
        return {
            "exp": [{"vip": False, "edl": entries}],
            "gp": [{"ui": int(p.uid), "m": "121:%d:%d" % (race, gain),
                    "cs": 0, "t": 0, "pls": pls}],
            "dm": [],
        }

    async def _favor_reset_later(self, s: Session, race: int,
                                 amount: int = 100) -> None:
        """Let the result card show 100/100 first, then clear the client value."""
        await asyncio.sleep(3.0)
        try:
            await s.reply("2_0", t=121, c=0, l=[{"i": race, "n": -amount}])
        except Exception:
            pass

    async def h_fengyao_info(self, s: Session, ext_id: int, cmd: str,
                             params: dict) -> None:
        """5_3_158 (custom) 封妖塔进度: {floorId: stars}."""
        p = s.player
        if p is None:
            await s.reply(cmd, r=0)
            return
        await s.reply(cmd, r=1,
                      cleared={str(k): int(v) for k, v in p.fengyao.items()})

    async def h_fengyao(self, s: Session, ext_id: int, cmd: str,
                        params: dict) -> None:
        """5_3_157 (custom) start one tower floor (client service entry)."""
        p = s.player
        if p is None:
            await s.reply(cmd, r=0)
            return
        try:
            floor = int(params.get("f") or 1)
        except (TypeError, ValueError):
            floor = 1
        log("fengyao_cmd", user=p.name, floor=floor)
        await s.reply(cmd, r=1)
        asyncio.create_task(self.push_fengyao(s, floor))

    async def push_ko(self, s: Session, ko_id: int) -> None:
        """MonsterKO boss challenge (web console / custom command)."""
        p = s.player
        cfg = KO_BOSSES.get(int(ko_id))
        if p is None:
            return
        if cfg is None:
            await s.chat(f"没有这个挑战：{ko_id}")
            return
        self.ensure_pets(p)
        by_id = {pet["id"]: pet for pet in p.pets}
        mine = [by_id[pid] for pid in p.formation if pid in by_id][:4]
        if not mine:
            mine = p.pets[:4]
        race = int(cfg.get("race") or 0)
        if not mine or not race:
            await s.chat("挑战数据缺失")
            return
        level = max(20, min(petlevel.MAX_LEVEL, int(cfg["power"]) // 300))
        boss = self.make_pet(9000, race, 0, 2, level=level,
                             practice_level=0, with_souls=False)
        br = arena.build_start(mine, [boss], p.uid, p.name, bg="Arena")
        rounds = arena.build_rounds(mine, [boss], p.uid)
        won = bool(rounds and rounds[-1].get("be") and rounds[-1].get("paw"))
        set_battle_state(True, p.name)
        await s.reply("1023_11", br=br, **{"_@baok": "DEFAULT"})
        log("ko_push", user=p.name, ko=int(ko_id), name=cfg["name"],
            race=race, level=level)
        s.arena_sent = True
        bar = None
        if won:
            bar = await self.build_wild_result(s, mine, [boss])
        await asyncio.sleep(6.0)
        await self._send_arena_rounds(s, rounds, baok="DEFAULT", bar=bar)
        if won:
            p.ko[int(ko_id)] = 1
            self.save_player_state(p)
            log("ko_clear", user=p.name, ko=int(ko_id))
            await s.chat(f"通关挑战：{cfg['name']}")
        else:
            log("ko_fail", user=p.name, ko=int(ko_id))
        s.arena_sent = False
        set_battle_state(False, p.name)

    async def push_fengyao(self, s: Session, floor_id: int = 1) -> None:
        """封妖塔: challenge one floor with the tower boss.

        The client's FengYaoTaService module is absent from the dump, so this
        is the provisional entry (chat /fengyao, or BDL_AUTO_FENGYAO for a
        test).  Boss race is the full bossId (tower bosses are dedicated pet
        rows such as 40089 "门神", not regular race 89); level follows
        powerRecommend.
        """
        p = s.player
        cfg = TOWER_FLOORS.get(int(floor_id))
        if p is None:
            return
        if cfg is None:
            await s.chat(f"封妖塔没有第 {floor_id} 层")
            return
        self.ensure_pets(p)
        by_id = {pet["id"]: pet for pet in p.pets}
        mine = [by_id[pid] for pid in p.formation if pid in by_id][:4]
        if not mine:
            mine = p.pets[:4]
        if not mine:
            return
        race = int(cfg["boss_id"])
        level = max(20, min(petlevel.MAX_LEVEL, int(cfg["power"]) // 300))
        boss = self.make_pet(9000, race, 0, 2, level=level,
                             practice_level=0, with_souls=False)
        # Tower bosses are one monster against a four-pet team; the raw pet
        # row (e.g. 门神 base 3424 HP) leaves them far too easy.  Scale by
        # star so 1★ is a real fight and 5★ can threaten a maxed team.
        star = max(1, min(5, int(cfg.get("star") or 1)))
        boss["hp"] = boss["H"] = boss["chp"] = max(
            1, int(boss["hp"] * (4 + star)))
        boss["atk"] = boss["A"] = max(1, int(boss["atk"] * (1.35 + 0.18 * star)))
        boss["def"] = boss["D"] = max(1, int(boss["def"] * 1.4))
        boss["TP"] = petelements.pet_power(
            boss["hp"], boss["atk"], boss["def"], boss["spd"])
        br = arena.build_start(mine, [boss], p.uid, p.name, bg="Arena")
        rounds = arena.build_rounds(mine, [boss], p.uid)
        won = bool(rounds and rounds[-1].get("be") and rounds[-1].get("paw"))
        set_battle_state(True, p.name)
        await s.reply("1023_11", br=br, **{"_@baok": "DEFAULT"})
        log("fengyao_push", user=p.name, floor=int(floor_id), race=race,
            level=level, boss=cfg["name"])
        s.arena_sent = True
        bar = None
        if won:
            # reuse the original exp settlement panel (the self-drawn win
            # panel's symbol class does not load, so a bar keeps DEFAULT on
            # the verified gainexp asset)
            bar = await self.build_wild_result(s, mine, [boss])
        await asyncio.sleep(6.0)
        await self._send_arena_rounds(s, rounds, baok="DEFAULT", bar=bar)
        if won:
            p.fengyao[int(floor_id)] = int(cfg["star"])
            self.save_player_state(p)
            log("fengyao_clear", user=p.name, floor=int(floor_id))
            await s.chat(f"封妖塔第 {floor_id} 层通关：{cfg['name']}")
        else:
            log("fengyao_fail", user=p.name, floor=int(floor_id))
            await s.chat(f"封妖塔第 {floor_id} 层挑战失败")
        s.arena_sent = False
        set_battle_state(False, p.name)

    async def _auto_fengyao(self, s: Session, delay: float = 15.0) -> None:
        """Debug only: challenge tower floor 1 after login."""
        await asyncio.sleep(delay)
        if s.player is None or s.manual is not None or s.hl_battle is not None:
            return
        await self.push_fengyao(s, 1)

    async def award_wild_exp(self, s: Session, mine: list[dict],
                             enemies: list[dict]) -> None:
        """Win reward: every lineup pet gains wild_exp for its own level."""
        p = s.player
        if p is None:
            return
        base = sum(20 + 8 * int(e.get("L") or 1) for e in enemies)
        changed = []
        for pet in mine:
            level = int(pet.get("L") or 1)
            gain = max(10, int(round(base * (0.6 + 0.4 * level / petlevel.MAX_LEVEL))))
            new_level, new_exp, used = petlevel.apply_exp(level, int(pet.get("ole") or 0), gain)
            if new_level == level and new_exp == int(pet.get("ole") or 0):
                continue
            petlevel.write_panel(pet, new_level, new_exp)
            changed.append(pet)
            log("pet_exp", user=p.name, pet=pet.get("id"), gain=used,
                level=f"{level}->{new_level}")
        if not changed:
            return
        self.save_player_state(p)
        await s.reply("5_3_0", pts=[self.pet_update(x) for x in changed])

    async def start_arena_from_player(self, s: Session) -> None:
        p = s.player
        if p is None:
            return
        self.ensure_pets(p)
        by_id = {pet["id"]: pet for pet in p.pets}
        mine = [by_id[pid] for pid in p.formation if pid in by_id][:4]
        if len(mine) < 4:
            mine = p.pets[:4]
        enemy = random.sample(p.pets, min(4, len(p.pets)))
        await self.start_arena(s, mine, enemy)

    async def start_arena(self, s: Session, mine: list[dict],
                          enemy: list[dict]) -> None:
        p = s.player
        if p is None:
            return
        s.hl_battle = None
        s.manual = None
        br = arena.build_start(mine, enemy, p.uid, p.name)
        s.arena_rounds = arena.build_rounds(mine, enemy, p.uid)
        s.arena_sent = False
        set_battle_state(True, p.name)
        await s.reply("1023_11", br=br, **{"_@baok": "PVE_TEST"})
        # replay mode: the client never sends 1023_2, the server drives it
        asyncio.create_task(self._arena_rounds_later(s, 8.0))
        log("arena_push", user=p.name, mine=[x.get("rn") for x in mine],
            enemy=[x.get("rn") for x in enemy])

    async def _arena_play(self, s: Session) -> None:
        await asyncio.sleep(4)
        if s.arena_rounds and not s.arena_sent:
            s.arena_sent = True
            await self._send_arena_rounds(s, s.arena_rounds)
            s.arena_rounds = None

    async def _send_arena_rounds(self, s: Session, rounds: list[dict],
                                 baok: str = "PVE_TEST",
                                 bar: dict | None = None) -> None:
        for i, ar in enumerate(rounds):
            extra = {"_@baok": baok}
            if bar is not None and i == len(rounds) - 1:
                # the client reads params.bar in onGetActionData before the
                # final action is processed, then parses it for the result
                extra["bar"] = bar
            await s.reply("1023_12", ar=ar, **extra)
            await asyncio.sleep(1.4)

    async def _arena_rounds_later(self, s: Session, delay: float) -> None:
        """Drive the replay even if the client never sends 1023_2 INITED."""
        try:
            await asyncio.sleep(delay)
            if s.arena_sent or not s.arena_rounds:
                return
            s.arena_sent = True
            rounds = s.arena_rounds
            s.arena_rounds = None
            baok = "HIGH_LADDER" if s.hl_battle is not None else "PVE_TEST"
            await self._send_arena_rounds(s, rounds, baok)
            log("arena_push", via="proactive", rounds=len(rounds), baok=baok)
        except asyncio.CancelledError:
            raise
        except Exception:
            log("arena_push_error", trace=traceback.format_exc())

    # -- SearchMon scan (PJZExtension 5_6_x) ------------------------
    async def h_search_info(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        # pl: 0 E, 1 D, 2 C, 3 B, 4 A, 5 S.  D config contains the School domains.
        await s.reply(cmd, pl=4, sg=["S", "A", "B", "C", "D", "E"],
                      emid=0, se=[], edc={})

    async def h_search_monster(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        try:
            domain = int(params.get("mid", 14))
        except (TypeError, ValueError):
            domain = 14
        scene = (s.player.room_name if s.player else "") or "School"
        row = searchmon.pick_for_domain(scene, domain, "A", random)
        if row is None:
            race = 72
            fight = 4
            name = "野生妖怪"
        else:
            race = int(row["race"])
            fight = int(row.get("fight") or 0)
            name = str(row.get("name") or "野生妖怪")
        s.search_race = race
        s.search_fight = fight
        s.search_name = name
        log("search_scan", scene=scene, domain=domain, race=race, fight=fight)
        await s.reply(cmd, r=1, id=race, pl=1, cb=False, fi=fight)

    async def h_search_fight(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        log("search_fight", params={k: v for k, v in params.items() if k != ":ext_seq;"},
            race=s.search_race)
        await s.reply(cmd, r=1)
        await self.push_battle(s, enemy_race=s.search_race, enemy_name=s.search_name)

    async def h_battle_action(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        try:
            at = int(params.get("at"))
        except (TypeError, ValueError):
            at = None
        log("battle_action", at=at,
            params={k: v for k, v in params.items() if k != ":ext_seq;"})
        await s.reply(cmd, r=1)
        if at in (12, 1) and s.manual is not None:
            await self._manual_pick(s, params)
            return
        if at in (battle.INITED, None) and s.manual is not None:
            await self._manual_begin(s)
            return
        if at in (battle.INITED, None):
            if s.arena_rounds and not s.arena_sent:
                s.arena_sent = True
                rounds = s.arena_rounds
                s.arena_rounds = None
                baok = "HIGH_LADDER" if s.hl_battle is not None else "PVE_TEST"
                asyncio.create_task(self._send_arena_rounds(s, rounds, baok))
                return
            if s.hl_battle is not None:
                return
            if s.arena_sent:
                # wild battle: push_battle already owns the 1023_12 stream;
                # a second FinishedInit here re-inits the client mid-battle
                return
            await asyncio.sleep(0.8)
            await s.reply("1023_12", ar=battle.build_finished_init(),
                          **{"_@baok": "DEFAULT"})

    async def h_battle_end(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        # the client sends 1023_5 once per actor while it is still replaying
        # the manual round pushes, so it is NOT a "battle is over" signal
        if s.manual is None and s.hl_battle is None:
            set_battle_state(False, s.player.name if s.player else None)
        log("battle_end", params={k: v for k, v in params.items() if k != ":ext_seq;"})
        await s.reply(cmd, r=1)
        if s.manual is not None:
            await self._manual_end_action(s, params)
            return
        if s.hl_battle is not None:
            return                      # ranked battle: 7_0_B carries the result
        if s.arena_sent or s.arena_rounds:
            return
        if not s.battle_round_sent:
            s.battle_round_sent = True
            await asyncio.sleep(0.5)
            await s.reply("1023_12", ar=battle.build_round(),
                          **{"_@baok": "PVE_TEST"})
        if s.player and s.player.task_battle_step and os.environ.get("BDL_AUTO_ADVANCE") == "1":
            step = s.player.task_battle_step
            asyncio.create_task(self._after_task_battle(s, step))

    async def h_battle_auto(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        await s.reply(cmd, r=1)

    async def h_time(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        await s.reply(cmd, t=int(time.time() * 1000))

    async def h_start_info(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        await s.reply(
            cmd,
            vfl=False,
            uid=s.player.uid if s.player else 0,
            nm=s.player.name if s.player else "",
            svr=1,
            t=int(time.time() * 1000),
        )

    async def h_user_display(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        p = s.player
        await s.reply(cmd, fts=100, emp=self.formation_power(p),
                      tp=self.total_power(p))

    async def h_player_info(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        await s.reply(cmd, sex=1)

    async def h_house_level(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        await s.reply(cmd, hlv=1)

    async def h_one_off(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        await s.reply(cmd, timeless=amf3.ByteArray(bytes(64)), weekly=amf3.ByteArray(bytes(64)))

    async def h_anti_addiction(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """15_1 anti-addiction login.

        The original service hands out a 300-minute daily allowance and the
        client flips isVeryTiredWithTips() once it reaches zero, blocking
        challenges/interactions.  This is a private server, so grant a very
        large allowance; the client timer will never reach the fatigue
        thresholds and no feature is gated.
        """
        await s.reply(cmd, time=999999, day=1, ih=False, ot=0,
                      t=int(time.time() * 1000))

    async def h_anti_shift(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """15_2 cmdAntiShiftGear: the client re-syncs DateUtil from params.t."""
        await s.reply(cmd, t=int(time.time() * 1000))

    async def h_tasks(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """cmdLoadUserTasks: task 100 is doing from the first login.

        The client's Task100 scene ext expects the task to exist when the
        School scene initialises (it registers the NPC talk XML there), so we
        hand it out in `tl`; all further progress is driven by the client's
        own cutscenes/battles via cmdRunTaskStep.
        """
        if s.player is None:
            await s.reply(cmd, tl=[])
            return
        p = s.player
        if p.task_state in (1, 4):
            p.task_state, p.task_step = 2, 1
        if p.task_step == 6:
            # 100_6's sceneinit action loads task100_comic4/task100_matchmv,
            # which are absent from the dump; the patched SWF drops the
            # action, so jump to 100_7 where the client has no scene hook.
            p.task_step = 7
            log("task_skip_assetless", user=p.name, step=7)
        await s.reply(cmd, tl=[p.task_obj()])

    async def h_open_starters(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        if s.player is None:
            await s.reply(cmd)
            return
        p = s.player
        tids = str(params.get("tids", ""))
        added = False
        if str(TASK_ID) in tids.split(",") and p.task_state in (1, 4):
            p.task_state, p.task_step = 2, 1
            added = True
        await s.reply(cmd)
        if added:
            await s.push_task_change(1)
            await s.chat("接取任务：第三版主线")

    async def h_open_starter(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        if s.player is None:
            await s.reply(cmd)
            return
        p = s.player
        try:
            tid = int(params.get("tid"))
        except (TypeError, ValueError):
            tid = -1
        added = False
        if tid == TASK_ID and p.task_state in (1, 4):
            p.task_state, p.task_step = 2, 1
            added = True
        await s.reply(cmd)
        if added:
            await s.push_task_change(1)
            await s.chat("接取任务：第三版主线")

    async def h_run_step(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """cmdRunTaskStep: the client finished the current step."""
        p = s.player
        if p is None:
            await s.reply(cmd)
            return
        tsk = str(params.get("tsk", ""))
        await s.reply(cmd)
        if not tsk.startswith(f"{TASK_ID}_"):
            return
        try:
            step = int(tsk.split("_", 1)[1])
        except (IndexError, ValueError):
            return
        if p.task_state == 2 and step == p.task_step:
            await self.advance_task(s, step)

    async def h_give_up_task(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        await s.reply(cmd)

    async def h_task_client_data(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        await s.reply(cmd)

    async def h_create_join_room(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """UserExtension creatJoinRoom: solo FB room for loadFB()."""
        room = str(params.get("r", ""))
        log("create_join_room", room=room)
        await s.reply(cmd, res=True)
        await s.join_room(room)

    # -- newbie guide ------------------------------------------------
    async def advance_task(self, s: Session, step: int) -> None:
        """Move task 100 from `step` to the next one."""
        p = s.player
        if p is None or p.task_step != step:
            return
        if p.task_battle_step and p.task_battle_step == step:
            return
        if step >= TASK_STEPS:
            p.task_state = 3
            await s.push_task_change(3)
            await self.grant_first_pet(s)
            return
        p.task_step = step + 1
        while p.task_step in SKIP_STEPS and p.task_step < TASK_STEPS:
            p.task_step += 1
        # Task100Initialler calls showTaskBouns(<completed step>) on the new
        # step's update; the amount service looks the reward up by change set
        # id -(task*100 + step), so push it before the 3_4 update.
        await self.push_task_bonus(s, p.task_step - 1)
        await s.push_task_change(2)
        if p.task_step in (3, 4, 5, 7):
            asyncio.create_task(self._story_fallback(s, p.task_step))

    async def _story_fallback(self, s: Session, step: int, delay: float = 28.0) -> None:
        """The patched Task100 talks have no guide panel; if the client never
        sends cmdRunTaskStep for this talk, move on so the story cannot stall."""
        try:
            await asyncio.sleep(delay)
            p = s.player
            if p and p.task_state == 2 and p.task_step == step:
                log("story_skip", user=p.name, step=step)
                await self.advance_task(s, step)
        except asyncio.CancelledError:
            raise
        except Exception:
            log("story_skip_error", trace=traceback.format_exc())
        text = TASK_STEP_TEXT.get(p.task_step)
        if text:
            await s.chat(text)
        battle = TASK_STEP_BATTLES.get(p.task_step)
        if battle and os.environ.get("BDL_NO_BATTLE") != "1":
            race, name = battle
            p.task_battle_step = p.task_step
            await asyncio.sleep(1.5)
            await self.push_battle(s, enemy_race=race, enemy_name=name)
        elif p.task_step >= TASK_STEPS:
            asyncio.create_task(self._finish_task_later(s, p.task_step))

    async def push_task_bonus(self, s: Session, completed_step: int) -> None:
        """Material push (2_0) backing TaskHelper.showTaskBouns."""
        cs = -(TASK_ID * 100 + completed_step)
        await s.reply("2_0", t=9, c=cs, l=[{"i": 1, "n": 500}], ga=0)

    async def _finish_task_later(self, s: Session, step: int) -> None:
        try:
            await asyncio.sleep(8)
            p = s.player
            if p is None or p.task_state != 2 or p.task_step != step:
                return
            p.task_state = 3
            await s.push_task_change(3)
            await self.grant_first_pet(s)
        except asyncio.CancelledError:
            raise
        except Exception:
            log("finish_task_error", trace=traceback.format_exc())

    async def _run_guide(self, s: Session) -> None:
        """Server-driven newbie walkthrough for the first login.

        The original School scene scripts call cmdRunTaskStep when the player
        reaches each objective; with the map scripts unavailable this keeps
        the mainline moving and narrates each objective in chat.
        """
        try:
            p = s.player
            for target, delay in ((2, 12), (3, 8), (4, 8), (5, 8)):
                await asyncio.sleep(delay)
                if s.player is not p or p is None or p.task_state != 2:
                    return
                if p.task_step != target - 1:
                    return
                await self.advance_task(s, p.task_step)
        except asyncio.CancelledError:
            raise
        except Exception:
            log("guide_error", trace=traceback.format_exc())

    async def _after_task_battle(self, s: Session, step: int) -> None:
        try:
            await asyncio.sleep(7)
            p = s.player
            if p is None or p.task_step != step or p.task_state != 2:
                return
            p.task_battle_step = 0
            await self.advance_task(s, step)
        except asyncio.CancelledError:
            raise
        except Exception:
            log("task_battle_error", trace=traceback.format_exc())

    async def grant_first_pet(self, s: Session) -> None:
        p = s.player
        if p is None:
            return
        pet = self.make_pet(2001, 1, 1, p.uid)
        p.pets.append(pet)
        await s.reply("5_3_0", pts=[pet])
        await s.chat("获得新妖怪：唐小妖！")


    async def h_wear_clothes(self, s: Session, ext_id: int, cmd: str,
                            params: dict) -> None:
        """cmdUpdateWearingClothes: wear/take-off ids, then answer success.

        This is the original MaterialExtension 2_0_3 flow used by the client's
        ClothesService; replying r=0 makes it rebuild the scene avatar from
        the new material set while keeping the change in the save file.
        """
        p = s.player
        if p is None:
            await s.reply(cmd, r=1)
            return

        def ids(key: str) -> list[int]:
            raw = params.get(key) or ""
            if isinstance(raw, float):
                raw = str(int(raw))
            return [int(x) for x in str(raw).split(",") if x.strip().isdigit()]

        wear = ids("cidw")
        take = ids("cidt")
        cur = set(p.clothes)
        cur.update(wear)
        cur.difference_update(take)
        p.clothes = sorted(cur)
        try:
            ov = json.loads(Path("D:/bdlrev/data/outfit_override.json")
                            .read_text(encoding="utf-8"))
            ov.pop(p.name, None)
            Path("D:/bdlrev/data/outfit_override.json").write_text(
                json.dumps(ov, ensure_ascii=False, indent=1), encoding="utf-8")
        except (OSError, ValueError):
            pass
        self.server.save_player_state(p)
        log("wear_clothes", user=p.name, wear=wear, take=take,
            clothes=p.clothes)
        await s.reply(cmd, r=0)
        label = next((o["label"] for o in OUTFITS.values()
                      if set(p.clothes) == set(o["clothes"])), "自定义")
        await s.chat("已换装：" + label)

    async def h_materials(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """cmdLoadAllUserMaterialData: object keyed by MaterialTypes, each an array."""
        # the client reloads materials whenever a scene finishes loading, so
        # this is a reliable "back in town" signal for the H5 overlay
        if s.manual is None and s.hl_battle is None:
            set_battle_state(False, s.player.name if s.player else None)
        keys = ("2", "3", "4", "7", "9", "10",
                "100", "101", "103", "109", "120", "121")
        data = {k: [] for k in keys}
        if s.player is not None and s.player.favor:
            data["121"] = [{"i": int(k), "n": int(v)}
                           for k, v in s.player.favor.items() if v]
        # CLOTHES (type 1): the scene avatar is assembled from these worn
        # materials, so an empty array leaves only the shadow walking around.
        clothes = s.player.clothes if s.player else list(STARTER_CLOTHES)
        log("materials_clothes", clothes=clothes)
        # Only the worn set is sent.  Sending the other wardrobe set with w=0
        # makes the client preload clothes it is not wearing and stalls the
        # first scene load; the wear handler adds ids on demand instead.
        data["1"] = [{"i": i, "w": 1, "gt": 0} for i in clothes]
        # 妖魂 (type 103): PetElementInfo wants id/di/lv/ce/ne/p, not i/n.
        # Send one row per define id: the client builds a loader and a flame
        # effect for every row, so all 500+ equipped copies would stall the bag.
        souls: dict[int, tuple[int, int]] = {}
        if s.player:
            for pet in s.player.pets:
                for part in str(pet.get("sg") or "").split("#"):
                    arr = part.split(":")
                    if len(arr) < 3:
                        continue
                    try:
                        di, lv = int(arr[1]), int(arr[2])
                        ce = int(arr[3]) if len(arr) > 3 and arr[3] else 0
                    except ValueError:
                        continue
                    if not petelements.level_info(di, lv):
                        continue
                    cur = souls.get(di)
                    if cur is None or lv > cur[0]:
                        souls[di] = (lv, ce)
        rows = []
        for di, (lv, ce) in sorted(souls.items()):
            nxt = petelements.level_info(di, lv + 1)
            rows.append({"id": di, "di": di, "lv": lv, "ce": ce,
                         "ne": int(nxt.get("exp") or 0) if nxt else 0, "p": 0})
        data["103"] = rows
        # ITEM (type 4): 经验饼干 etc.  The 等级 tab grid reads items whose
        # client Item.type == 4, so these show up as level-up food.
        if s.player:
            items = s.player.items or dict(STARTER_ITEMS)
            data["4"] = [{"i": int(i), "n": int(n)}
                         for i, n in sorted(items.items()) if int(n) > 0]
        # MONEY (type 2): 1 金币, 2 钻石
        if s.player:
            data["2"] = [{"i": 1, "n": int(s.player.gold)}]
        # SCORE (type 8): id 1 is 体力, n is the current amount
        data["8"] = [{"i": 1, "n": 80}]
        await s.reply(cmd, **data)

    # -- pet package (PJZExtension) ---------------------------------
    # Story pets first, then every race the stat tables know about.  The
    # formation panel lets the player pick any four of them and the ranked
    # battle uses that lineup.
    STORY_RACES = [1, 53, 162, 7, 28, 3, 2, 88]

    @staticmethod
    def _build_roster() -> list[int]:
        # Races that have a battle model (ss_b pkg) and a pet icon in the
        # dump, plus the story pets.  Everything else would show "loading"
        # placeholders in the formation list or blank fighters in battle.
        try:
            safe = {int(x) for x in json.loads(
                (Path("D:/bdlrev/data/roster_safe.json")).read_text(
                    encoding="utf-8"))}
        except (OSError, ValueError):
            safe = set()
        roster: list[int] = []
        for race in [1, 53, 162, 7, 28, 3, 2, 88] + sorted(safe):
            if race in roster:
                continue
            try:
                petstats.full_build(race)
            except Exception:
                continue
            roster.append(race)
        return roster

    ARENA_RACES = _build_roster.__func__()

    async def add_test_pet(self, s: Session, race_id: int = 1) -> None:
        """Chat `/newpet [race]`: a fresh L1 pet with no 妖魂/修炼, for testing
        the exp curve and the biscuit level-up panel."""
        p = s.player
        if p is None:
            return
        self.ensure_pets(p)
        nid = max((int(x.get("id") or 0) for x in p.pets), default=1000) + 1
        pet = self.make_pet(nid, race_id, 1, p.uid, level=1,
                            practice_level=0, with_souls=False)
        p.pets.append(pet)
        self.save_player_state(p)
        await s.reply("5_3_0", pts=[self.pet_update(pet)])
        await s.chat(f"获得 1 级测试妖怪：{pet['rn']}")
        log("add_test_pet", user=p.name, pet=nid, race=race_id)

    def chat_pet(self, p: Player) -> dict | None:
        """The pet the chat commands act on: follow pet, else first in lineup."""
        by_id = {int(x.get("id") or 0): x for x in p.pets}
        if p.follow_pet_id and int(p.follow_pet_id) in by_id:
            return by_id[int(p.follow_pet_id)]
        for pid in p.formation:
            if int(pid) in by_id:
                return by_id[int(pid)]
        return p.pets[0] if p.pets else None

    async def chat_talent(self, s: Session, ta: str) -> None:
        p = s.player
        pet = self.chat_pet(p) if p else None
        if pet is None:
            return
        try:
            vals = [int(x) for x in ta.split(":")]
        except ValueError:
            vals = []
        if len(vals) != 4 or any(v < 0 or v > TALENT_MAX for v in vals) \
                or sum(vals) != TALENT_TOTAL:
            await s.chat(f"用法：/talent 攻 防 血 速（各0-{TALENT_MAX}，合计{TALENT_TOTAL}）")
            return
        pet["ta"] = ":".join(str(v) for v in vals)
        petlevel.write_panel(pet, int(pet.get("L") or 1), int(pet.get("ole") or 0))
        self.save_player_state(p)
        await s.reply("5_3_0", pts=[self.pet_update(pet)])
        await s.chat(f"{pet['rn']} 天赋改为 {pet['ta']}，妖力 {pet['TP']}")

    async def chat_souls(self, s: Session) -> None:
        p = s.player
        pet = self.chat_pet(p) if p else None
        if p is None or pet is None:
            return
        eq = petlevel.parse_souls(pet.get("sg") or "")
        eq_txt = "、".join(f"[{i}]{petelements.ITEMS.get(di, {}).get('name', di)}"
                          f"L{lv}" for i, (di, lv) in enumerate(eq)) or "无"
        bag_txt = "、".join(f"#{x['sid']}={petelements.ITEMS.get(int(x['di']), {}).get('name', x['di'])}"
                           f"L{x['lv']}" for x in p.souls) or "空"
        await s.chat(f"{pet['rn']} 已装：{eq_txt} ｜ 背包：{bag_txt}")

    async def chat_soul_equip(self, s: Session, sid: int) -> None:
        p = s.player
        pet = self.chat_pet(p) if p else None
        if p is None or pet is None:
            return
        soul = next((x for x in p.souls if int(x.get("sid") or 0) == sid), None)
        if soul is None:
            await s.chat(f"背包里没有 #{sid} 妖魂")
            return
        slots = petlevel.parse_souls(pet.get("sg") or "")
        level = int(pet.get("L") or 1)
        if len(slots) >= SOUL_SLOTS or level < SOUL_SLOT_LEVELS[len(slots)]:
            await s.chat(f"装不上：需要 {SOUL_SLOT_LEVELS[len(slots)]} 级开下一格")
            return
        slots.append((int(soul["di"]), int(soul["lv"])))
        p.souls = [x for x in p.souls if x is not soul]
        self._write_souls(pet, slots)
        self.save_player_state(p)
        await s.reply("5_3_0", pts=[self.pet_update(pet)])
        await s.chat(f"{pet['rn']} 装上 {petelements.ITEMS.get(int(soul['di']), {}).get('name', soul['di'])}，妖力 {pet['TP']}")

    async def chat_soul_unequip(self, s: Session, idx: int) -> None:
        p = s.player
        pet = self.chat_pet(p) if p else None
        if p is None or pet is None:
            return
        slots = petlevel.parse_souls(pet.get("sg") or "")
        if not (0 <= idx < len(slots)):
            await s.chat(f"没有第 {idx} 格妖魂")
            return
        di, lv = slots.pop(idx)
        sid = max((int(x.get("sid") or 0) for x in p.souls), default=100) + 1
        p.souls.append({"sid": sid, "di": di, "lv": lv})
        self._write_souls(pet, slots)
        self.save_player_state(p)
        await s.reply("5_3_0", pts=[self.pet_update(pet)])
        await s.chat(f"卸下 {petelements.ITEMS.get(di, {}).get('name', di)} → 背包 #{sid}，妖力 {pet['TP']}")

    @staticmethod
    def _int_param(params: dict, key: str) -> int:
        try:
            return int(params.get(key) or 0)
        except (TypeError, ValueError):
            return 0

    def _write_souls(self, pet: dict, slots) -> None:
        """Store equipped souls and recompute the panel in one go."""
        pet["sg"] = "#".join(f"{int(pet['id']) * 10 + i + 1}:{di}:{lv}:0"
                             for i, (di, lv) in enumerate(slots[:SOUL_SLOTS]))
        petlevel.write_panel(pet, int(pet.get("L") or 1),
                             int(pet.get("ole") or 0))

    def find_pet(self, p: Player | None, pet_id: int) -> dict | None:
        if p is None or not pet_id:
            return None
        return next((x for x in p.pets
                     if int(x.get("id") or 0) == int(pet_id)), None)

    def pet_update(self, pet: dict) -> dict:
        """The `pts` element for a 5_3_0 push (PetDetailInfo partial update)."""
        keys = ("id", "L", "ri", "pl", "nna", "ta", "plv", "TP", "chp", "H",
                "A", "D", "S", "RS", "HR", "BR", "DR", "CR", "ce", "nle",
                "ole", "eq", "ql", "sg", "sct", "ppp", "ws", "lkp", "bu", "dc")
        return {k: pet[k] for k in keys if k in pet}

    def ensure_pets(self, p: Player) -> None:
        if p.pets_granted:
            return
        p.pets_granted = True
        for i, race in enumerate(self.ARENA_RACES):
            p.pets.append(self.make_pet(1001 + i, race, 1, p.uid))
        # Keep a persisted formation; only seed one on a fresh account.
        valid = {pet["id"] for pet in p.pets}
        p.formation = [pid for pid in p.formation if pid in valid][:4]
        if not p.formation:
            p.formation = [pet["id"] for pet in p.pets[:4]]
        self.ensure_formations(p)

    async def h_move_pet(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """5_3_4 movePet {pis, ppi}: move a pet into another package.

        PetPackageClient.sendXtMsg keeps ProgressFullSprite open until the
        exact cmd comes back, so every petpackage request must be answered.
        """
        p = s.player
        try:
            pi = int(params.get("pis") or 0)
        except (TypeError, ValueError):
            pi = 0
        try:
            ppi = int(params.get("ppi") or 0)
        except (TypeError, ValueError):
            ppi = 0
        pet = None
        if p is not None:
            self.ensure_pets(p)
            for x in p.pets:
                if int(x.get("id") or 0) == pi:
                    pet = x
                    break
        if pet is not None and ppi:
            pet["place"] = ppi
        await s.reply(cmd, r=1)
        if pet is not None and p is not None:
            await s.reply("5_3_0", pts=[
                self.make_pet(pet["id"], int(pet["ri"]),
                              int(pet.get("place") or ppi), p.uid)])
        log("pet_move", user=p.name if p else None, pet=pi, place=ppi)

    async def h_pets_by_ids(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """5_3_3 loadPetsByIds {pis:[ids]}."""
        p = s.player
        ids = params.get("pis") or []
        if not isinstance(ids, list):
            ids = [ids]
        out = []
        if p is not None:
            self.ensure_pets(p)
            by_id = {int(x.get("id") or 0): x for x in p.pets}
            for raw in ids:
                try:
                    i = int(raw)
                except (TypeError, ValueError):
                    continue
                pet = by_id.get(i)
                if pet is not None:
                    out.append(self.make_pet(i, int(pet["ri"]),
                                             int(pet.get("place") or 1), p.uid))
        await s.reply(cmd, pts=out, pets=out)

    async def h_view_pet(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """5_3_11 viewPet {pi}."""
        p = s.player
        try:
            pi = int(params.get("pi") or 0)
        except (TypeError, ValueError):
            pi = 0
        detail = None
        if p is not None:
            self.ensure_pets(p)
            for x in p.pets:
                if int(x.get("id") or 0) == pi:
                    detail = self.make_pet(pi, int(x["ri"]),
                                           int(x.get("place") or 1), p.uid)
                    break
        await s.reply(cmd, pt=detail, pts=[detail] if detail else [])

    async def h_sup_pets(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """5_3_114 getSUpPetInfo -> PetDataManager.petSUpData.cids/eids."""
        p = s.player
        cids = list(p.formation) if p else []
        await s.reply(cmd, cids=cids, eids=[])

    async def h_rename_pet(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """5_3_121 setNickName {pi, nn}: 妖怪改名，写进存档并推 5_3_0。"""
        p = s.player
        pet = self.find_pet(p, self._int_param(params, "pi"))
        nn = str(params.get("nn") or "").strip()
        if p is None or pet is None or not nn or len(nn) > 12:
            await s.reply(cmd, r=0)
            return
        pet["nna"] = nn
        self.save_player_state(p)
        await s.reply(cmd, r=1)
        await s.reply("5_3_0", pts=[self.pet_update(pet)])
        log("pet_rename", user=p.name, pet=pet["id"], nn=nn)

    async def h_recycle_pet(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        await s.reply(cmd, r=1)

    async def h_package_ack(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        await s.reply(cmd, r=1)

    async def h_package_info(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        await s.reply(cmd, pps=[{"ppi": 1, "ppn": "我的仓库"},
                                {"ppi": 2, "ppn": "仓库二"}])

    async def h_player_sex(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """5_2_1 getPlayerInfos -> UserInfo.playerSex (drives the avatar body)."""
        await s.reply(cmd, sex=2)

    async def h_user_display_stats(self, s: Session, ext_id: int, cmd: str,
                                   params: dict) -> None:
        """12_3 getMaxBattleEffectiveness."""
        p = s.player
        await s.reply(cmd, fts=1, emp=self.formation_power(p),
                      tp=self.total_power(p))

    def _user_card_data(self, p: Player | None, target: str) -> dict:
        """UserCardInfo.KeyMap payload shared by 12_1 (self) and 12_2."""
        team = self.formation_team(p)
        slots = ["0"] * 12
        if p:
            for i, pid in enumerate(p.formation[:4]):
                slots[i] = str(pid)
        cf = {
            "fi": p.formation_id if p else 1,
            "fbt": 0,
            "ps": "#".join(slots),
            "fn": p.formation_name if p else "阵型1",
        }
        total = self.total_power(p)
        best = self.formation_power(p)
        state = p.hl.get(highladder.PVP_1V1) if p else None
        distinct = len({int(pet.get("ri") or 0) for pet in p.pets}) if p else 0
        return dict(
            r=1,
            aid=p.head_aid if p else 0,
            uid=p.uid if p else 0,
            ddi=target,
            nn=target,
            lds=1,
            ab=0,
            tp=total,
            mp=best,
            cp=best,
            fts=self.max_yaoli_race(p),
            fi=0,
            fn="",
            role=-1,             # 未加入协会, otherwise OtherUserCardView shows 0
            rn=0,
            zn="1 超凡巴迪龙",
            lzid=0,
            lp=0,
            HLl=int(state["l"]) if state else 0,
            HLrk=0,
            gcv=0,
            cse=0,
            mse=0,
            vp=0,
            sb=min(distinct, 190),
            cf=cf,
            cl=team,
        )

    async def h_user_card(self, s: Session, ext_id: int, cmd: str,
                          params: dict) -> None:
        """12_2 viewOtherUserDisplay: fill UserCardInfo.KeyMap fields."""
        p = s.player
        name = str(params.get("tun") or (p.name if p else "offline"))
        target = self.users.get(name)
        if target is None and (p is None or name != p.name):
            await s.reply(cmd, r=20)     # ResultConst.USER_NOT_EXIST
            return
        await s.reply(cmd, **self._user_card_data(target or p, name))
        log("user_card", user=p.name if p else None, target=name,
            self_card=False)

    async def h_user_card_self(self, s: Session, ext_id: int, cmd: str,
                               params: dict) -> None:
        """12_1 viewOwnUserDisplay: same payload, no target lookup."""
        p = s.player
        name = p.name if p else "offline"
        await s.reply(cmd, **self._user_card_data(p, name))
        log("user_card", user=name, target=name, self_card=True)

    async def h_pet_infos(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """cmdLoadAllPetInfos: ps/pps feed PetDataManager.init(), aps the pets."""
        uid = s.player.uid if s.player else 0
        packages = [
            {"ppi": 1, "ppn": "我的仓库"},
            {"ppi": 2, "ppn": "仓库二"},
        ]
        if s.player:
            self.ensure_pets(s.player)
            pets = list(s.player.pets)
        else:
            pets = [self.make_pet(1001, 1, 1, uid)]
        await s.reply(cmd, ps=9999, pps=packages, aps=pets)

    async def h_online_info(self, s: Session, ext_id: int, cmd: str,
                            params: dict) -> None:
        """16_1 在线奖励信息: mot = 已在线分钟, p<id> = 是否已领。"""
        p = s.player
        minutes = 0
        claimed: list[int] = []
        if p is not None:
            minutes = max(0, int((time.time() - p.online_since) / 60))
            claimed = list(p.online_claimed)
        fields = {"mot": minutes}
        for aid in ONLINE_AWARD:
            fields[f"p{aid}"] = 1 if aid in claimed else 0
        await s.reply(cmd, **fields)

    async def h_online_gift(self, s: Session, ext_id: int, cmd: str,
                            params: dict) -> None:
        """16_2 领在线奖励: gi = 档位 id。"""
        p = s.player
        if p is None:
            await s.reply(cmd, r=0)
            return
        try:
            aid = int(params.get("gi") or 0)
        except (TypeError, ValueError):
            aid = 0
        row = ONLINE_AWARD.get(aid)
        minutes = int((time.time() - p.online_since) / 60)
        if row is None or aid in p.online_claimed or minutes < row[0]:
            await s.reply(cmd, r=0)
            return
        _, gold, items = row
        p.online_claimed.append(aid)
        if gold:
            p.gold += gold
        for iid, cnt in items.items():
            p.items[iid] = int(p.items.get(iid, 0)) + cnt
        self.save_player_state(p)
        # 和剧情任务一样：先把奖励放进变更集（2_0 c=cs），再在 16_2 回 ci，
        # 客户端 OnlineAwardData 会拿 ci 调原版 MaterialGetPanel 弹窗。
        self._online_cs = getattr(self, "_online_cs", 900000) + 1
        cs = self._online_cs
        if gold:
            await s.reply("2_0", t=9, c=cs,
                          l=[{"i": 1, "n": gold}], ga=0)
        if items:
            await s.reply("2_0", t=4, c=cs,
                          l=[{"i": k, "n": v} for k, v in items.items()],
                          ga=0)
        await s.reply(cmd, r=1, g=gold,
                      it=[{"i": k, "n": v} for k, v in items.items()],
                      ci=cs)
        log("online_award", user=p.name, id=aid, gold=gold, items=items,
            cs=cs)

    async def h_pet_level_info(self, s: Session, ext_id: int, cmd: str,
                               params: dict) -> None:
        """5_3_104 getPetLevelInfo: prefix sums of exp for levels >= current.

        PetLevelDataManager.init() reads `lue` as cumulative exp where
        lue[i]-lue[i-1] is the cost of level (curLvl + i - 1) -> curLvl + i,
        so the window must start at the pet's own level.
        """
        p = s.player
        try:
            pi = int(params.get("pi") or 0)
        except (TypeError, ValueError):
            pi = 0
        pet = self.find_pet(p, pi)
        level = int(pet.get("L") or 1) if pet else 1
        await s.reply(cmd, lue=petlevel.lue_window(level))

    async def h_pet_level_up(self, s: Session, ext_id: int, cmd: str,
                             params: dict) -> None:
        """5_3_105 petLevelUp: spend 经验饼干 on one pet.

        The reply body is ignored by the client (the grade panel passes a null
        callback), so the real update is pushed as 5_3_0 `pts` (partial pet
        dict) plus 2_0 for the new item count.
        """
        p = s.player
        if p is None:
            await s.reply(cmd, r=0)
            return
        try:
            pi = int(params.get("pi") or 0)
            kind = int(params.get("t") or 0)
        except (TypeError, ValueError):
            pi, kind = 0, 0
        pet = self.find_pet(p, pi)
        if pet is None:
            await s.reply(cmd, r=0)
            return
        level = int(pet.get("L") or 1)
        if level >= petlevel.MAX_LEVEL or kind != 0:
            # t=1 (一键满级) needs 经验水晶 inventory, not implemented yet
            await s.reply(cmd, r=0)
            return
        try:
            m_type, item_id, count = (int(x) for x in
                                      str(params.get("m") or "").split(":")[:3])
        except ValueError:
            await s.reply(cmd, r=0)
            return
        gain_per = EXP_FOOD.get(item_id, 0)
        if m_type != 4 or gain_per <= 0 or count <= 0:
            await s.reply(cmd, r=0)
            return
        owned = int(p.items.get(item_id, 0))
        if owned < count:
            log("pet_level_up_noitem", user=p.name, item=item_id, need=count, have=owned)
            await s.reply(cmd, r=0)
            return

        exp = int(pet.get("ole") or 0)
        new_level, new_exp, used = petlevel.apply_exp(
            level, exp, gain_per * count)
        spent = count if new_level < petlevel.MAX_LEVEL else count
        p.items[item_id] = owned - spent
        if p.items[item_id] <= 0:
            p.items.pop(item_id, None)
        petlevel.write_panel(pet, new_level, new_exp)
        self.save_player_state(p)

        await s.reply(cmd, r=1)
        await s.reply("5_3_0", pts=[self.pet_update(pet)])
        await s.reply("2_0", t=4, c=0, l=[{"i": item_id, "n": -spent}])
        log("pet_level_up", user=p.name, pet=pi, item=item_id, count=count,
            level=f"{level}->{new_level}", exp=new_exp, used=used)

    async def h_talent_alloc(self, s: Session, ext_id: int, cmd: str,
                             params: dict) -> None:
        """5_3_150 (custom) 天赋自选: distribute the 16 talent stars freely.

        params: {pi: petId, ta: "atk:def:hp:spd"}.  Each entry 0..6, sum 16.
        The client's talent page draws exactly these four rows x 6 stars.
        """
        p = s.player
        pet = self.find_pet(p, self._int_param(params, "pi"))
        if p is None or pet is None:
            await s.reply(cmd, r=0)
            return
        ta = str(params.get("ta") or "").strip()
        try:
            vals = [int(x) for x in ta.split(":")]
        except ValueError:
            await s.reply(cmd, r=0)
            return
        if len(vals) != 4 or any(v < 0 or v > TALENT_MAX for v in vals) \
                or sum(vals) != TALENT_TOTAL:
            log("talent_alloc_reject", user=p.name, ta=ta)
            await s.reply(cmd, r=0)
            return
        pet["ta"] = ":".join(str(v) for v in vals)
        petlevel.write_panel(pet, int(pet.get("L") or 1), int(pet.get("ole") or 0))
        self.save_player_state(p)
        await s.reply(cmd, r=1, ta=pet["ta"])
        await s.reply("5_3_0", pts=[self.pet_update(pet)])
        log("talent_alloc", user=p.name, pet=pet["id"], ta=pet["ta"])

    async def h_soul_list(self, s: Session, ext_id: int, cmd: str,
                          params: dict) -> None:
        """5_3_151 (custom) 妖魂: equipped slots + owned souls."""
        p = s.player
        pet = self.find_pet(p, self._int_param(params, "pi"))
        if p is None or pet is None:
            await s.reply(cmd, r=0)
            return
        equipped = [{"i": i, "di": di, "lv": lv}
                    for i, (di, lv) in enumerate(
                        petlevel.parse_souls(pet.get("sg") or ""))]
        await s.reply(cmd, r=1, slots=equipped,
                      bag=[dict(x) for x in p.souls],
                      limits=list(SOUL_SLOT_LEVELS))

    async def h_soul_equip(self, s: Session, ext_id: int, cmd: str,
                           params: dict) -> None:
        """5_3_152 (custom) install one owned soul into the next free slot."""
        p = s.player
        pet = self.find_pet(p, self._int_param(params, "pi"))
        sid = self._int_param(params, "sid")
        if p is None or pet is None:
            await s.reply(cmd, r=0)
            return
        soul = next((x for x in p.souls if int(x.get("sid") or 0) == sid), None)
        if soul is None and (params.get("auto") or sid == 0):
            soul = self.best_soul(p)
        if soul is None:
            await s.reply(cmd, r=0)
            return
        slots = petlevel.parse_souls(pet.get("sg") or "")
        level = int(pet.get("L") or 1)
        if len(slots) >= SOUL_SLOTS or level < SOUL_SLOT_LEVELS[len(slots)]:
            await s.reply(cmd, r=0)
            return
        slot = len(slots)
        slots.append((int(soul["di"]), int(soul["lv"])))
        p.souls = [x for x in p.souls if x is not soul]
        self._write_souls(pet, slots)
        self.save_player_state(p)
        await s.reply(cmd, r=1, slot=slot)
        await s.reply("5_3_0", pts=[self.pet_update(pet)])
        log("soul_equip", user=p.name, pet=pet["id"], sid=sid, slot=slot)

    async def h_soul_swap(self, s: Session, ext_id: int, cmd: str,
                          params: dict) -> None:
        """5_3_155 (custom) 替换: put a bag soul into slot `i`.

        `sid` picks one; without it (or with auto=1) the best bag soul wins.
        The soul that was in the slot goes back to the bag.
        """
        p = s.player
        pet = self.find_pet(p, self._int_param(params, "pi"))
        idx = self._int_param(params, "i")
        sid = self._int_param(params, "sid")
        if p is None or pet is None:
            await s.reply(cmd, r=0)
            return
        slots = petlevel.parse_souls(pet.get("sg") or "")
        if not (0 <= idx < len(slots)):
            await s.reply(cmd, r=0)
            return
        soul = next((x for x in p.souls if int(x.get("sid") or 0) == sid), None)
        if soul is None:
            soul = self.best_soul(p)
        if soul is None:
            await s.reply(cmd, r=0)
            return
        old_di, old_lv = slots[idx]
        slots[idx] = (int(soul["di"]), int(soul["lv"]))
        p.souls = [x for x in p.souls if x is not soul]
        p.souls.append({"sid": self.next_soul_sid(p), "di": old_di, "lv": old_lv})
        self._write_souls(pet, slots)
        self.save_player_state(p)
        await s.reply(cmd, r=1)
        await s.reply("5_3_0", pts=[self.pet_update(pet)])
        log("soul_swap", user=p.name, pet=pet["id"], i=idx,
            di=soul["di"], lv=soul["lv"])

    async def h_soul_gacha(self, s: Session, ext_id: int, cmd: str,
                           params: dict) -> None:
        """5_3_156 (custom) 金币抽妖魂: GOLD_COST 金币换一只妖魂。"""
        p = s.player
        if p is None:
            await s.reply(cmd, r=0)
            return
        cost = SOUL_GACHA_COST
        if int(p.gold) < cost:
            await s.reply(cmd, r=2, gold=int(p.gold), cost=cost)
            return
        p.gold -= cost
        soul = self.hunt_soul(p)
        await s.reply(cmd, r=1, di=soul["di"], lv=soul["lv"],
                      sid=soul["sid"], gold=int(p.gold), cost=cost)
        await s.reply("2_0", t=9, c=0, l=[{"i": 1, "n": -cost}])
        await s.chat(f"花 {cost} 金币抽到 {souls.label(soul['di'], soul['lv'])}")

    async def h_soul_hunt(self, s: Session, ext_id: int, cmd: str,
                          params: dict) -> None:
        """5_3_154 (custom) 猎取妖魂: roll one soul into the bag."""
        p = s.player
        if p is None:
            await s.reply(cmd, r=0)
            return
        soul = self.hunt_soul(p)
        await s.reply(cmd, r=1, di=soul["di"], lv=soul["lv"])
        await s.chat(f"猎取到 {souls.label(soul['di'], soul['lv'])}")

    async def h_soul_unequip(self, s: Session, ext_id: int, cmd: str,
                             params: dict) -> None:
        """5_3_153 (custom) take a soul off a pet and put it back in the bag."""
        p = s.player
        pet = self.find_pet(p, self._int_param(params, "pi"))
        idx = self._int_param(params, "i")
        if p is None or pet is None:
            await s.reply(cmd, r=0)
            return
        slots = petlevel.parse_souls(pet.get("sg") or "")
        if not (0 <= idx < len(slots)):
            await s.reply(cmd, r=0)
            return
        di, lv = slots.pop(idx)
        sid = max((int(x.get("sid") or 0) for x in p.souls), default=100) + 1
        p.souls.append({"sid": sid, "di": di, "lv": lv})
        self._write_souls(pet, slots)
        self.save_player_state(p)
        await s.reply(cmd, r=1, sid=sid)
        await s.reply("5_3_0", pts=[self.pet_update(pet)])
        log("soul_unequip", user=p.name, pet=pet["id"], i=idx, sid=sid)

    async def h_pet_follow(self, s: Session, ext_id: int, cmd: str,
                           params: dict) -> None:
        """5_3_8 setPetFollow: store the pet and broadcast room var `fp`.

        PetFollowManager reads fp as petId,raceId,nickname; the client then
        builds a ScenePetAvatar from raceId+20000 (the a020xxx scene skin).
        """
        p = s.player
        if p is None:
            return
        try:
            fid = int(params.get("id") or 0)
        except (TypeError, ValueError):
            fid = 0
        pet = None
        if fid:
            pet = next((x for x in p.pets
                        if int(x.get("id") or 0) == fid), None)
        if pet is not None and int(pet.get("ri") or 0) not in FOLLOW_RACES:
            await s.reply(cmd, r=0)
            await s.chat(f"{pet.get('rn') or '这只妖怪'}没有场景皮肤，暂时不能跟随")
            log("pet_follow_noskin", user=p.name, race=pet.get("ri"))
            return
        p.follow_pet_id = fid if pet is not None else 0
        self.save_player_state(p)
        await s.reply(cmd, r=1)
        fp = p.follow_var()
        if p.room_id > 0:
            body = struct.pack(">i", p.uid) + struct.pack(">h", 1)
            body += utf("fp") + b"s" + utf(fp)
            await s.send(sys_packet(DN_UVARS, p.room_id, body))
        log("pet_follow", user=p.name, follow=p.follow_pet_id, fp=fp)

    async def _auto_arena(self, s: Session) -> None:
        await asyncio.sleep(18)
        await self.start_arena_from_player(s)

    async def _auto_wild(self, s: Session, delay: float = 15.0) -> None:
        """Debug only: push one wild battle after login."""
        await asyncio.sleep(delay)
        if s.player is None or s.manual is not None or s.hl_battle is not None:
            return
        await self.push_battle(s)

    async def _auto_rank(self, s: Session, delay: float = 15.0) -> None:
        """Debug only: start a ranked match automatically after login."""
        await asyncio.sleep(delay)
        if s.player is None or s.manual is not None or s.hl_matching:
            return
        p = s.player
        s.hl_matching = True
        await self._hl_match_flow(s, highladder.PVP_1V1,
                                  p.hl[highladder.PVP_1V1])

    def make_pet(self, pet_id: int, race_id: int, place: int, uid: int,
                 level: int = 70, practice_level: int = 6,
                 with_souls: bool = True) -> dict:
        """One PetDetailInfo-shaped pet at `level`.

        Stats come from petlevel.panel: level-scaled race base + 天赋(% of base)
        + 妖魂(flat) + 修炼(scaled by practice_level).  Fresh pets pass
        practice_level=0, with_souls=False so the level curve is visible.
        """
        race = PET_RACES.get(int(race_id), {})
        base = petstats.max_stats(race_id)
        role = petelements.role_for(race, base)
        souls = petelements.souls_for(race, role) if with_souls else []
        talent = petelements.talent_for(role)
        pnl = petlevel.panel(race_id, level, souls, talent, practice_level)
        hp, atk, defence, spd = pnl["hp"], pnl["atk"], pnl["def"], pnl["spd"]
        tp = pnl["power"]
        sg = petelements.build_sg(pet_id, souls)
        work = petelements.work_for(race)
        raw_skills = [x for x in str(race.get("Skills") or "").split(",")
                      if x.isdigit()]
        if KNOWN_SKILLS:
            raw_skills = [x for x in raw_skills if int(x) in KNOWN_SKILLS]
        skill = raw_skills[0] if raw_skills else f"10000{int(race_id):02d}"
        skill_list = ",".join(f"{x}_0" for x in raw_skills) or f"{skill}_0"
        try:
            attr = int(race.get("Att") or 1)
        except (TypeError, ValueError):
            attr = 1
        if not (1 <= attr <= 5):
            attr = 1
        return {
            "id": pet_id,
            "L": level,
            "ri": race_id,
            "pl": place,
            "rn": race.get("Name") or st["name"],
            "el": attr,
            "sk": int(skill) if skill.isdigit() else 0,
            "skl": skill_list,
            "ta": talent,
            "plv": practice_level,
            "TP": tp,
            "nna": "",
            "chp": hp,
            "H": hp,
            "ce": petlevel.cum(level),
            "nle": petlevel.need(level),
            "ole": 0,
            "uid": uid,
            "eq": {"tz": ""},
            "A": atk,
            "D": defence,
            "S": spd,
            "RS": round(pnl["resist"] / 100.0, 4),
            "HR": round(pnl["hit"] / 100.0, 4),
            "BR": round(pnl["block"] / 100.0, 4),
            "DR": round(pnl["dodge"] / 100.0, 4),
            "CR": round(pnl["crit"] / 100.0, 4),
            "hp": hp,
            "atk": atk,
            "def": defence,
            "spd": spd,
            "MakeGold": work["gold"],
            "CookPower": work["cook"],
            "HealPower": work["heal"],
            "BuildPower": work["build"],
            "YaoMoney": work["coins"].get("妖", 0),
            "MoMoney": work["coins"].get("魔", 0),
            "GuiMoney": work["coins"].get("鬼", 0),
            "GuaiMoney": work["coins"].get("怪", 0),
            "JingMoney": work["coins"].get("精", 0),
            "LinMoney": work["coins"].get("灵", 0),
            "XianMoney": work["coins"].get("仙", 0),
            "ShengMoney": work["coins"].get("圣", 0),
            "ws": 0,
            "lkp": True,
            "bu": False,
            "dc": False,
            "ql": petelements.QUALITY_STR,
            "sg": sg,
            "sct": 0,
            "ppp": False,
        }

    def refresh_pets(self, p: Player) -> None:
        """Re-derive stats/power/souls for saves created before the 妖魂 +
        妖力 implementation (they stored the hard-coded TP=60)."""
        for pet in p.pets:
            try:
                race_id = int(pet.get("ri") or 0)
            except (TypeError, ValueError):
                continue
            if race_id <= 0 or race_id not in petstats._ROWS:
                continue
            race = PET_RACES.get(race_id, {})
            base = petstats.max_stats(race_id)
            role = petelements.role_for(race, base)
            souls = petelements.souls_for(race, role)
            talent = petelements.talent_for(role)
            level = int(pet.get("L") or 70)
            practice = int(pet.get("plv") if pet.get("plv") is not None else 6)
            pnl = petlevel.panel(race_id, level, souls, talent, practice)
            hp, atk = pnl["hp"], pnl["atk"]
            defence, spd = pnl["def"], pnl["spd"]
            pet.update({
                "L": level,
                "plv": practice,
                "H": hp, "hp": hp, "chp": hp,
                "A": atk, "D": defence, "S": spd,
                "TP": pnl["power"],
                "RS": round(pnl["resist"] / 100.0, 4),
                "HR": round(pnl["hit"] / 100.0, 4),
                "BR": round(pnl["block"] / 100.0, 4),
                "DR": round(pnl["dodge"] / 100.0, 4),
                "CR": round(pnl["crit"] / 100.0, 4),
                "ce": petlevel.cum(level),
                "nle": petlevel.need(level),
                "ole": int(pet.get("ole") or 0),
                "sg": petelements.build_sg(int(pet.get("id") or race_id), souls),
                "ta": talent,
                "ql": petelements.QUALITY_STR,
            })
            work = petelements.work_for(race)
            pet.update({
                "MakeGold": work["gold"], "CookPower": work["cook"],
                "HealPower": work["heal"], "BuildPower": work["build"],
                "YaoMoney": work["coins"].get("妖", 0),
                "MoMoney": work["coins"].get("魔", 0),
                "GuiMoney": work["coins"].get("鬼", 0),
                "GuaiMoney": work["coins"].get("怪", 0),
                "JingMoney": work["coins"].get("精", 0),
                "LinMoney": work["coins"].get("灵", 0),
                "XianMoney": work["coins"].get("仙", 0),
                "ShengMoney": work["coins"].get("圣", 0),
            })

    def total_power(self, p: Player | None) -> int:
        """综合妖力: every pet's own 妖力, no formation multiplier."""
        if p is None:
            return 0
        return int(sum(int(pet.get("TP") or 0) for pet in p.pets))

    def formation_power(self, p: Player | None) -> int:
        """最强阵容妖力: formation pets summed, plus the same-race bonus
        used by FormationHelper.PowerBases (1 / 1.1 / 1.2 / 1.25)."""
        if p is None or not p.pets:
            return 0
        by_id = {pet["id"]: pet for pet in p.pets}
        team = [by_id[pid] for pid in p.formation if pid in by_id][:4]
        if not team:
            team = sorted(p.pets, key=lambda x: int(x.get("TP") or 0),
                          reverse=True)[:4]
        total = sum(int(pet.get("TP") or 0) for pet in team)
        counts: dict[int, int] = {}
        for pet in team:
            try:
                ri = int(pet.get("ri") or 0)
            except (TypeError, ValueError):
                ri = 0
            group = int((PET_RACES.get(ri) or {}).get("Race") or 0)
            counts[group] = counts.get(group, 0) + 1
        # FormationHelper: 神秘族 (8) is excluded from the max-race count and
        # added on top as a wildcard; only the dominant race gets it.
        sheng = counts.pop(8, 0)
        others = max(counts.values()) if counts else 0
        n = others + sheng
        mult = (1.0, 1.1, 1.2, 1.25)[min(max(n - 1, 0), 3)]
        return int(total * mult)

    def formation_team(self, p: Player | None) -> list[dict]:
        if p is None or not p.pets:
            return []
        by_id = {pet["id"]: pet for pet in p.pets}
        team = [by_id[pid] for pid in p.formation if pid in by_id][:4]
        if not team:
            team = sorted(p.pets, key=lambda x: int(x.get("TP") or 0),
                          reverse=True)[:4]
        return team

    def max_yaoli_race(self, p: Player | None) -> int:
        """Dominant race id (Race 1..8) for the 信息卡 '最强妖力阵' icon.

        Same grouping as formation_power: 神秘族 is the wildcard and does not
        win the dominant slot by itself unless it is the only race present.
        """
        counts: dict[int, int] = {}
        for pet in self.formation_team(p):
            try:
                ri = int(pet.get("ri") or 0)
            except (TypeError, ValueError):
                ri = 0
            group = int((PET_RACES.get(ri) or {}).get("Race") or 0)
            if group:
                counts[group] = counts.get(group, 0) + 1
        sheng = counts.pop(8, 0)
        if counts:
            return max(counts.items(), key=lambda kv: (kv[1], -kv[0]))[0]
        return 8 if sheng else 0

    async def h_lock_pet(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        await s.reply(cmd, r=1)

    async def h_extra_package(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """ExtraPackageData.updateCost() splits this string and keeps the tail."""
        await s.reply(cmd, p="0:0:0")

    @staticmethod
    def _formation_slots(pets: list[int]) -> list[str]:
        slots = ["0"] * 12
        for i, pid in enumerate(list(pets)[:4]):
            slots[i] = str(int(pid))
        return slots

    @staticmethod
    def _slots_pets(ps: str) -> list[int]:
        out: list[int] = []
        for tok in str(ps or "").split("#"):
            try:
                pid = int(tok)
            except (TypeError, ValueError):
                continue
            if pid > 0 and pid not in out:
                out.append(pid)
        return out[:4]

    def ensure_formations(self, p: Player | None) -> None:
        """Ensure slot 0 exists and p.formation mirrors the active slot."""
        if p is None:
            return
        if not p.formations:
            slots = self._formation_slots(p.formation)
            if not any(int(x) > 0 for x in slots) and p.pets:
                slots = self._formation_slots([pet["id"] for pet in p.pets[:4]])
            p.formations[0] = {"name": p.formation_name or "阵型1",
                               "ps": "#".join(slots), "fbt": 0}
            p.formation_id = 0
        if p.formation_id not in p.formations:
            p.formation_id = min(p.formations)
        active = p.formations[p.formation_id]
        pets = self._slots_pets(active.get("ps"))
        if pets:
            p.formation = pets
        elif p.formation:
            active["ps"] = "#".join(self._formation_slots(p.formation))
        p.formation_name = str(active.get("name") or p.formation_name or "阵型1")

    async def h_formations(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """5_1_0 getFormationInfos -> cfi + fls[{fi,fbt,ps,fn}] (all slots)."""
        p = s.player
        if p:
            self.ensure_pets(p)
            self.ensure_formations(p)
        fls = []
        if p:
            for fi in sorted(p.formations):
                fm = p.formations[fi]
                ps = fm.get("ps") or "#".join(self._formation_slots(
                    p.formation if fi == p.formation_id else []))
                fls.append({"fi": fi, "fbt": int(fm.get("fbt") or 0),
                            "ps": ps,
                            "fn": fm.get("name") or f"阵型{fi + 1}"})
        if not fls:
            fls = [{"fi": 0, "fbt": 0, "ps": "#".join(["0"] * 12),
                    "fn": "阵型1"}]
        await s.reply(cmd, cfi=p.formation_id if p else 0, fls=fls)

    async def h_change_formation(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """5_1_1 save changed slots: fi@ps@name@fbt@deleted joined by $.

        The client sends only changed slots; each fi is an independent team.
        The active id changes separately in 5_1_2.
        """
        p = s.player
        raw = str(params.get("pos", ""))
        log("formation_save_in", user=p.name if p else None, pos=raw)
        if p and raw:
            self.ensure_formations(p)
            for seg in raw.split("$"):
                parts = seg.split("@")
                if len(parts) < 2:
                    continue
                try:
                    fi = int(parts[0])
                except (TypeError, ValueError):
                    continue
                slots = []
                for tok in parts[1].split("#"):
                    try:
                        slots.append(int(tok))
                    except (TypeError, ValueError):
                        slots.append(0)
                if len(slots) > 12:
                    slots = slots[:12]
                deleted = len(parts) >= 5 and str(parts[4]).strip() == "1"
                if deleted:
                    if len(p.formations) > 1 or fi != 0:
                        p.formations.pop(fi, None)
                    continue
                old = p.formations.get(fi) or {}
                name = (parts[2] if len(parts) >= 3 and parts[2]
                        else old.get("name") or f"阵型{fi + 1}")
                try:
                    fbt = int(parts[3]) if len(parts) >= 4 and parts[3] else 0
                except (TypeError, ValueError):
                    fbt = 0
                p.formations[fi] = {"name": name,
                                    "ps": "#".join(str(x) for x in slots),
                                    "fbt": fbt}
            if p.formation_id not in p.formations:
                p.formation_id = min(p.formations) if p.formations else 0
            active = p.formations.get(p.formation_id) or {}
            pets = self._slots_pets(active.get("ps"))
            if pets:
                p.formation = pets
            p.formation_name = str(active.get("name") or p.formation_name)
            log("formation_save", user=p.name, fid=p.formation_id,
                name=p.formation_name, count=len(p.formations),
                teams={k: v.get("ps") for k, v in p.formations.items()})
            self.save_player_state(p)
        await s.reply(cmd, r=1)

    async def h_change_formation_id(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """5_1_2 switch the active formation slot (0-based)."""
        p = s.player
        try:
            cfi = int(params.get("cfi"))
        except (TypeError, ValueError):
            cfi = None
        if p is not None and cfi is not None:
            self.ensure_formations(p)
            if cfi in p.formations:
                p.formation_id = cfi
                active = p.formations[cfi]
                p.formation = self._slots_pets(active.get("ps")) or p.formation
                p.formation_name = str(active.get("name") or p.formation_name)
                self.save_player_state(p)
                log("formation_switch", user=p.name, cfi=cfi,
                    team=p.formation, name=p.formation_name)
        await s.reply(cmd, r=1)

    # -- 王者排位赛 (HighLadder, PVPExtension ext 7) ----------------
    async def h_hl_info(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """7_0_0 getInfo -> il[] consumed by HighLadderModel.setHighLayerInfo."""
        p = s.player
        if p is None:
            await s.reply(cmd, r=1, il=[])
            return
        il = [highladder.info(p.hl[pid])
              for pid in (highladder.PVP_1V1, highladder.PVP_2V2)]
        rank = highladder.rank_of(p.hl[highladder.PVP_1V1], p.name, p.name)
        log("hl_info", user=p.name,
            il=[{"id": i["id"], "l": i["l"], "s": i["s"]} for i in il], rk=rank)
        await s.reply(cmd, r=1, il=il, rk=rank)


    async def h_hl_detail(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """7_0_1 getDetailInfo -> di {info, rk, rl, dl}."""
        p = s.player
        if p is None:
            await s.reply(cmd, r=-1003)
            return
        state = p.hl[highladder.PVP_1V1]
        di = highladder.detail(state, p.name, p.name)
        await s.reply(cmd, r=1, di=di)
        log("hl_detail", user=p.name, rk=di["rk"], layer=state["l"])
        # the original ranked panel has no working 开始匹配 button in this
        # offline build: start the local match as soon as the panel loads


    async def h_child_info(self, s: Session, ext_id: int, cmd: str,
                           params: dict) -> None:
        # 孩子王挑战: stage = 0..2, ff = first-pass flag
        await s.reply(cmd, stage=int(getattr(s, "child_stage", 0)),
                      ff=int(getattr(s, "child_ff", 0)), ci=0)

    async def h_child_fight(self, s: Session, ext_id: int, cmd: str,
                            params: dict) -> None:
        # ChildKingFightClient.startFight/reFight; ack r=1 then push the PVE boss
        await s.reply(cmd, r=1)
        asyncio.create_task(self._child_battle(s))

    async def _child_battle(self, s: Session) -> None:
        try:
            await asyncio.sleep(0.8)
            if s.player is None:
                return
            await self.push_battle(s, enemy_race=224, enemy_name="孩子王")
            s.child_stage = min(2, int(getattr(s, "child_stage", 0)) + 1)
            s.child_ff = 1
            log("child_fight", user=s.player.name, stage=s.child_stage)
        except Exception:
            log("child_fight_error", trace=traceback.format_exc())

    async def h_hl_match(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """7_0_2 requestMatch: ack, then push 7_0_A and the replay battle."""
        p = s.player
        if p is None:
            await s.reply(cmd, r=-1003)   # PLAYER_NOT_EXCIST
            return
        pvp_id = int(params.get("pvpId") or highladder.PVP_1V1)
        state = p.hl.get(pvp_id) or p.hl[highladder.PVP_1V1]
        if s.hl_matching:
            await s.reply(cmd, r=-2002)   # APP_IS_MATCHING
            return
        self.ensure_pets(p)
        if len(p.formation) < 1:
            await s.reply(cmd, r=-1003)   # HAS_EMPTY_FORMATION
            return
        s.hl_matching = True
        await s.reply(cmd, r=1)
        log("hl_match_start", user=p.name, pvp=pvp_id,
            formation=list(p.formation))
        asyncio.create_task(self._hl_match_flow(s, pvp_id, state))

    async def _hl_match_flow(self, s: Session, pvp_id: int, state: dict) -> None:
        try:
            await asyncio.sleep(1.2)
            p = s.player
            if p is None or not s.hl_matching:
                return
            rival = highladder.opponent(state, random)
            await s.reply("7_0_A", **highladder.match_notify(rival))
            log("hl_match_ok", user=p.name, rival=rival["nn"],
                rival_layer=rival["l"])
            await asyncio.sleep(1.6)
            self.ensure_pets(p)
            by_id = {pet["id"]: pet for pet in p.pets}
            mine = [by_id[pid] for pid in p.formation if pid in by_id][:4]
            if len(mine) < 4:
                mine = p.pets[:4]
            enemy = random.sample(p.pets, min(4, len(p.pets)))
            br = arena.build_start(mine, enemy, p.uid, p.name, bg="Arena")
            s.arena_rounds = None
            s.hl_battle = {"pvp": pvp_id, "rival": rival,
                           "bi": int(br["ors"]["bi"])}
            s.manual = {
                "pvp": pvp_id,
                "bi": int(br["ors"]["bi"]),
                "rival": rival,
                "tokens": {1: 0, 2: 0},
                "mine": [self._manual_fighter(pet, uid=p.uid, team=1, idx=i + 1,
                                              pid=p.uid)
                         for i, pet in enumerate(mine)],
                "foe": [self._manual_fighter(pet, uid=2, team=2, idx=i + 1,
                                             pid=2)
                        for i, pet in enumerate(enemy)],
                "seq": 1,
                "round": 0,
                "pick": None,
                "pending": False,
                "started": False,
                "epoch": 0,
                "prompted_for": None,
            }
            self._apply_race_power(s.manual)
            for side in ("mine", "foe"):
                skills.apply_passives(s.manual[side])
            log("passives_applied",
                mine=[(f["name"], [p.get("type") for p in f.get("passives", [])])
                      for f in s.manual["mine"]],
                foe=[(f["name"], [p.get("type") for p in f.get("passives", [])])
                     for f in s.manual["foe"]])
            # keep the client's initial HP bars/stat panel in sync with the
            # race-power boosted fighters the turn engine uses
            for team_key, side in (("pa", "mine"), ("pb", "foe")):
                for cts, f in zip(br["ors"][team_key]["cts"],
                                  s.manual[side]):
                    cts["maxHp"] = f["max_hp"]
                    cts["hp"] = f["hp"]
                    cts["dg"] = f["atk"]
                    cts["df"] = f["def"]
            s.hl_matching = False
            set_battle_state(True, p.name)
            await s.reply("1023_11", br=br, **{"_@baok": "HIGH_LADDER"})
            log("hl_battle_push", user=p.name, rival=rival["nn"],
                manual=True)
        except asyncio.CancelledError:
            raise
        except Exception:
            log("hl_match_error", trace=traceback.format_exc())
            s.hl_matching = False

    # -- turn-based ranked battle (one action per turn) --------------
    def _manual_fighter(self, pet: dict, uid: int, team: int, idx: int,
                        pid: int) -> dict:
        st = arena._pet_stats(pet)
        name, race, attr, skill = arena._pet_meta(pet)
        race_cfg = PET_RACES.get(int(race), {})
        all_ids = [x for x in str(race_cfg.get("Skills") or "").split(",")
                   if x.isdigit()]
        skill_ids = all_ids
        if KNOWN_SKILLS:
            skill_ids = [x for x in skill_ids if int(x) in KNOWN_SKILLS]
        normal = next((x for x in skill_ids if x.startswith("1")), skill)
        ult = next((x for x in skill_ids if x.startswith("2")), normal)
        # passives are not part of KNOWN_SKILLS (they never reach the skill
        # picker) but the battle engine needs them for hooks/stat bonuses
        passive = next((x for x in all_ids
                        if x.startswith("3")
                        and SKILL_META.get(x, {}).get("cat") == "被动"), None)
        fusion = next((x for x in all_ids if x.startswith("4")), None)
        return {"id": idx, "pid": pid, "team": team, "name": name,
                "race": race, "attr": attr, "skill": normal, "ult": ult,
                "passive": passive, "fusion": fusion,
                "race_group": int(race_cfg.get("Race") or 0),
                "max_hp": st["hp"], "hp": st["hp"],
                "atk": st["atk"], "def": st["def"], "spd": st["spd"],
                "buffs": [], "cd": {}, "shield": 0}

    def _apply_race_power(self, m: dict) -> None:
        """Apply the 种族技 passives (妖族技/魔族技/...) at battle start.

        Client data (skill_meta 3000xxx) says a race passive grants the whole
        race +10% all stats & HP when more than two of that race are on the
        team, and +20% when more than three are.  The old engine never read
        passives at all, so same-race line-ups lost this bonus entirely.
        """
        for side in ("mine", "foe"):
            team = [f for f in m[side] if f["hp"] > 0]
            counts: dict[int, int] = {}
            for f in team:
                counts[f["race_group"]] = counts.get(f["race_group"], 0) + 1
            sheng = counts.pop(8, 0)
            if counts:
                dominant, dom_count = max(counts.items(), key=lambda kv: kv[1])
            else:
                dominant, dom_count = 8, 0
            for f in team:
                g = f["race_group"]
                if g == 8 or g == dominant:
                    n = dom_count + sheng
                else:
                    n = counts.get(g, 0)
                if n >= 4:
                    ratio = 0.20
                elif n >= 3:
                    ratio = 0.10
                else:
                    continue
                f["race_power"] = ratio
                f["max_hp"] = int(round(f["max_hp"] * (1 + ratio)))
                f["hp"] = f["max_hp"]
                f["atk"] = int(round(f["atk"] * (1 + ratio)))
                f["def"] = int(round(f["def"] * (1 + ratio)))
                f["spd"] = int(round(f["spd"] * (1 + ratio)))
        log("race_power", mine=[(f["name"], f["race_group"],
                                 f.get("race_power", 0))
                                for f in m["mine"]],
            foe=[(f["name"], f["race_group"], f.get("race_power", 0))
                 for f in m["foe"]])

    async def _manual_begin(self, s: Session) -> None:
        m = s.manual
        if m is None or m.get("started"):
            return
        m["started"] = True
        m["queue"] = []
        await s.reply("1023_12", ar=battle.build_finished_init(),
                      **{"_@baok": "HIGH_LADDER"})
        log("manual_begin", user=s.player.name if s.player else None,
            mine=[(f["name"], f["hp"]) for f in m["mine"]],
            foe=[(f["name"], f["hp"]) for f in m["foe"]])

    async def _manual_pick(self, s: Session, params: dict) -> None:
        """1023_2 at=12: the player picked a skill for one of their pets."""
        m = s.manual
        if m is None:
            return
        try:
            ci = int(params.get("ci") or 0)
        except (TypeError, ValueError):
            ci = 0
        si = str(params.get("si") or "")
        if ci and si:
            m.setdefault("skills", {})[ci] = si
            m["epoch"] = m.get("epoch", 0) + 1
        log("manual_pick", user=s.player.name if s.player else None,
            ci=ci, si=si)

    async def _manual_end_action(self, s: Session, params: dict) -> None:
        """1023_5 endAction: the client finished an action and reports the
        currently selected target.  This drives the next single action."""
        m = s.manual
        if m is None:
            return
        if "af" in params:
            m["auto"] = bool(params.get("af"))
        ts = params.get("ts")
        if isinstance(ts, str) and ts.count("_") >= 2:
            if ts != m.get("target"):
                m["target"] = ts
                m["epoch"] = m.get("epoch", 0) + 1
        if m.get("ended"):
            return
        try:
            aid = int(params.get("aid") or 0)
        except (TypeError, ValueError):
            aid = 0
        if aid and aid <= int(m.get("last_aid") or 0):
            return  # duplicate endAction for an ar we already advanced past
        if aid:
            m["last_aid"] = aid
        if m.get("pending"):
            return
        m["pending"] = True
        asyncio.create_task(self._manual_next_action(s))

    async def _manual_next_action(self, s: Session) -> None:
        """Play one full round.

        Every alive fighter's action (speed order) is packed into a single
        1023_12 ar so the client plays the whole round back to back the way
        the original does; the player's pre-picked skills and clicked focus
        target are used for the round, then the picks reset.
        """
        try:
            await asyncio.sleep(0.25)
            m = s.manual
            p = s.player
            if m is None or p is None or m.get("ended"):
                return
            if int(m.get("round") or 0) > 0:
                # between rounds: a short window to pick skills / click a target
                await self._manual_wait_player(m, None)
                if m.get("ended") or m.get("cancelled"):
                    return
            m["round"] += 1
            rounds = m["round"]
            # age buffs / cooldowns from the previous round at the start of
            # this one so a 1-round buff still covers the round it was cast in
            if rounds > 1:
                skills.tick_round(m["mine"] + m["foe"])
            order = [f for f in m["mine"] + m["foe"] if f["hp"] > 0]
            order.sort(key=lambda f: -skills.stat(f, "spd"))
            m["order"] = list(order)
            tokens = m.setdefault("tokens", {1: 0, 2: 0})
            focus_target = self._focus_target(m, m["foe"])
            acts = []
            act_log = []
            for actor in order:
                if actor["hp"] <= 0:
                    continue
                foes = m["foe"] if actor["team"] == 1 else m["mine"]
                allies = m["mine"] if actor["team"] == 1 else m["foe"]
                alive = [t for t in foes if t["hp"] > 0]
                if not alive:
                    break
                skipped = int(actor.get("fusion_skip") or 0) == rounds
                controlled = (skipped
                              or int(actor.get("stun") or 0) > 0
                              or int(actor.get("sleep") or 0) > 0
                              or (int(actor.get("confuse") or 0) > 0
                                  and random.random() < 0.5))
                if controlled:
                    skill = "9000001"
                    meta = SKILL_META.get(skill, {})
                    eff = skills.effects_for(skill)
                    targets = [actor]
                    mult = 1.0
                    if skipped:
                        actor.pop("fusion_skip", None)
                    for key in ("stun", "sleep", "confuse"):
                        if int(actor.get(key) or 0) > 0:
                            actor[key] = int(actor[key]) - 1
                else:
                    side = actor["team"]
                    if side == 1:
                        skill = str(m.get("skills", {}).get(actor["id"])
                                    or actor["skill"])
                        auto = (bool(m.get("auto"))
                                or os.environ.get("BDL_PLAYER_AUTO_ULT") == "1")
                        if auto:
                            ult = str(actor.get("ult") or "")
                            ume = SKILL_META.get(ult, {})
                            ucost = int(ume.get("tc") or 0)
                            if ume.get("cat") == "奥义" and ucost <= 0:
                                ucost = 3
                            if (ume.get("cat") == "奥义"
                                    and ucost <= tokens.get(1, 0)
                                    and actor.get("cd", {}).get(ult, 0) <= 0):
                                skill = ult
                    else:
                        ult = str(actor.get("ult") or "")
                        ume = SKILL_META.get(ult, {})
                        ucost = int(ume.get("tc") or 0)
                        if ume.get("cat") == "奥义" and ucost <= 0:
                            ucost = 3
                        if (ume.get("cat") == "奥义"
                              and ucost <= tokens.get(side, 0)
                              and actor.get("cd", {}).get(ult, 0) <= 0
                              and random.random() < 0.6):
                            skill = ult
                        else:
                            skill = str(actor["skill"])
                    meta = SKILL_META.get(skill, {})
                    if meta.get("cat") == "合力":
                        # 合力 belongs to the first battle version; this
                        # client uses the shared-energy (势气) system only
                        skill = str(actor["skill"])
                        meta = SKILL_META.get(skill, {})
                    # cooldown guard: a picked/AI skill still cooling down
                    # falls back to the normal attack instead of stalling
                    if actor.setdefault("cd", {}).get(skill, 0) > 0:
                        skill = str(actor["skill"])
                        meta = SKILL_META.get(skill, {})
                    cat = meta.get("cat")
                    cost = int(meta.get("tc") or 0)
                    if cat == "奥义" and cost <= 0:
                        # the guide's 奥义 cost is 3 气势 when the table leaves tc empty
                        cost = 3
                    if cost > tokens.get(side, 0):
                        skill = str(actor["skill"])
                        meta = SKILL_META.get(skill, {})
                        cat = meta.get("cat")
                        cost = 0
                    if cost:
                        tokens[side] = max(0, tokens.get(side, 0) - cost)
                    else:
                        tokens[side] = min(10, tokens.get(side, 0) + 5)
                    if cat == "奥义":
                        pct = re.search(
                            r"(\d+(?:\.\d+)?)\s*%\s*(?:的)?(?:威力|伤害)",
                            str(meta.get("desc") or ""))
                        mult = float(pct.group(1)) / 100.0 if pct else 2.2
                    else:
                        mult = 1.0
                    eff = skills.effects_for(skill)
                    if actor["team"] == 1:
                        # keep the whole player team on the blue-ring target;
                        # when it dies, follow the client's auto-focus to the
                        # next living enemy in formation order
                        if (focus_target is None
                                or focus_target["hp"] <= 0):
                            focus_target = self._focus_target(m, m["foe"])
                        targets = self._skill_targets(
                            m, actor, meta, focus=focus_target)
                    else:
                        targets = self._skill_targets(m, actor, meta)
                    if not targets:
                        targets = [actor]
                    cd = int(meta.get("cd") or 0)
                    if cd:
                        actor.setdefault("cd", {})[skill] = max(
                            1, min(4, int(cd)))
                kind = meta.get("type")
                desc = meta.get("desc") or ""
                deals = (kind == "伤害"
                         or ("造成" in desc and "伤害" in desc
                             and kind != "治疗"
                             and "等量的伤害" not in desc))
                trl = []
                info = []
                total_heal = 0
                for t in targets:
                    if eff.get("cleanse"):
                        skills.cleanse(t)
                    if deals:
                        dmg, crit, miss = skills.attack(
                            actor, t, mult, eff, random)
                        if dmg:
                            t["hp"] = max(0, t["hp"] - dmg)
                            if t.get("sleep"):
                                t["sleep"] = 0
                        trl.append(arena._hit(t["team"], t["pid"], t["id"],
                                              dmg, t["hp"], crit))
                        info.append((t["name"], dmg))
                        if crit:
                            skills.on_crit(actor, t, random)
                        if dmg:
                            skills.on_damaged(t, actor, random)
                    else:
                        trl.append(self._manual_soft_hit(t))
                        info.append((t["name"], 0))
                    if eff["heal_pct"] or eff["heal_flat"] or eff["heal_ally"]:
                        total_heal += skills.heal(actor, t, eff)
                    if (eff.get("stun") or eff.get("sleep")
                            or eff.get("confuse") or eff.get("taunt")):
                        if t is not actor and t["hp"] > 0:
                            skills.apply_control(t, eff, actor["team"],
                                                 actor["id"])
                if (eff["mods"] or eff.get("crit_mult")) and cat != "合力":
                    skills.apply_scoped_mods(actor, allies, targets, eff, skill)
                # heal skills that also hit every enemy for the healed amount
                if eff.get("dmg_equal_heal") and total_heal:
                    for t in [f for f in foes if f["hp"] > 0]:
                        t["hp"] = max(0, t["hp"] - total_heal)
                        trl.append(arena._hit(t["team"], t["pid"], t["id"],
                                              total_heal, t["hp"], False))
                        info.append((t["name"], total_heal))
                skills.on_action(actor)
                act = battle._action(
                    battle.SKILL_USE, actor["team"], actor["pid"], actor["id"],
                    si=int(skill) if skill.isdigit() else 0,
                    rn=rounds, trl=trl)
                # the H5/swf client shows an original-font 奥义 banner from these
                act["sn"] = str(meta.get("n") or "")
                act["sc"] = str(meta.get("cat") or "")
                act["ra"] = int(actor.get("race") or 0)
                act["vg"] = "%d_%d_2:%d" % (
                    actor["team"], actor["pid"], tokens.get(actor["team"], 0))
                # cq: "a:skill,b:skill|c:skill,..." - the '|' REPLACES the
                # comma in front of the acting fighter (the client swaps it
                # back to ','; a separate "|" segment would leave an empty
                # entry and crash updateHPBarSequence with #1009).
                seq = []
                for f in order:
                    if f["hp"] <= 0 and f is not actor:
                        continue
                    if f is actor:
                        sk = skill
                    elif f["team"] == 1:
                        sk = str(m.get("skills", {}).get(f["id"]) or f["skill"])
                    else:
                        sk = str(f["skill"])
                    tag = "%d_%d_%d" % (f["team"], f["pid"], f["id"])
                    seq.append(("|" if f is actor else ",") + tag + ":" + sk)
                cq = "".join(seq)
                if cq.startswith(","):
                    cq = cq[1:]
                act["cq"] = cq
                acts.append(act)
                act_log.append({"actor": actor["name"], "side": actor["team"],
                                "skill": skill, "targets": info,
                                "focus": (focus_target["name"]
                                          if actor["team"] == 1 and focus_target
                                          else None)})
                if (not any(f["hp"] > 0 for f in m["mine"])
                        or not any(f["hp"] > 0 for f in m["foe"])):
                    break
            if not acts:
                m["pending"] = False
                return
            mine_alive = any(f["hp"] > 0 for f in m["mine"])
            foe_alive = any(f["hp"] > 0 for f in m["foe"])
            end = not mine_alive or not foe_alive
            m["skills"] = {}
            m["seq"] += 1
            m["gen"] = m.get("gen", 0) + 1
            ar = {"seq": m["seq"], "al": acts, "be": end,
                  "paw": not foe_alive, "pbw": not mine_alive}
            await s.reply("1023_12", ar=ar, **{"_@baok": "HIGH_LADDER"})
            log("manual_round", user=p.name, round=rounds, seq=m["seq"],
                n=len(acts), acts=act_log, end=end, tokens=dict(tokens),
                mine=[f["hp"] for f in m["mine"]],
                foe=[f["hp"] for f in m["foe"]])
            m["pending"] = False
            if end:
                m["ended"] = True
                await asyncio.sleep(min(18.0, 1.2 * len(acts) + 1.0))
                await self._manual_finish(s, win=not foe_alive)
                return
            self._manual_watchdog(
                s, float(os.environ.get("BDL_MANUAL_WATCHDOG", "40")))
        except asyncio.CancelledError:
            raise
        except Exception:
            log("manual_action_error", trace=traceback.format_exc())

    async def _manual_wait_player(self, m: dict, actor: dict | None) -> None:
        """Short window between rounds.

        The client keeps the pre-skill picker visible the whole battle: a click
        stores the pet's skill (m["skills"]) and clicking any fighter sets the
        focus target (m["target"]); both bump m["epoch"].  We wait a few
        seconds so those picks land before the next round is computed.  The
        previous per-action turn prompt is gone because the whole round now
        plays back as one ar.
        """
        loop = asyncio.get_running_loop()
        begin = loop.time()
        try:
            turn_wait = float(os.environ.get("BDL_TURN_WAIT") or 4.0)
        except ValueError:
            turn_wait = 4.0
        deadline = begin + turn_wait
        while loop.time() < deadline:
            await asyncio.sleep(0.12)
            if m.get("ended") or m.get("cancelled"):
                return

    def _manual_target(self, m: dict, alive: list[dict]) -> dict:
        ts = m.get("target")
        if isinstance(ts, str):
            parts = ts.split("_")
            if len(parts) >= 3:
                try:
                    tt, pp, ff = int(parts[0]), int(parts[1]), int(parts[2])
                except ValueError:
                    tt = pp = ff = -1
                for t in alive:
                    if (t["team"], t["pid"], t["id"]) == (tt, pp, ff):
                        return t
        return alive[0]

    def _marked_fighter(self, m: dict, pool: list[dict]) -> dict | None:
        """The fighter the player clicked (ts), if it is in this pool."""
        ts = m.get("target")
        if not isinstance(ts, str):
            return None
        parts = ts.split("_")
        if len(parts) < 3:
            return None
        try:
            key = (int(parts[0]), int(parts[1]), int(parts[2]))
        except ValueError:
            return None
        for f in pool:
            if (f["team"], f["pid"], f["id"]) == key:
                return f
        return None

    def _focus_target(self, m: dict, foes: list[dict]) -> dict | None:
        """The fighter under the blue selection ring.

        The client FocusPetHelper keeps the marked enemy while it is alive and
        falls back to the leftmost living enemy when it dies
        (focusOpponentLeft: smallest standPostion.line).  The server must use
        the same order, otherwise the four pets attack someone other than the
        circled target after the first kill.
        """
        alive = [f for f in foes if f["hp"] > 0]
        if not alive:
            return None
        marked = self._marked_fighter(m, alive)
        return marked or alive[0]

    def _skill_targets(self, m: dict, actor: dict, meta: dict,
                       focus: dict | None = None) -> list[dict]:
        """Resolve a skill's target list.

        The marked fighter (clicked crosshair, enemy or ally) is preferred so
        every pet keeps focusing the same object; multi-target skills fan out
        from it.  Ally skills (治疗/BUFF) use the ally pool instead.
        """
        desc = str(meta.get("tgt") or "")
        body = str(meta.get("desc") or "")
        allies = m["mine"] if actor["team"] == 1 else m["foe"]
        enemies = m["foe"] if actor["team"] == 1 else m["mine"]
        if desc == "自己":
            return [actor]
        ally_side = desc.startswith("己方") or desc.startswith("队友")
        # a taunted fighter can only hit the taunter
        taunt = actor.get("taunt")
        if taunt and not ally_side:
            for f in enemies:
                if (f["hp"] > 0 and f["team"] == taunt.get("team")
                        and f["id"] == taunt.get("id")):
                    return [f]
        pool = [f for f in (allies if ally_side else enemies) if f["hp"] > 0]
        # 己方—妖族 / 己方—仙族 ... only hit that race
        rm = re.search(r"(妖|魔|鬼|怪|仙)族", desc)
        if ally_side and rm:
            pool = [f for f in pool
                    if skills.RACE_NAME.get(int(f.get("race_group", 0)))
                    == rm.group(1)]
        if not pool:
            return []
        count = 1
        if "全体" in desc:
            count = 9
        elif rm:
            # 己方—妖族 / 己方—仙族 means the whole race, not one pet
            count = 9
        elif "3只" in desc:
            count = 3
        elif "2只" in desc:
            count = 2
        rm2 = re.search(r"(\d+)\s*[~～\-]\s*(\d+)\s*(?:个|只)", body)
        if rm2:
            count = random.randint(int(rm2.group(1)), int(rm2.group(2)))
        marked = self._marked_fighter(m, pool)
        if (actor["team"] == 1 and not ally_side and focus is not None
                and focus["hp"] > 0 and focus in pool):
            # all four of my pets focus the blue-ringed enemy this round
            base = focus
        elif marked is not None:
            base = marked
        elif ally_side and "血量最低" in desc:
            base = min(pool, key=lambda f: f["hp"])
        elif "随机" in desc:
            picks = random.sample(pool, min(count, len(pool)))
            return picks
        else:
            base = pool[0] if ally_side else min(pool, key=lambda f: f["hp"])
        order = [base] + [f for f in pool if f is not base]
        return order[:min(count, len(order))]

    def _manual_soft_hit(self, tgt: dict) -> dict:
        """A hit record that only drives ally animations (no damage popup)."""
        return {"tli": tgt["team"], "tpi": tgt["pid"], "tci": tgt["id"],
                "ishit": False, "isse": True,
                "er": {"bel": [], "el": [], "ael": [], "ahp": tgt["hp"]}}

    def _manual_watchdog(self, s: Session, delay: float) -> None:
        """If the client never asks for the next action, keep the turn moving."""
        m0 = s.manual
        gen = int(m0.get("gen", 0)) if m0 else 0
        async def _dog() -> None:
            try:
                await asyncio.sleep(delay)
                m = s.manual
                if (m is None or m.get("pending") or m.get("ended")
                        or int(m.get("gen", 0)) != gen):
                    return
                m["pending"] = True
                await self._manual_next_action(s)
            except asyncio.CancelledError:
                raise
            except Exception:
                log("manual_watchdog_error", trace=traceback.format_exc())
        asyncio.create_task(_dog())

    def _manual_damage(self, att: dict, dfn: dict, mult: float,
                       rng: random.Random) -> int:
        base = max(1.0, att["atk"] * mult - dfn["def"] * 0.5)
        elem = arena._element(int(att["attr"]), int(dfn["attr"]))
        crit = rng.random() < 0.12
        return int(max(1, round(base * elem * (1.5 if crit else 1.0)
                                * rng.uniform(0.9, 1.1))))

    async def _manual_finish(self, s: Session, win: bool) -> None:
        m = s.manual
        p = s.player
        if m is None or p is None:
            return
        try:
            await asyncio.sleep(1.4)
            state = p.hl.get(m["pvp"]) or p.hl[highladder.PVP_1V1]
            rival = m["rival"]
            old_layer = int(state["l"])
            highladder.settle(state, win)
            highladder.record_fight(state, rival, win, m["bi"])
            change_set = 200100 + (int(state["l"]) * 10) + int(state["tct"])
            if win:
                await s.reply("2_0", t=9, c=change_set,
                              l=[{"i": 1, "n": 100}], ga=0)
            await s.reply("7_0_B", **highladder.fight_end(
                state, rival, win, m["bi"], change_set))
            self.save_player_state(p)
            log("hl_result", user=p.name, win=win, old_layer=old_layer,
                layer=state["l"], score=state["s"], cs=change_set,
                manual=True)
        except asyncio.CancelledError:
            raise
        except Exception:
            log("hl_result_error", trace=traceback.format_exc())
        finally:
            s.manual = None
            s.hl_battle = None
            # keep the overlay hidden through the result panel; the battle
            # SWF calls zcodeBattle(false) on dispose or the next town scene
            # load clears it via h_materials
            if os.environ.get("BDL_AUTO_RANK") == "loop" and s.player:
                asyncio.create_task(self._auto_rank(s, delay=9.0))

    async def _hl_result_later(self, s: Session, rounds: int) -> None:
        """Push 7_0_B once the client has played most of the replay."""
        try:
            await asyncio.sleep(2.5 + 1.4 * max(1, rounds))
            p = s.player
            battle_info = s.hl_battle
            if p is None or not battle_info:
                return
            state = p.hl.get(battle_info["pvp"]) or p.hl[highladder.PVP_1V1]
            rival = battle_info["rival"]
            win = bool(battle_info["win"])
            old_layer = int(state["l"])
            highladder.settle(state, win)
            highladder.record_fight(state, rival, win, battle_info["bi"])
            change_set = 200100 + (int(state["l"]) * 10) + int(state["tct"])
            if win:
                await s.reply("2_0", t=9, c=change_set,
                              l=[{"i": 1, "n": 100}], ga=0)
            await s.reply("7_0_B", **highladder.fight_end(
                state, rival, win, battle_info["bi"], change_set))
            self.save_player_state(p)
            s.hl_battle = None
            log("hl_result", user=p.name, win=win, old_layer=old_layer,
                layer=state["l"], score=state["s"], cs=change_set)
        except asyncio.CancelledError:
            raise
        except Exception:
            log("hl_result_error", trace=traceback.format_exc())

    async def h_hl_cancel(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """7_0_3 cancelMatch: -2004 means the match already started."""
        if s.hl_battle is not None:
            await s.reply(cmd, r=-2004)
            return
        s.hl_matching = False
        await s.reply(cmd, r=1)

    async def h_hl_rank(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """7_0_101 getRankInfo(pvpId, from, limit, rankType)."""
        p = s.player
        if p is None:
            await s.reply(cmd, r=1, rl=[], rk=0)
            return
        try:
            frm = int(params.get("f") or 1)
            limit = int(params.get("l") or 20)
        except (TypeError, ValueError):
            frm, limit = 1, 20
        state = p.hl[highladder.PVP_1V1]
        rows = highladder.rank_rows(state, p.name, p.name, frm, limit)
        await s.reply(cmd, r=1, rl=rows,
                      rk=highladder.rank_of(state, p.name, p.name))
        log("hl_rank", user=p.name, frm=frm, limit=limit, rows=len(rows))

    async def h_hl_period_bonus(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """7_0_102 getPeriodBonus -> cs for the material panel."""
        p = s.player
        if p is None:
            await s.reply(cmd, r=1, cs=0)
            return
        state = p.hl[highladder.PVP_1V1]
        change_set = 200200 + int(state["l"])
        state["hg"] = True
        await s.reply("2_0", t=9, c=change_set,
                      l=[{"i": 1, "n": 200}], ga=0)
        await s.reply(cmd, r=1, cs=change_set)
        self.save_player_state(p)
        log("hl_period_bonus", user=p.name, cs=change_set)

    async def h_hl_exchange_info(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """7_0_103 exchange detail: t<formulaId> counters (none yet)."""
        await s.reply(cmd, r=1)

    async def h_hl_exchange_prize(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """7_0_104 exchange prize -> ci change-set for IInteractHelper.showBonus."""
        try:
            ei = int(params.get("ei") or 0)
        except (TypeError, ValueError):
            ei = 0
        change_set = 300000 + ei
        await s.reply("2_0", t=9, c=change_set,
                      l=[{"i": 1, "n": 300}], ga=0)
        await s.reply(cmd, r=1, ci=change_set)
        log("hl_exchange", ei=ei, cs=change_set)

    # -- survey / environment acks ----------------------------------
    async def h_survey_stat(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """20_1 SurveyClient.sendStat: batched statistics ids."""
        ids = params.get("array")
        log("survey_stat", user=s.player.name if s.player else None, ids=ids)
        await s.reply(cmd, r=1)

    async def h_survey_env(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """20_2 sendRecordFlashInfo: flash version / screen resolution."""
        log("survey_env", user=s.player.name if s.player else None,
            fv=params.get("fv"), rt=params.get("rt"))
        await s.reply(cmd, r=1)

    async def h_pokedex(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """PetPokedexDataManager.loadPetCollection: met/own bitmasks + race totals.

        Rank ids: E=1 D=2 C=3 B=4 A=5 S=6; oftn/tftn are indexed by rank id.
        """
        rank_ids = {"E": 1, "D": 2, "C": 3, "B": 4, "A": 5, "S": 6}
        seen = bytearray(64)
        own = bytearray(64)
        owned_by_rank = [0] * 8
        total_by_rank = [0] * 8
        for race in PET_RACES.values():
            try:
                rid = int(race.get("RaceId") or 0)
            except (TypeError, ValueError):
                continue
            if rid <= 0 or rid >= 512:
                continue
            rk = rank_ids.get(str(race.get("Rank") or "").strip().upper())
            if rk:
                total_by_rank[rk] += 1
        for rid in self.ARENA_RACES:
            rid = int(rid)
            if 0 < rid < 512:
                seen[rid // 8] |= 1 << (rid % 8)
                own[rid // 8] |= 1 << (rid % 8)
                race = PET_RACES.get(int(rid)) or {}
                rk = rank_ids.get(str(race.get("Rank") or "").strip().upper())
                if rk:
                    owned_by_rank[rk] += 1
        await s.reply(
            cmd,
            mp=amf3.ByteArray(bytes(seen)),
            op=amf3.ByteArray(bytes(own)),
            lp="",
            oftn=owned_by_rank,
            tftn=total_by_rank,
        )

    async def h_message_info(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """MessageData.setData + MarqueeService.onBroadcastMessage (bms)."""
        await s.reply(cmd, set=[False] * 10, bms=[])

    async def h_head_info(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """12_5 getHeadPortraitInfo: current aid + owned special avatars."""
        aid = s.player.head_aid if s.player else 0
        uas = [{"id": i} for i in sorted(HEAD_SPECIAL_OWNED)]
        await s.reply(cmd, aid=aid, uas=uas)

    async def h_head_change(self, s: Session, ext_id: int, cmd: str,
                            params: dict) -> None:
        """12_4 changeHeadPortrait: accept the nine restored avatars and the
        two default borders; persist so the HUD keeps it after relogin."""
        p = s.player
        try:
            aid = int(params.get("aid") or 0)
        except (TypeError, ValueError):
            aid = 0
        icon = aid % 1000
        border = aid // 1000 + 1000
        if not (icon in HEAD_OWNED and border in HEAD_BORDERS):
            await s.reply(cmd, r=26)     # ResultConst.NOT_OWN
            return
        if p:
            p.head_aid = aid
            self.save_player_state(p)
            try:
                av = json.loads(AVATAR_OVERRIDE_PATH.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                av = {}
            av[p.name] = aid
            AVATAR_OVERRIDE_PATH.write_text(
                json.dumps(av, ensure_ascii=False, indent=1), encoding="utf-8")
        await s.reply(cmd, r=1)
        log("head_change", user=p.name if p else None, aid=aid)

    async def h_head_ids(self, s: Session, ext_id: int, cmd: str,
                         params: dict) -> None:
        """12_6 getHeadPortraitIds: uns is 'name#name', reply aids[{un,aid}]."""
        raw = str(params.get("uns") or "")
        names = [x for x in raw.split("#") if x]
        aids = []
        for name in names:
            target = self.users.get(name)
            aid = target.head_aid if target else (
                s.player.head_aid if s.player and s.player.name == name else 0)
            aids.append({"un": name, "aid": aid})
        await s.reply(cmd, aids=aids)

    async def h_building_info(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """WildHouseInfo.parseUserInfo -> GlobalMapInfo.parseInfo(params.gmif)."""
        await s.reply(
            cmd,
            r=1,
            gmif={"mi": 1, "x": 0, "y": 0, "hop": False, "od": False},
            bts={},
            dtt={},
        )

    async def h_vip_info(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """VipService stores params.vif as myInfo and VipMainStack reads
        myInfo.ved while building the panel.  A null vif throws inside the
        client init, so the VIP page silently refuses to open."""
        await s.reply(cmd, vif=dict(VIP_INFO))

    async def h_vip_record(self, s: Session, ext_id: int, cmd: str,
                           params: dict) -> None:
        # VipClient.getRecord -> VipMainStack.onGetRecord reads params.rl
        await s.reply(cmd, rl=[])

    async def h_vip_gift_info(self, s: Session, ext_id: int, cmd: str,
                              params: dict) -> None:
        """VipGiftClient.getInfo callback: the panel opens as soon as this
        returns, and the whole params object becomes VipMainStack's `data`,
        which reads cn/gd0..gd11/gp0..gp2/ngp3..ngp5 unconditionally."""
        await s.reply(cmd, r=1, gifts=[],
                      cn=0, gd0=False, gd1=False, gd2=False, gd3=False,
                      gd11=False, gp0=False, gp1=False, gp2=False,
                      ngp3=False, ngp4=False, ngp5=False,
                      vif=dict(VIP_INFO))

    async def h_vip_claim(self, s: Session, ext_id: int, cmd: str,
                          params: dict) -> None:
        # r != 1 keeps the button enabled and suppresses the material panel
        await s.reply(cmd, r=0, msg="未开通VIP，无法领取")

    async def h_pay_extension(self, s: Session, ext_id: int, cmd: str,
                              params: dict) -> None:
        # Init4ActCmt.getInfo reads cd/fc/fv/vo to light the HUD icons
        await s.reply(cmd, cd=0, fc=False, fv=False, vo=False)

    async def h_family_buildings(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """GetWildFamilyServiceCommand waits for r=1 and reads bl[]."""
        await s.reply(cmd, r=1, bl=[])

    async def h_msgbox(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        await s.reply(cmd, items=[])

    async def h_arena_challenge(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        """GlobalArenaLightIconHandler.setData reads cl.l / cl.c."""
        await s.reply(cmd, cl={"l": 0, "c": 0})

    async def h_buddy_list(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        await s.reply(
            cmd,
            mb={"n": "offline", "nn": "offline", "rm": "", "g": 0, "v": 0,
                "cz": 0, "lg": 0, "tk": "", "cl": "", "av": 0},
            gps=[],
            bds=[],
            bls=[],
        )

    async def h_generic(self, s: Session, ext_id: int, cmd: str, params: dict) -> None:
        # Echo-style ack for probing; keeps the client's callback alive.
        await s.reply(cmd, _ok=True)


async def main(host: str, port: int) -> None:
    server = GameServer()
    handler = lambda r, w: Session(r, w, server).run()
    srv = await asyncio.start_server(handler, host, port)
    asyncio.create_task(server.ui_queue_worker())
    log("listening", host=host, port=port)
    async with srv:
        await srv.serve_forever()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9339)
    a = ap.parse_args()
    try:
        asyncio.run(main(a.host, a.port))
    except KeyboardInterrupt:
        pass
