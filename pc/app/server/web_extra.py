"""Web console for tower floors and MonsterKO boss challenges.

The in-game service module for 封妖塔 is fragile (the client caches/loads the
old one), so this page is a dependable fallback: it lists all 25 floors and all
30 boss challenges, and queued clicks are applied by the game server to the
online player (same bridge as /petui -> data/ui_queue.json).

Routes added in http_server:
  GET /tower, /ko                HTML pages
  GET /api/tower?user=           tower data
  GET /api/tower?...&action=fengyao&floor=N
  GET /api/ko?user=              boss data
  GET /api/ko?...&action=ko&ko=N
"""
from __future__ import annotations

import json
from pathlib import Path

import gamedata

STATE = Path("D:/bdlrev/data/player_state.json")
QUEUE = Path("D:/bdlrev/data/ui_queue.json")

BASE_CSS = """
body{background:#0f1e33;color:#eaf2ff;font:14px/1.6 system-ui,Segoe UI,Microsoft YaHei;margin:24px}
h2{margin:0 0 6px;font-size:20px}
.sub{color:#8fb0d6;margin-bottom:16px}
a{color:#6fb4ff}
.card{background:#173252;border:1px solid #2b5687;border-radius:10px;padding:14px;margin-bottom:12px}
.row{display:flex;gap:8px;align-items:center;margin:6px 0}
.name{width:150px;font-weight:600}
button{background:#2f6fd0;color:#fff;border:0;border-radius:6px;padding:5px 12px;margin:2px;cursor:pointer;min-width:52px}
button:hover{background:#3d84ef}
button.done{background:#2f8f5b}
button.play{background:#d0812f}
button.play:hover{background:#e09540}
.muted{color:#8fb0d6}
.pill{display:inline-block;background:#0d1c2e;border:1px solid #2b5687;border-radius:12px;padding:1px 10px;margin-right:6px;color:#8fb0d6;font-size:12px}
input{background:#0d1c2e;color:#fff;border:1px solid #2b5687;border-radius:4px;padding:3px 6px}
"""

TOWER_HTML = """<!doctype html><meta charset="utf-8">
<title>封妖塔 控制台</title>
<style>__CSS__</style>
<h2>封妖塔 · 25 层</h2>
<div class="sub">点星级 → 服务端立刻给在线客户端开打。已通关星级为绿色。用户：<input id="user" value="offline" style="width:110px">
 · <a href="/ko">Boss 挑战</a> · <a href="/petui">妖魂/天赋</a> · <button onclick="load()">刷新</button></div>
<div id="app"></div>
<script>
const userInput=document.getElementById('user');
const q=new URLSearchParams(location.search);
userInput.value=q.get('user')||'offline';
let data=null;
async function load(){
  const r=await fetch('/api/tower?user='+encodeURIComponent(userInput.value));
  data=await r.json(); render();
}
async function fight(id){
  await fetch('/api/tower?user='+encodeURIComponent(userInput.value)+'&action=fengyao&floor='+id);
  setTimeout(load,900);
}
function render(){
  const app=document.getElementById('app'); app.innerHTML='';
  const groups={};
  for(const f of data.floors){ (groups[f.race]=groups[f.race]||[]).push(f); }
  Object.keys(groups).sort((a,b)=>Number(a)-Number(b)).forEach(race=>{
    const rows=groups[race].sort((a,b)=>a.star-b.star);
    const box=document.createElement('div'); box.className='card';
    const title=document.createElement('div'); title.className='row';
    title.innerHTML='<span class="name">'+rows[0].boss+'</span><span class="muted">推荐战力 '+rows[0].power+'</span>';
    box.appendChild(title);
    const rr=document.createElement('div'); rr.className='row';
    rows.forEach(f=>{
      const b=document.createElement('button');
      b.textContent='★'+f.star;
      if(f.cleared){ b.className='done'; }
      b.title=f.boss+' 第'+f.star+'星';
      b.onclick=()=>fight(f.id);
      rr.appendChild(b);
    });
    box.appendChild(rr);
    app.appendChild(box);
  });
}
load();
</script>""".replace("__CSS__", BASE_CSS)

KO_HTML = """<!doctype html><meta charset="utf-8">
<title>Boss 挑战 控制台</title>
<style>__CSS__</style>
<h2>Boss 挑战 · 30 个</h2>
<div class="sub">点「挑战」→ 服务端给在线客户端开战。已通关为绿色。用户：<input id="user" value="offline" style="width:110px">
 · <a href="/tower">封妖塔</a> · <a href="/petui">妖魂/天赋</a> · <button onclick="load()">刷新</button></div>
<div id="app"></div>
<script>
const userInput=document.getElementById('user');
const q=new URLSearchParams(location.search);
userInput.value=q.get('user')||'offline';
async function load(){
  const r=await fetch('/api/ko?user='+encodeURIComponent(userInput.value));
  data=await r.json(); render();
}
async function fight(id){
  await fetch('/api/ko?user='+encodeURIComponent(userInput.value)+'&action=ko&ko='+id);
  setTimeout(load,1200);
}
function render(){
  const app=document.getElementById('app'); app.innerHTML='';
  data.bosses.sort((a,b)=>b.id-a.id).forEach(b=>{
    const box=document.createElement('div'); box.className='card';
    box.innerHTML='<div class="row"><span class="name">'+b.name+'</span>'
      +'<span class="pill">'+b.scene+'</span><span class="pill">战力 '+b.power+'</span>'
      +(b.cleared?'<span class="pill" style="color:#7ddc9b">已通关</span>':'')
      +'</div>';
    const btn=document.createElement('button');
    btn.textContent=b.cleared?'再战':'挑战';
    btn.className=b.cleared?'done':'play';
    btn.onclick=()=>fight(b.id);
    box.querySelector('.row').appendChild(btn);
    app.appendChild(box);
  });
}
load();
</script>""".replace("__CSS__", BASE_CSS)


def _load_state(user: str) -> dict:
    try:
        data = json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    rec = data.get(user)
    return rec if isinstance(rec, dict) else {}


def _is_cleared(cleared: dict, key: int) -> bool:
    return str(key) in cleared or key in cleared


def tower_payload(user: str) -> dict:
    floors = gamedata.tower_floors()
    cleared = _load_state(user).get("fengyao") or {}
    rows = []
    for fid, cfg in sorted(floors.items()):
        rows.append({
            "id": fid, "race": cfg["race"], "star": cfg["star"],
            "boss": cfg["name"], "power": cfg["power"],
            "cleared": _is_cleared(cleared, fid),
        })
    return {"user": user, "floors": rows}


def ko_payload(user: str) -> dict:
    bosses = gamedata.ko_bosses()
    cleared = _load_state(user).get("ko") or {}
    rows = []
    for bid, cfg in sorted(bosses.items()):
        rows.append({
            "id": bid, "name": cfg["name"], "scene": cfg["scene"],
            "power": cfg["power"], "race": cfg["race"],
            "cleared": _is_cleared(cleared, bid),
        })
    return {"user": user, "bosses": rows}


def queue(user: str, action: str, **kw) -> None:
    try:
        items = json.loads(QUEUE.read_text(encoding="utf-8"))
        if not isinstance(items, list):
            items = []
    except (OSError, ValueError):
        items = []
    cmd = {"user": user, "action": action}
    cmd.update(kw)
    items.append(cmd)
    QUEUE.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
