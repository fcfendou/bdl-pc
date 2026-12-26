"""Static+dynamic HTTP host for the offline 超凡巴迪龙 client.

Asset requests are resolved by basename against D:\\bdl (the dump is flat, the
client expects the original directory layout).  Everything else is generated:
start.xml, difference.xml, the login JSP and the few logging endpoints.
"""
from __future__ import annotations

import argparse
import io
import json
import re
import struct
import time
import urllib.parse
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import web_extra

def _bg_alias_pkg(arena_data: bytes, new_name: str) -> bytes:
    """把排位赛背景 BG_Arena.pkg 的 PNG 重新按请求的 BG 名字打包。
    客户端按请求的 BG_<name> 注册贴图，内部 imagePath / 帧名必须同名。"""
    NL = chr(10)
    MAGIC = bytes((1, 9))
    try:
        raw = zlib.decompress(arena_data)
        if raw[:2] != MAGIC:
            return arena_data
        xl = struct.unpack(">i", raw[2:6])[0]
        pl = struct.unpack(">i", raw[6 + xl:10 + xl])[0]
        png = raw[10 + xl:10 + xl + pl]
        xml = NL.join([
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<TextureAtlas imagePath="%s.png">' % new_name,
            '<SubTexture name="%s0000" x="0" y="0" width="960" height="560" frameX="0" frameY="0" frameWidth="960" frameHeight="560"/>' % new_name,
            '</TextureAtlas>',
            '',
        ]).encode("utf-8")
        payload = (MAGIC + struct.pack(">i", len(xml)) + xml
                   + struct.pack(">i", len(png)) + png)
        return zlib.compress(payload)
    except Exception:
        return arena_data


def _rewrite_pkg_image_path(data: bytes, new_name: str) -> bytes:
    """Rename the atlas imagePath inside a pkg to the requested file stem.

    Starling's AssetManager registers the embedded PNG under the requested
    file name and then looks the texture up by the XML imagePath; serving a
    mirrored sheet (petX_1_2 under petX_2_2) without renaming it makes the
    whole atlas fail with "texture ... is missing".
    """
    try:
        raw = zlib.decompress(data)
        if raw[:2] != b"\x01\x09":
            return data
        xl = struct.unpack(">i", raw[2:6])[0]
        xml = raw[6:6 + xl].decode("utf-8", "replace")
        png = raw[6 + xl:]
        xml2 = re.sub(r'imagePath="[^"]*"', 'imagePath="%s.png"' % new_name, xml)
        if xml2 == xml:
            return data
        xb = xml2.encode("utf-8")
        return zlib.compress(b"\x01\x09" + struct.pack(">i", len(xb)) + xb + png)
    except (zlib.error, struct.error, IndexError):
        return data


def _mirror_pkg(data: bytes, new_name: str) -> bytes:
    """Horizontally mirror every frame of an action atlas.

    The far side's own action sheet (petX_2_2) is missing from the dump, so we
    fall back to the near sheet (petX_1_2).  The near art faces right; served
    as-is the far team's attacks/hits point the wrong way.  Flipping each
    trimmed frame in place and mirroring frameX (frameX' = w - frameWidth -
    frameX) produces the far-facing animation the original sheet would have.
    """
    try:
        from PIL import Image
        raw = zlib.decompress(data)
        if raw[:2] != b"\x01\x09":
            return _rewrite_pkg_image_path(data, new_name)
        xl = struct.unpack(">i", raw[2:6])[0]
        xml = raw[6:6 + xl].decode("utf-8", "replace")
        pl = struct.unpack(">i", raw[6 + xl:10 + xl])[0]
        png = raw[10 + xl:10 + xl + pl]
        im = Image.open(io.BytesIO(png)).convert("RGBA")
        out = im.copy()
        count = 0

        def fix(match):
            nonlocal count
            attrs = match.group(1)
            d = dict(re.findall(r'(\w+)="([^"]*)"', attrs))
            try:
                x = int(d["x"]); y = int(d["y"])
                w = int(d["width"]); h = int(d["height"])
            except (KeyError, ValueError):
                return match.group(0)
            fw = int(d.get("frameWidth") or w)
            fx = int(d.get("frameX") or 0)
            if w > 0 and h > 0 and not d.get("rotated", "false").lower() == "true":
                box = (x, y, x + w, y + h)
                out.paste(im.crop(box).transpose(Image.FLIP_LEFT_RIGHT), (x, y))
                count += 1
            new_fx = w - fw - fx
            attrs2 = re.sub(r'frameX="-?\d+"', 'frameX="%d"' % new_fx, attrs)
            if "frameX=" not in attrs2:
                attrs2 = attrs2.replace("frameY=", 'frameX="%d" frameY=' % new_fx)
            return "<SubTexture %s/>" % attrs2

        xml2 = re.sub(r"<SubTexture ([^>]+)/>", fix, xml)
        xml2 = re.sub(r'imagePath="[^"]*"', 'imagePath="%s.png"' % new_name, xml2)
        if count == 0:
            return _rewrite_pkg_image_path(data, new_name)
        buf = io.BytesIO()
        out.save(buf, "PNG", optimize=True)
        png2 = buf.getvalue()
        xb = xml2.encode("utf-8")
        return zlib.compress(b"\x01\x09" + struct.pack(">i", len(xb)) + xb
                             + struct.pack(">i", len(png2)) + png2)
    except Exception:
        return _rewrite_pkg_image_path(data, new_name)


def _far_alias_pkg(data: bytes, new_name: str) -> bytes:
    """Build the far action sheet from the front-facing stand sheet.

    The far side's action art (_2_2) is absent from the dump.  The near action
    sheet is the *back* view, which is why far pets played their back animation
    while attacking.  Instead of using it we alias the far stand (front view)
    under the action animation names with small hop/shake offsets taken from
    frameX/frameY, so the far team keeps facing the player while it acts.
    """
    try:
        raw = zlib.decompress(data)
        if raw[:2] != b"	":
            return data
        xl = struct.unpack(">i", raw[2:6])[0]
        xml = raw[6:6 + xl].decode("utf-8", "replace")
        png = raw[6 + xl:]
        subs = []
        for attrs in re.findall(r"<SubTexture ([^>]+)/>", xml):
            d = dict(re.findall(r'(\w+)="([^"]*)"', attrs))
            if "stand" in d.get("name", ""):
                subs.append(d)
        if not subs:
            return _rewrite_pkg_image_path(data, new_name)
        subs.sort(key=lambda d: d["name"])
        # The near action sheet's animations are named behit / debuff /
        # defence / xuli / skill (all back view).  Mirror those names on the
        # front-facing stand frames so the far team acts while still looking
        # at the player; each action gets its own short pose sequence instead
        # of one static frame.
        # Do NOT alias stand frames into the action sheet: the client already
        # loads the far stand sheet for idle, so a second stand layer caused
        # the front-facing idle "ghost" double image.
        actions = [("behit", 10, "shake"),
                   ("debuff", 10, "shake_soft"), ("defence", 10, "crouch"),
                   ("xuli", 12, "pulse"), ("skill", 24, "lunge"),
                   ("attack", 12, "lunge"), ("win", 10, "bob")]
        lunge = [0, 3, 6, 3, -4, -10, -16, -22, -26, -30, -32, -30,
                 -26, -20, -14, -8, -2, 2, 0, -2, -4, -2, 0, 0]
        out = []
        for prefix, count, motion in actions:
            for i in range(count):
                src = subs[(i * 3) % len(subs)]
                d = dict(src)
                d["name"] = "%s%04d" % (prefix, i)
                fx = int(d.get("frameX") or 0)
                fy = int(d.get("frameY") or 0)
                if motion == "bob":
                    fy -= (0, 1, 2, 1)[i % 4]
                elif motion == "shake":
                    fx += (-12, 12, -8, 8, -4, 4, 0, 0)[i % 8]
                    fy -= (0, 3, 5, 3)[i % 4]
                elif motion == "shake_soft":
                    fx += (-5, 5, -3, 3, 0, 0)[i % 6]
                elif motion == "crouch":
                    fy += (0, 2, 4, 6, 6, 4, 2, 0)[i % 8]
                elif motion == "pulse":
                    fy -= (0, 3, 6, 9, 10, 9, 6, 3)[i % 8]
                    fx += (-2, 2, 0, -2, 2, 0)[i % 6]
                elif motion == "lunge":
                    fy += lunge[i % len(lunge)]
                    fx += (-8, -4, 0, 6, 10, 8, 4, 0)[i % 8]
                d["frameX"] = str(fx)
                d["frameY"] = str(fy)
                out.append("<SubTexture %s/>" % " ".join(
                    '%s="%s"' % (k, v) for k, v in d.items()))
        xml2 = ('<?xml version="1.0" encoding="UTF-8"?>\n'
                '<TextureAtlas imagePath="%s.png">\n%s\n</TextureAtlas>'
                % (new_name, "\n".join(out)))
        xb = xml2.encode("utf-8")
        return zlib.compress(b"\x01\x09" + struct.pack(">i", len(xb)) + xb + png)
    except Exception:
        return _rewrite_pkg_image_path(data, new_name)


INDEX = json.loads(Path("D:/bdlrev/assets_index.json").read_text(encoding="utf-8"))
INDEX = {k.replace("\\", "/"): v.replace("\\", "/") for k, v in INDEX.items()}

try:
    NPC_PET_ART = json.loads(
        Path("D:/bdlrev/data/npc_pet_art.json").read_text(encoding="utf-8"))
except Exception:
    NPC_PET_ART = {}

_PETICON_SRC = Path("D:/bdl/peticon/peticon100[1].swf")


def _peticon_clone(race: int) -> Path | None:
    """Clone peticon100 under mmo.peticon.PetIcon<race>_res.

    The pet list asks the icon module for PetIcon<race>_res; serving the
    peticon100 SWF unchanged leaves the list on "loading" because the class
    name does not match.  Patch both the ABC string and SymbolClass once and
    cache it under stubs/peticons.
    """
    out = Path(f"D:/bdlrev/stubs/peticons/peticon{race}.swf")
    if out.exists():
        return out
    if not _PETICON_SRC.exists():
        return None
    src = _PETICON_SRC.read_bytes()
    data = src
    body = zlib.decompress(data[8:]) if data[:3] == b"CWS" else data[8:]
    nbits = body[0] >> 3
    head_len = ((5 + 4 * nbits) + 7) // 8 + 4
    head = body[:head_len]
    p = head_len
    tags = []
    while p + 2 <= len(body):
        cl = struct.unpack_from("<H", body, p)[0]; p += 2
        code, ln = cl >> 6, cl & 0x3F
        if ln == 0x3F:
            ln = struct.unpack_from("<I", body, p)[0]; p += 4
        if code == 0 and ln == 0:
            break
        tags.append([code, body[p:p + ln]]); p += ln
    new_cls = f"PetIcon{race}_res"
    new_full = f"mmo.peticon.{new_cls}"
    old_str = b"\x0ePetIcon100_res"
    for t in tags:
        code, tb = t
        if code in (82, 72):
            if code == 82:
                name_end = tb.index(b"\x00", 5)
                prefix, abc = tb[:name_end + 1], tb[name_end + 1:]
            else:
                prefix, abc = b"", tb
            if old_str in abc:
                abc = abc.replace(old_str, bytes([len(new_cls)]) + new_cls.encode(), 1)
                t[1] = prefix + abc
        elif code == 76:
            t[1] = tb.replace(b"mmo.peticon.PetIcon100_res\x00",
                              new_full.encode() + b"\x00")

    def _tag(c: int, b: bytes) -> bytes:
        if len(b) >= 0x3F:
            return struct.pack("<HI", (c << 6) | 0x3F, len(b)) + b
        return struct.pack("<H", (c << 6) | len(b)) + b

    out_body = head + b"".join(_tag(c, b) for c, b in tags) + struct.pack("<H", 0)
    payload = bytearray(b"FWS" + bytes([data[3]]) + struct.pack("<I", 0) + out_body)
    struct.pack_into("<I", payload, 4, len(payload))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(bytes(payload))
    print(f"[http] cloned peticon{race}.swf -> {new_full} ({len(payload)}b)")
    return out

# 门神 battle atlas built from the real scene-NPC model npc13.swf (blue
# armour, mace, red scroll, cloud) -- the dedicated fengyaota/boss/89 and
# pet50089 files were never captured, but the NPC model is the same art.
MENSHEN_ATLAS = "D:/bdlrev/stubs/menshen_atlas.pkg"
if Path(MENSHEN_ATLAS).exists():
    INDEX["pet50089_2_1"] = MENSHEN_ATLAS
MENSHEN_ACTIONS = "D:/bdlrev/stubs/menshen_actions.pkg"
if Path(MENSHEN_ACTIONS).exists():
    INDEX["pet50089_2_2"] = MENSHEN_ACTIONS


BOSS_AVATAR_ALIAS = {"40089": "50089", "60089": "50089",
                     "70089": "50089"}


def _pet_sheet_fallback(stem: str) -> str | None:
    """Resolve a missing pet atlas from the same avatar's other sheets.

    The dump has near stand (_1_1), near actions (_1_2) and far stand (_2_1)
    but no far action sheet (_2_2).  Serving the near action sheet under the
    far name restores the far team's body and attack animations.

    The tower bosses 40089/50089/60089 (门神) have no battle atlas in the
    dump or the rar, while the client resolves them to avatars 50089/60089/
    70089.  The 50089 stand sheet is the npc13-derived atlas above; the
    other forms alias to it.
    """
    m = re.match(r"pet(\d+)_([12])_([12])$", stem)
    if not m:
        return None
    av, side, part = m.group(1), m.group(2), m.group(3)
    av = BOSS_AVATAR_ALIAS.get(av, av)
    order = ([f"pet{av}_2_1", f"pet{av}_1_2", f"pet{av}_1_1"] if side == "2"
             else [f"pet{av}_2_1", f"pet{av}_1_2", f"pet{av}_1_1"])
    for cand in order:
        hit = INDEX.get(cand)
        if hit:
            return hit
    return None
# start.swf runs `new Sound(new URLRequest(""))`, resolving to "/".  A 404
# there raises an unhandled #2036 in the real Flash Player and aborts login.
ROOT_SOUND = Path("D:/bdlrev/silent.mp3").read_bytes()
ROOT_SWF = Path("D:/bdlrev/blank.swf").read_bytes()

# TexturePacker atlas package: [01][type=XML|PNG][int len][xml][int len][png]
_PNG_1x1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000a49444154789c6300010000050001"
    "0d0a2db40000000049454e44ae426082"
)
_STUB_XML = (b'<?xml version="1.0" encoding="UTF-8"?>\n'
             b'<TextureAtlas imagePath="stub.png">\n</TextureAtlas>')
_stub_payload = (b"\x01\x09" + struct.pack(">i", len(_STUB_XML)) + _STUB_XML
                 + struct.pack(">i", len(_PNG_1x1)) + _PNG_1x1)
STUB_PKG = zlib.compress(_stub_payload)


def make_stub_pkg(name: str) -> bytes:
    """A TexturePacker pkg whose atlas image matches the requested file name.

    The client's Starling AssetManager registers the embedded PNG texture
    under the *requested* name (e.g. "boommc") and then looks the texture up
    by the atlas XML imagePath.  A hard-coded "stub.png" therefore never
    matches and the whole asset group never finishes loading.
    """
    xml = ('<?xml version="1.0" encoding="UTF-8"?>\n'
           '<TextureAtlas imagePath="%s.png">\n'
           '<SubTexture name="%s" x="0" y="0" width="1" height="1"/>\n'
           '<SubTexture name="stand0000" x="0" y="0" width="1" height="1"/>\n'
           '<SubTexture name="skill00000" x="0" y="0" width="1" height="1"/>\n'
           '<SubTexture name="win0000" x="0" y="0" width="1" height="1"/>\n'
           '</TextureAtlas>') % (name, name)
    xml_b = xml.encode("utf-8")
    payload = (b"\x01\x09" + struct.pack(">i", len(xml_b)) + xml_b
               + struct.pack(">i", len(_PNG_1x1)) + _PNG_1x1)
    return zlib.compress(payload)
MIME = {
    ".swf": "application/x-shockwave-flash",
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript",
    ".wasm": "application/wasm",
    ".xml": "text/xml; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".json": "application/json",
    ".txt": "text/plain; charset=utf-8",
    ".pkg": "application/octet-stream",
    ".rar": "application/octet-stream",
}

START_XML = """<?xml version="1.0" encoding="utf-8"?>
<start><t>open</t><v>{v}</v></start>
"""

DIFFERENCE_XML = """<?xml version="1.0" encoding="utf-8"?>
<config>
  <debug>false</debug>
  <ha>true</ha>
  <socket>
    <debug>false</debug>
    <protocol>binary</protocol>
    <exProtocol>binary</exProtocol>
  </socket>
  <server>
    <idleTime>1800</idleTime>
    <urls>
      <loginSite>http://127.0.0.1:8081/</loginSite>
      <serviceSite>http://127.0.0.1:8081/</serviceSite>
      <homePage>http://127.0.0.1:8081/</homePage>
      <aoqiCache>http://127.0.0.1:8081/shareobject_viewer.swf</aoqiCache>
      <logSite>http://127.0.0.1:8081/</logSite>
    </urls>
  </server>
</config>
"""

LOGIN_XML = """<?xml version="1.0" encoding="utf-8"?>
<root>
  <result>ok</result>
  <c>ok</c>
  <u>{user}</u>
  <sid>offline-session-{user}</sid>
  <state>1</state>
  <m>0</m>
  <uip>127.0.0.1</uip>
  <loginTypeDetail>0</loginTypeDetail>
  <registerDays>999</registerDays>
  <svr>127.0.0.1:9339</svr>
  <zn>1 超凡巴迪龙/0/50/0/0;2 作者QQ1196350641/0/50/0/0;3 游戏免费/0/50/0/0;4 禁倒卖/0/50/0/0;5 请勿付费购买/0/50/0/0</zn>
  <digest>offline</digest>
  <loginTimestamp>{ts}</loginTimestamp>
</root>
"""

CROSSDOMAIN = """<?xml version="1.0"?>
<cross-domain-policy>
  <allow-access-from domain="*" to-ports="*"/>
</cross-domain-policy>
"""



PETUI_HTML = """<!doctype html><meta charset="utf-8">
<title>妖怪面板（天赋 / 妖魂）</title>
<style>
body{background:#10233b;color:#eaf2ff;font:14px/1.6 system-ui,Segoe UI,Microsoft YaHei;margin:24px}
h2{margin:0 0 12px;font-size:18px}
.card{background:#173252;border:1px solid #2b5687;border-radius:10px;padding:14px;margin-bottom:14px}
button{background:#2f6fd0;color:#fff;border:0;border-radius:6px;padding:4px 10px;margin:2px;cursor:pointer}
button:hover{background:#3d84ef}
input[type=number]{width:44px;background:#0d1c2e;color:#fff;border:1px solid #2b5687;border-radius:4px;text-align:center}
.row{display:flex;gap:8px;align-items:center;margin:4px 0}
.muted{color:#8fb0d6}
</style>
<h2>妖怪面板</h2>
<div class="muted">改完立刻推送到游戏（需客户端在线）。用户：<input id="user" value="offline" style="width:110px">
 · 金币：<b id="gold">-</b></div>
<div class="card">
  <div class="row">玩家改名
    <input id="pname" style="width:140px;background:#0d1c2e;color:#fff;border:1px solid #2b5687;border-radius:4px">
    <button onclick="send('rename_player',0,{name:document.getElementById('pname').value})">保存</button>
  </div>
  <div class="row">在线奖励：<span id="online" class="muted"></span>
    <button onclick="claim(1)">5分</button><button onclick="claim(2)">15分</button>
    <button onclick="claim(3)">25分</button><button onclick="claim(4)">40分</button>
    <button onclick="claim(5)">60分</button><button onclick="claim(6)">80分</button>
  </div>
</div>
<div id="app"></div>
<script>
const q=new URLSearchParams(location.search);
document.getElementById('user').value=q.get('user')||'offline';
let data=null;
function sum(vals){return vals.reduce((a,b)=>a+Number(b||0),0)}
async function load(){
  const user=document.getElementById('user').value;
  const r=await fetch('/api/petui?user='+encodeURIComponent(user));
  data=await r.json(); render();
}
async function send(action,pet,extra){
  const user=document.getElementById('user').value;
  const p=new URLSearchParams({action,user,pet});
  for(const k in extra) p.set(k,extra[k]);
  await fetch('/api/petui?'+p.toString()); setTimeout(load,600);
}
function claim(id){
  const user=document.getElementById('user').value;
  fetch('/api/online?user='+encodeURIComponent(user)+'&gi='+id).then(()=>setTimeout(load,600));
}
function render(){
  document.getElementById('gold').textContent=data.gold;
  document.getElementById('pname').value=data.display_name||'';
  document.getElementById('online').textContent=`已在线 ${data.online_minutes||0} 分钟，已领 ${(data.online_claimed||[]).join(',')||'无'}`;
  const app=document.getElementById('app'); app.innerHTML='';
  for(const pet of data.pets){
    const box=document.createElement('div'); box.className='card';
    const ta=pet.ta.split(':').map(Number);
    box.innerHTML=`<b>${pet.name}</b> <span class="muted">#${pet.id} Lv${pet.level}</span>`;
    const names=['攻击','防御','血量','速度'];
    names.forEach((n,i)=>{
      const row=document.createElement('div'); row.className='row';
      row.innerHTML=`<span style="width:44px">${n}</span>`;
      const lbl=document.createElement('span'); lbl.textContent=ta[i]; lbl.style.width='18px';
      const minus=document.createElement('button'); minus.textContent='－';
      const plus=document.createElement('button'); plus.textContent='＋';
      minus.onclick=()=>{const v=ta.slice(); if(v[i]<=0)return;
        let to=0; for(let k=1;k<4;k++) if(v[k]<v[to]) to=k;
        if(v[to]>=6) return; v[i]--; v[to]++; send('talent',pet.id,{ta:v.join(':')});};
      plus.onclick=()=>{const v=ta.slice(); if(v[i]>=6)return;
        let from=0; for(let k=1;k<4;k++) if(v[k]>v[from]) from=k;
        if(v[from]<=0) return; v[i]++; v[from]--; send('talent',pet.id,{ta:v.join(':')});};
      row.append(minus,lbl,plus); box.appendChild(row);
    });
    const total=document.createElement('div'); total.className='muted';
    total.textContent='合计 '+sum(ta)+' / 16';
    box.appendChild(total);
    const rn=document.createElement('div'); rn.className='row';
    const rnIn=document.createElement('input');
    rnIn.value=pet.name; rnIn.style.background='#0d1c2e'; rnIn.style.color='#fff';
    rnIn.style.border='1px solid #2b5687'; rnIn.style.borderRadius='4px'; rnIn.style.width='110px';
    const rnB=document.createElement('button'); rnB.textContent='妖怪改名';
    rnB.onclick=()=>send('rename_pet',pet.id,{name:rnIn.value});
    rn.append(rnIn,rnB); box.appendChild(rn);
    const soulBox=document.createElement('div'); soulBox.className='card';
    soulBox.style.marginTop='8px';
    soulBox.innerHTML='<b>妖魂</b>';
    pet.souls.forEach((s,i)=>{
      const row=document.createElement('div'); row.className='row';
      const t=document.createElement('span'); t.textContent=`[${i}] ${s.label||('妖魂'+s.di)}`;
      const b=document.createElement('button'); b.textContent='卸下';
      b.onclick=()=>send('unequip',pet.id,{i});
      const pick=document.createElement('select');
      pick.innerHTML='<option value="">替换为…</option>'+(data.bag||[]).map(x=>`<option value="${x.sid}">${x.label}</option>`).join('');
      pick.onchange=()=>{if(pick.value) send('swap',pet.id,{i,sid:pick.value});};
      row.append(t,b,pick); soulBox.appendChild(row);
    });
    if(!pet.souls.length){const e=document.createElement('div');e.className='muted';e.textContent='未装备';soulBox.appendChild(e);}
    const bag=document.createElement('div'); bag.className='muted'; bag.style.marginTop='8px';
    const hunt=document.createElement('button'); hunt.textContent='猎取妖魂';
    hunt.style.background='#c08a12'; hunt.onclick=()=>send('hunt',pet.id,{});
    bag.appendChild(hunt); bag.appendChild(document.createElement('br'));
    bag.appendChild(document.createTextNode('背包：'));
    (data.bag||[]).forEach(s=>{
      const b=document.createElement('button');
      b.textContent=`装 ${s.label||('妖魂'+s.di)}`;
      b.onclick=()=>send('equip',pet.id,{sid:s.sid});
      bag.appendChild(b);
    });
    soulBox.appendChild(bag);
    box.appendChild(soulBox);
    app.appendChild(box);
  }
  if(!data.pets.length) app.innerHTML='<div class="muted">没有妖怪数据</div>';
}
document.getElementById('user').addEventListener('change',load);
load();
</script>"""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_cached(self, code: int, body: bytes, ctype: str) -> None:
        """Fonts are large and immutable; let the browser keep them."""
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "public, max-age=31536000, immutable")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_OPTIONS(self) -> None:
        self._send(200, b"", "text/plain")

    def do_GET(self) -> None:
        self.route()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        self.route(raw)

    def route(self, post_body: bytes = b"") -> None:
        path = urllib.parse.urlparse(self.path).path
        low = path.lower()
        if path in ("", "/"):
            # A Loader requests "" (resolves to "/") during boot; answer with
            # a valid blank SWF so the unhandled #2124 does not abort startup.
            return self._send(200, ROOT_SWF, MIME[".swf"])
        if low.endswith("/silent.mp3"):
            return self._send(200, ROOT_SOUND, "audio/mpeg")
        if low.endswith("/start.xml"):
            return self._send(200, START_XML.format(v=int(time.time())).encode(), MIME[".xml"])
        if low.endswith("/difference.xml"):
            return self._send(200, DIFFERENCE_XML.encode(), MIME[".xml"])
        if low.endswith("/crossdomain.xml"):
            return self._send(200, CROSSDOMAIN.encode(), MIME[".xml"])
        if low.startswith("/mobile/"):
            rel = path[len("/mobile/"):] or "index.html"
            cand = Path("D:/bdlrev/data/mobile") / rel
            if cand.exists() and cand.is_file():
                mime = MIME.get(cand.suffix.lower(), "application/octet-stream")
                if rel.startswith("fonts/"):
                    return self._send_cached(200, cand.read_bytes(), mime)
                return self._send(200, cand.read_bytes(), mime)
            # The SWF is served from /mobile/, so its relative Loader paths
            # arrive as /mobile/material/... or /mobile/login/...; strip the
            # prefix and resolve them through the normal patched routes.
            path = "/" + rel
            low = path.lower()
        if low.startswith("/music/"):
            mname = path.rsplit("/", 1)[-1].rsplit(".", 1)[0].lower()
            music_files = {
                "fight1": "D:/bdl/fight1[1].swf",
                "fight2": "D:/bdl/fight1[1].swf",
                "win": "D:/bdl/win[1].swf",
                "loss": "D:/bdl/map/park/ms_park[1].swf",
                "get": "D:/bdl/win[1].swf",
                "ms_school": "D:/bdl/map/school/ms_school[1].swf",
                "ms_park": "D:/bdl/map/park/ms_park[1].swf",
                "ms_businessstreet": "D:/bdl/map/businessstr/ms_businessstreet[1].swf",
                "ms_bigmap": "D:/bdl/map/businessstr/ms_businessstreet[1].swf",
                "ms_house": "D:/bdl/map/school/ms_school[1].swf",
                "ms_night_park": "D:/bdl/map/park/ms_park[1].swf",
            }
            cand = music_files.get(mname)
            if cand and Path(cand).exists():
                print(f"[http] music {path} -> {cand}")
                return self._send(200, Path(cand).read_bytes(), "audio/mpeg")
        if low.endswith("/newlogin.jsp"):
            qs = urllib.parse.parse_qs(post_body.decode("utf-8", "replace"))
            user = (qs.get("account") or ["offline"])[0] or "offline"
            user = re.sub(r"[^0-9A-Za-z_\u4e00-\u9fff]", "", user)[:16] or "offline"
            # every account becomes its own local save slot; progress is
            # persisted in data/player_state.json by game_server.py
            body = LOGIN_XML.format(user=user, ts=int(time.time() * 1000))
            print(f"[http] login user={user}")
            return self._send(200, body.encode(), MIME[".xml"])
        if low == "/api/battle":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            user = (qs.get("user") or ["offline"])[0] or "offline"
            try:
                st = json.loads(
                    Path("D:/bdlrev/data/battle_state.json").read_text(
                        encoding="utf-8"))
            except (OSError, ValueError):
                st = {}
            users = st.get("users") if isinstance(st, dict) else None
            if isinstance(users, dict) and user in users:
                on = bool(users[user])
            else:
                on = bool(st.get("on")) if isinstance(st, dict) else False
            body = json.dumps({"on": on}).encode()
            return self._send(200, body, "application/json")
        if low == "/api/last_error":
            try:
                body = Path("D:/bdlrev/data/last_error.json").read_text(
                    encoding="utf-8").encode()
            except OSError:
                body = b"{}"
            return self._send(200, body, "application/json")
        if low == "/petui":
            return self._send(200, PETUI_HTML.encode("utf-8"), "text/html; charset=utf-8")
        if low == "/tower":
            return self._send(200, web_extra.TOWER_HTML.encode("utf-8"),
                              "text/html; charset=utf-8")
        if low == "/ko":
            return self._send(200, web_extra.KO_HTML.encode("utf-8"),
                              "text/html; charset=utf-8")
        if low in ("/api/tower", "/api/ko"):
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            user = (qs.get("user") or ["offline"])[0] or "offline"
            action = (qs.get("action") or [""])[0]
            if low == "/api/tower" and action == "fengyao":
                try:
                    floor = int((qs.get("floor") or ["1"])[0])
                except ValueError:
                    floor = 1
                web_extra.queue(user, "fengyao", floor=floor)
                print(f"[http] tower fengyao {floor} user={user}")
                return self._send(200, b'{"ok":true}', "application/json")
            if low == "/api/ko" and action == "ko":
                try:
                    ko_id = int((qs.get("ko") or ["0"])[0])
                except ValueError:
                    ko_id = 0
                web_extra.queue(user, "ko", ko=ko_id)
                print(f"[http] ko challenge {ko_id} user={user}")
                return self._send(200, b'{"ok":true}', "application/json")
            payload = (web_extra.tower_payload(user) if low == "/api/tower"
                       else web_extra.ko_payload(user))
            return self._send(200, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                              "application/json")
        if low == "/api/online":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            user = (qs.get("user") or ["offline"])[0] or "offline"
            gi = (qs.get("gi") or ["0"])[0]
            qp = Path("D:/bdlrev/data/ui_queue.json")
            try:
                queue = json.loads(qp.read_text(encoding="utf-8"))
                if not isinstance(queue, list):
                    queue = []
            except (OSError, ValueError):
                queue = []
            queue.append({"user": user, "action": "claim_online", "gi": gi})
            qp.write_text(json.dumps(queue, ensure_ascii=False), encoding="utf-8")
            return self._send(200, b'{"ok":true}', "application/json")
        if low == "/api/petui":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            user = (qs.get("user") or ["offline"])[0] or "offline"
            sp = Path("D:/bdlrev/data/player_state.json")
            try:
                data = json.loads(sp.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            rec = data.get(user) or {}
            pets = []
            for pet in rec.get("pets") or []:
                if not isinstance(pet, dict):
                    continue
                slots = []
                for part in str(pet.get("sg") or "").split("#"):
                    arr = part.split(":")
                    if len(arr) >= 3 and arr[1].isdigit():
                        slots.append({"di": int(arr[1]), "lv": int(arr[2])})
                pets.append({
                    "id": int(pet.get("id") or 0),
                    "name": pet.get("rn") or pet.get("nna") or "?",
                    "race": int(pet.get("ri") or 0),
                    "level": int(pet.get("L") or 1),
                    "ta": str(pet.get("ta") or "4:4:4:4"),
                    "souls": slots,
                })
            def soul_label(entry):
                try:
                    import souls as _souls
                    return _souls.label(entry.get("di"), entry.get("lv"))
                except Exception:
                    return f"妖魂{entry.get('di')} Lv{entry.get('lv')}"
            bag = []
            for x in rec.get("souls") or []:
                bag.append({**x, "label": soul_label(x)})
            for pet in pets:
                for s_ in pet["souls"]:
                    s_["label"] = soul_label(s_)
            import time as _time
            online_min = 0
            since = rec.get("online_since")
            if isinstance(since, (int, float)) and since > 0:
                online_min = max(0, int((_time.time() - since) / 60))
            action = (qs.get("action") or [""])[0]
            if not action:
                body = json.dumps({
                    "user": user, "pets": pets, "bag": bag,
                    "gold": int(rec.get("gold") or 0),
                    "display_name": rec.get("display_name") or user,
                    "online_minutes": online_min,
                    "online_claimed": rec.get("online_claimed") or [],
                }, ensure_ascii=False).encode("utf-8")
                return self._send(200, body, "application/json")
            cmd = {"user": user, "action": action,
                   "pet": (qs.get("pet") or [0])[0]}
            for key in ("ta", "sid", "i", "name"):
                if key in qs:
                    cmd[key] = qs[key][0]
            for key in ():
                if key in qs:
                    cmd[key] = qs[key][0]
            qp = Path("D:/bdlrev/data/ui_queue.json")
            try:
                queue = json.loads(qp.read_text(encoding="utf-8"))
                if not isinstance(queue, list):
                    queue = []
            except (OSError, ValueError):
                queue = []
            queue.append(cmd)
            qp.write_text(json.dumps(queue, ensure_ascii=False), encoding="utf-8")
            print(f"[http] petui {action} {cmd}")
            return self._send(200, b'{"ok":true}', "application/json")
        if low == "/api/outfit":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            key = (qs.get("key") or [""])[0]
            user = (qs.get("user") or ["offline"])[0] or "offline"
            outfits = {
                "female": [4, 5, 12, 13, 14, 15, 16],
                "male": [4, 5, 215, 284, 60, 287, 285],
                "male_spiky": [4, 5, 158, 284, 60, 287, 285],
                "male_coat": [4, 5, 215, 284, 198, 287, 285, 272],
            }
            if key not in outfits:
                return self._send(400, b'{"ok":false}', "application/json")
            sp = Path("D:/bdlrev/data/player_state.json")
            try:
                data = json.loads(sp.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            if not isinstance(data.get(user), dict):
                data[user] = {}
            data[user]["clothes"] = outfits[key]
            sp.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                          encoding="utf-8")
            ov = Path("D:/bdlrev/data/outfit_override.json")
            try:
                overrides = json.loads(ov.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                overrides = {}
            overrides[user] = outfits[key]
            ov.write_text(json.dumps(overrides, ensure_ascii=False, indent=1),
                          encoding="utf-8")
            print(f"[http] outfit {user} -> {key} {outfits[key]}")
            return self._send(200, b'{"ok":true}', "application/json")
        if low == "/api/avatar":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            user = (qs.get("user") or ["offline"])[0] or "offline"
            sp = Path("D:/bdlrev/data/player_state.json")
            try:
                data = json.loads(sp.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            if not isinstance(data.get(user), dict):
                data[user] = {}
            if "aid" not in qs:
                body = json.dumps({"ok": True,
                                   "aid": int(data[user].get("head_aid") or 0)}).encode()
                return self._send(200, body, "application/json")
            try:
                aid = int((qs.get("aid") or ["0"])[0])
            except ValueError:
                return self._send(400, b'{"ok":false}', "application/json")
            icon, border = aid % 1000, aid // 1000 + 1000
            owned = {0, 8, 24, 32, 34, 38, 44, 46, 48}
            if icon not in owned or border not in (1000, 1001):
                return self._send(400, b'{"ok":false}', "application/json")
            data[user]["head_aid"] = aid
            sp.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                          encoding="utf-8")
            ov = Path("D:/bdlrev/data/avatar_override.json")
            try:
                overrides = json.loads(ov.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                overrides = {}
            overrides[user] = aid
            ov.write_text(json.dumps(overrides, ensure_ascii=False, indent=1),
                          encoding="utf-8")
            print(f"[http] avatar {user} -> {aid}")
            body = json.dumps({"ok": True, "aid": aid}).encode()
            return self._send(200, body, "application/json")
        if low.startswith("/ui/"):
            cand = Path("D:/bdlrev/data/ui") / path.rsplit("/", 1)[-1]
            if cand.exists():
                ctype = MIME.get(cand.suffix.lower(), "application/octet-stream")
                return self._send(200, cand.read_bytes(), ctype)
        if low.endswith((".jsp", ".action")):
            # captcha / logging / platform callbacks: always OK
            return self._send(200, b"ok", "text/plain")

        name = path.rsplit("/", 1)[-1]
        stem = name.rsplit(".", 1)[0].lower()
        stem = re.sub(r"\[\d+\]$", "", stem)
        # asset names on disk drop the "~<version>" suffix; skins and
        # other externally versioned files arrive as name~version.swf
        stem = stem.split("~")[0]
        # Battle pkg replacements: the shut-down server's pkg dump no longer
        # contains the backdrops (BG_*.pkg) or the fighter marker atlases
        # (target/myturn/selected/shadow.pkg).  Local versions built by
        # tools/make_bg_pkg.py and tools/make_battle_markers.py live in
        # data/battleres and are served here with their exact-case name.
        if "/battle/res/battlebg/" in low and name.lower().endswith(".pkg"):
            arena = Path("D:/bdlrev/data/battleres/BG_Arena.pkg")
            if arena.exists():
                data = _bg_alias_pkg(arena.read_bytes(), name[:-4])
                print(f"[http] battle bg {path} -> BG_Arena.pkg ({len(data)}b)")
                return self._send(200, data, "application/octet-stream")
        if "/battle/" in low and name.lower().endswith(".pkg"):
            cand = Path("D:/bdlrev/data/battleres") / name
            # a real asset from the dump (or a recovered client pack) always
            # wins over the authored replacement files
            if cand.exists() and stem not in INDEX:
                data = cand.read_bytes()
                print(f"[http] 200 battle res {path} ({len(data)}b)")
                return self._send(200, data, "application/octet-stream")
        # Skill effect atlases are all missing; playEffectOnFighterAvatar uses
        # playDefault(), so a generic burst/aura atlas stands in for every
        # effect id (the atlas imagePath is rewritten to the requested name).
        if "/battle/res/battleeffect/" in low and name.lower().endswith(".pkg")                 and stem not in INDEX:
            if "prepare" in stem:
                src = "effect_prepare.pkg"
            elif re.match(r"effect2\d+_\d+$", stem):
                # 200xxx ids are 奥义/skill effects: use the big screen flash
                src = "effect_ult.pkg"
            else:
                src = "effect_hit.pkg"
            cand = Path("D:/bdlrev/data/battleres") / src
            if cand.exists():
                data = _rewrite_pkg_image_path(cand.read_bytes(), stem)
                print(f"[http] effect {path} -> {src} ({len(data)}b)")
                return self._send(200, data, "application/octet-stream")
        # The original formation/mainpanel_res.swf art is missing from the
        # dump.  The formationservice module is recompiled with a
        # programmatic panel (FormationManager draws the frame itself), so
        # serve that patched module and keep the art file override as a
        # fallback for any other loader path.
        if low.startswith("/battle/") and stem == "battle2":
            target = "D:/bdlrev/stubs/battle2_ui.swf"
        elif low.endswith("battleresultpanel_gainexp.swf"):
            target = "D:/bdl/battleresultpanel_gainexp[1].swf"
        elif low.endswith("battleresultpanel_gainfavor.swf"):
            target = "D:/bdl/battleresultpanel_gainfavor[1].swf"
        elif low.endswith("battleresultpanel_fail.swf"):
            # the dump has no battle result panels; serve our minimal art SWF
            # (BattleResult_Win + BattleResult_Fail), see
            # tools/make_battle_result_panels.py
            target = "D:/bdlrev/stubs/battleresultpanel_fail.swf"
        elif low.startswith("/config/") and stem == "config":
            # The H5/mobile build runs under Ruffle, whose Stage3D driver is a
            # dummy: disable Starling so the login UI uses the 2D fallback.
            # Desktop Flash Player keeps hardware acceleration.
            ref = self.headers.get("Referer", "")
            if "/mobile/" in ref:
                target = "D:/bdlrev/stubs/config_patched_mobile.swf"
            else:
                target = "D:/bdlrev/stubs/config_patched.swf"
        elif low.startswith("/controlbar/") and stem == "controlbar":
            target = "D:/bdlrev/stubs/controlbar_patched.swf"
        elif low.startswith("/highladder/") and stem == "highladder":
            target = "D:/bdlrev/stubs/highladder_final.swf"
        elif low.startswith("/usercard/") and stem == "usercardservice":
            target = "D:/bdlrev/stubs/usercardservice_patched.swf"
        elif low.startswith("/formation/") and stem == "formationservice":
            target = "D:/bdlrev/stubs/formationservice_patched.swf"
        elif low.startswith("/formation/") and stem == "mainpanel_res":
            target = "D:/bdlrev/stubs/formation_mainpanel_res.swf"
        elif low.startswith("/formationpanel/") and stem == "formationpanelservice":
            target = "D:/bdlrev/stubs/formationpanelservice_patched.swf"
        elif low.startswith("/vip/") and stem == "vipservice":
            target = "D:/bdlrev/stubs/vipservice_hooked.swf"
        elif low.startswith("/fengyaota/") and stem == "fengyaotaservice":
            target = "D:/bdlrev/stubs/fengyaota_service.swf"
        elif low.startswith("/materialuse/") and stem == "materialuse_service":
            target = "D:/bdlrev/stubs/materialuse_service_patched.swf"
        elif low.startswith("/petpackage/") and stem == "petpackage_service":
            target = "D:/bdlrev/stubs/petpackage_service_hooked.swf"
        elif low.startswith("/petpackage/") and stem == "petpackage_rreess":
            # rolled back to the original partner-panel resource: the patched
            # copy (quick-upgrade button removed) is kept under stubs/ but the
            # user wants the original version with its pet-preview animation.
            target = "D:/bdl/petpackage_rreess[1].swf"
        elif low.startswith("/petpackage/ext/") and stem == "gradequickly_res":
            # "快速升级" opens LevelBoostQuicklyPanel, whose resource is absent
            # from the dump; the loader spinner never cleared.  Serve a small
            # stub with the expected class + close button instead.
            target = "D:/bdlrev/stubs/gradequickly_res.swf"
        elif low.startswith("/item/") and re.fullmatch(r"view(?:1|2|86|88)", stem):
            # item/view<id> icon modules: the dump only ships view3; clones of
            # its macaron art under the missing class names live in stubs/.
            target = f"D:/bdlrev/stubs/item_{stem}.swf"
        elif low.startswith("/petelement/icon/") and stem in {
                "element11", "element15", "element19", "element27",
                "element31", "element35", "element39"}:
            target = f"D:/bdlrev/stubs/{stem}.swf"
        elif re.match(r"a\d{6}$", stem) and Path(f"D:/bdl/{stem}[1].swf").exists():
            # the dump holds both the album-only _B copy under others/a0 and
            # the real scene _C skin at the root; the root one carries the
            # body/head skin parts and the full walk grid.
            target = f"D:/bdl/{stem}[1].swf"
        elif low.startswith("/library/") and stem == "common":
            target = "D:/bdlrev/stubs/common_patched.swf"
        elif low.startswith("/searchmon/") and stem == "searchmon":
            target = "D:/bdlrev/stubs/searchmon_patched.swf"
        elif low.startswith("/baseservice/") and stem == "service":
            target = "D:/bdlrev/stubs/service_patched.swf"
        elif low.startswith("/login/") and stem == "loginservice":
            target = "D:/bdlrev/stubs/loginservice_seed.swf"
        elif stem == "play":
            target = "D:/bdlrev/stubs/play_keys.swf"
        elif (low.startswith("/battle/res/battlepet/ss_b/")
              and re.fullmatch(r"pet\d+_(1_1|1_2|2_1)", stem)):
            # Debug NPC pets whose race has no player sheet in the dump.  The
            # index sometimes holds a tiny placeholder for these; prefer the
            # portrait packed from the NPC model (or race 88 for race 4).
            pm = re.fullmatch(r"pet(\d+)_(1_1|1_2|2_1)", stem)
            race = int(pm.group(1)); suffix = pm.group(2)
            base = (NPC_PET_ART.get("alias") or {}).get(str(race))
            if base == race:
                target = f"D:/bdlrev/stubs/npcpets/npcpet_{race}.pkg"
            elif base:
                cand = INDEX.get(f"pet{base}_{suffix}")
                if cand and Path(cand).exists():
                    target = cand
                else:
                    for pack in ("1(1).pkg", "1(2).pkg"):
                        cand = f"D:/bdl/{pack}/pet{base}_{suffix}.pkg"
                        if Path(cand).exists():
                            target = cand
                            break
                    else:
                        target = None
            else:
                target = INDEX.get(stem)
        else:
            target = INDEX.get(stem)
        if target is None:
            if low.startswith("/battle/res/battlepeticon/") and low.endswith(".swf"):
                # Use the real peticon art whenever the dump has it (this is
                # what restored the original team icons).  For debug NPC pets
                # without a peticon, use the icon built from their portrait.
                # Anything else returns 404 so the client falls back to its own
                # original icon instead of showing the peticon100 (冠军飞毛腿)
                # art for every pet.
                micon = re.fullmatch(r"peticon(\d+)", stem)
                if micon:
                    race = int(micon.group(1))
                    for rname in (f"peticon{race}[1].swf", f"peticon{race}.swf"):
                        real = Path("D:/bdl/peticon") / rname
                        if real.exists():
                            data = real.read_bytes()
                            print(f"[http] pet icon real {path} -> "
                                  f"{rname} ({len(data)}b)")
                            return self._send(200, data, MIME[".swf"])
                    stub = Path(f"D:/bdlrev/stubs/peticons/{stem}.swf")
                    if stub.exists():
                        data = stub.read_bytes()
                        print(f"[http] pet icon generated {path} -> "
                              f"{stub.name} ({len(data)}b)")
                        return self._send(200, data, MIME[".swf"])
                    print(f"[http] pet icon missing (client fallback) {path}")
                    return self._send(404, b"not found", "text/plain")
                icon = INDEX.get(stem) or "D:/bdl/peticon/peticon100[1].swf"
                if Path(icon).exists():
                    data = Path(icon).read_bytes()
                    print(f"[http] pet icon fallback {path} -> "
                          f"{Path(icon).name} ({len(data)}b)")
                    return self._send(200, data, MIME[".swf"])
            if "/battle/" in low and low.endswith(".pkg"):
                # Debug NPC pets: the 29 races without a player sheet get a
                # portrait packed from their scene-NPC model (or race 88's
                # sheet for race 4).  Serve it for stand/action requests.
                pm = re.match(r"pet(\d+)_(1_1|1_2|2_1)$", stem)
                if pm:
                    race = int(pm.group(1)); suffix = pm.group(2)
                    base = (NPC_PET_ART.get("alias") or {}).get(str(race))
                    if base == race:
                        atlas = Path(f"D:/bdlrev/stubs/npcpets/npcpet_{race}.pkg")
                        if atlas.exists():
                            data = atlas.read_bytes()
                            print(f"[http] npc pet portrait {path} -> "
                                  f"{atlas.name} ({len(data)}b)")
                            return self._send(200, data, "application/octet-stream")
                    elif base:
                        for pack in ("1(1).pkg", "1(2).pkg"):
                            cand = Path(f"D:/bdl/{pack}/pet{base}_{suffix}.pkg")
                            if cand.exists():
                                data = _rewrite_pkg_image_path(cand.read_bytes(), stem)
                                print(f"[http] npc pet sheet alias {path} -> "
                                      f"pet{base}_{suffix}.pkg ({len(data)}b)")
                                return self._send(200, data, "application/octet-stream")
                # The dump only contains pet{avatar}_1_1 (near stand),
                # pet{avatar}_1_2 (near actions) and pet{avatar}_2_1 (far
                # stand); the far action sheet _2_2 is missing entirely, which
                # left the far team without a body.  Mirror the near action
                # sheet for the missing far one (the flip is done client-side).
                fb = _pet_sheet_fallback(stem)
                if fb is not None:
                    cache = Path("D:/bdlrev/data/battleres/mirror") / (stem + ".pkg")
                    if stem.endswith("_2_2") and cache.exists():
                        data = cache.read_bytes()
                    elif stem.endswith("_2_2"):
                        # far action sheet: alias the front stand so the far
                        # team never plays its back-view attack animation
                        data = _far_alias_pkg(Path(fb).read_bytes(), stem)
                        cache.parent.mkdir(parents=True, exist_ok=True)
                        cache.write_bytes(data)
                    else:
                        data = _rewrite_pkg_image_path(Path(fb).read_bytes(), stem)
                    print(f"[http] 200 pet sheet {path} -> "
                          f"{fb.split('/')[-1]} ({len(data)}b)")
                    return self._send(200, data, "application/octet-stream")
                print(f"[http] stub pkg {path}")
                return self._send(200, make_stub_pkg(stem),
                                  "application/octet-stream")
            if "/battle/" in low and low.endswith(".swf"):
                if "/battleeffect/swf/" in low:
                    # missing effect swf: reuse the real spark effect so the
                    # hit/ult still shows something instead of a blank clip
                    spark = INDEX.get("effectspark_red")
                    if spark and Path(spark).exists():
                        data = Path(spark).read_bytes()
                        print(f"[http] effect swf {path} -> spark ({len(data)}b)")
                        return self._send(200, data, MIME[".swf"])
                if "/battleskillicon/" in low:
                    # 门神's skill icons (4040089/5040089) are absent; use a
                    # real fire skill icon so the boss bar is not blank.
                    icon = INDEX.get("skillicon4030187")
                    if icon and Path(icon).exists():
                        data = Path(icon).read_bytes()
                        print(f"[http] skill icon {path} -> "
                              f"skillicon4030187.swf ({len(data)}b)")
                        return self._send(200, data, MIME[".swf"])
                print(f"[http] stub swf {path}")
                return self._send(200, ROOT_SWF, MIME[".swf"])
            # Missing optional service modules (trade/manual/shop...) otherwise
            # deadlock the download queue on repeated 404 retries.
            if low.endswith(".swf") and (
                "/trade/" in low or "/manual/" in low or "/shop/" in low
            ):
                print(f"[http] stub service swf {path}")
                return self._send(200, ROOT_SWF, MIME[".swf"])
            print(f"[http] 404 {path}")
            return self._send(404, b"not found", "text/plain")
        try:
            data = Path(target).read_bytes()
        except OSError as exc:
            print(f"[http] read fail {target}: {exc}")
            return self._send(404, b"not found", "text/plain")
        ext = Path(name).suffix.lower() or ".swf"
        print(f"[http] 200 {path} -> {target.split('/')[-1]} ({len(data)}b)")
        self._send(200, data, MIME.get(ext, "application/octet-stream"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8081)
    ap.add_argument("--host", default="0.0.0.0")
    a = ap.parse_args()
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    print(f"[http] serving http://127.0.0.1:{a.port}/  (assets from D:/bdl)")
    srv.serve_forever()


if __name__ == "__main__":
    main()
