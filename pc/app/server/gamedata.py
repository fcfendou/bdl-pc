"""Shared client-config parsers for the server and the web console.

Both the game server and the HTTP web panel need the same tower / boss-challenge
tables; the client ships them in ActionScript config files, so parse them once
here instead of duplicating regexes.

Run: python -c "import gamedata; print(len(gamedata.tower_floors()), len(gamedata.ko_bosses()))"
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path("D:/bdlrev")
TOWER_AS = ROOT / "src/interfaces/scripts/mmo/interfaces/fengyaota/FengYaoTaData.as"
FUBEN_AS = ROOT / "src/interfaces/scripts/mmo/interfaces/fuben/FubenConfig.as"
RACES_JSON = ROOT / "data/pet_races.json"


def _normalize(name: str) -> str:
    name = name or ""
    for ch in " ·•、，,。・":
        name = name.replace(ch, "")
    return name.strip().lower()


def _race_names() -> dict[str, int]:
    try:
        rows = json.loads(RACES_JSON.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    for row in rows:
        try:
            out[_normalize(str(row.get("Name") or ""))] = int(row.get("RaceId"))
        except (TypeError, ValueError):
            continue
    return out


_RACES: dict[str, int] | None = None


def race_for(name: str) -> int:
    global _RACES
    if _RACES is None:
        _RACES = _race_names()
    n = _normalize(name)
    if not n:
        return 0
    if n in _RACES:
        return _RACES[n]
    for key, race in _RACES.items():
        if key and (n in key or key in n):
            return race
    return 0


def tower_floors() -> dict[int, dict]:
    """FengYaoTaData: id -> {race(tower), star, boss_id, name, power}."""
    try:
        text = TOWER_AS.read_text(encoding="utf-8")
    except OSError:
        return {}
    out = {}
    for chunk in text.split("new FengYaoTaConfig(")[1:]:
        m = re.match(r"(\d+),(\d+),(\d+),(\d+)", chunk)
        if not m:
            continue
        tail = re.findall(r',"([^"]+)",(\d+)\)', chunk)
        if not tail:
            continue
        name, power = tail[-1]
        out[int(m.group(1))] = {
            "race": int(m.group(2)), "star": int(m.group(3)),
            "boss_id": int(m.group(4)), "name": name,
            "power": int(power),
        }
    return out


def ko_bosses() -> dict[int, dict]:
    """MonsterKOList: id -> {name, scene, x, y, boss, power, race}."""
    try:
        text = FUBEN_AS.read_text(encoding="utf-8")
    except OSError:
        return {}
    m = re.search(r"MonsterKOList:Array = \[(.*?)\];", text, re.S)
    body = m.group(1) if m else ""
    out = {}
    for chunk in body.split("new FubenConfig(")[1:]:
        mm = re.match(
            r'(\d+),"([^"]+)","([^"]+)"\s*,\[\s*"([^"]+)"[^\]]*\]'
            r'\s*,\s*Type_Ko\s*,\s*(\d+)', chunk)
        if not mm:
            continue
        bid, name, scene, boss, power = mm.groups()
        parts = scene.split("#")
        scene_name = parts[1] if len(parts) > 1 else scene
        xy = [0, 0]
        if len(parts) > 2:
            try:
                xy = [int(v) for v in parts[2].split(",")[:2]]
            except ValueError:
                pass
        out[int(bid)] = {
            "name": name, "scene": scene_name, "x": xy[0], "y": xy[1],
            "boss": boss, "power": int(power), "race": race_for(boss),
        }
    return out


if __name__ == "__main__":
    towers = tower_floors()
    kos = ko_bosses()
    print("towers", len(towers), "ko", len(kos))
    missing = [k for k, v in kos.items() if not v["race"]]
    print("ko without race", missing)
    for k in list(kos)[:6]:
        print(k, kos[k])
