# -*- coding: utf-8 -*-
"""妖怪手机（超凡巴迪龙）PC 单机版启动器（Flash Player 32 投影器 + 本地服务，960x600 桌面版）。

作者 QQ：1196350641 · 游戏免费 · 禁倒卖 · 请勿付费购买
"""
import os
import shutil
import socket
import subprocess
import sys
import time

APP = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(APP)
NO_WAIT = "--no-wait" in sys.argv
DATA_EXT = os.environ.get("BDL_DATA_DIR")
OFFICIAL_REPO = "https://github.com/fcfendou/bdl-pc"
NOTICE_MARKERS = ("1196350641", "游戏免费", "禁倒卖", "请勿付费购买")


def verify_notice():
    """启动前校验作者信息与反倒卖声明（LICENSE / 说明.txt）。
    本作品免费开源，严禁倒卖；若声明被删除或篡改则拒绝启动。"""
    candidates = [
        os.path.join(ROOT, "LICENSE"),
        os.path.join(ROOT, "授权协议.txt"),
        os.path.join(ROOT, "说明.txt"),
        os.path.join(ROOT, "README.md"),
    ]
    for path in candidates:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        if all(m in text for m in NOTICE_MARKERS):
            return True, path
    return False, ""


def prepare_data_dir():
    """单文件 exe 运行时把存档放到 LocalAppData，避免解压目录变化丢档；
    升级版本时把包内新的静态资源（战斗背景 battleres 等）同步过去，保留存档。"""
    if not DATA_EXT:
        return
    parent = os.path.dirname(DATA_EXT)
    if parent:
        os.makedirs(parent, exist_ok=True)
    src = os.path.join(APP, "data")
    ver = os.environ.get("PC_APP_VERSION", "")
    marker = os.path.join(DATA_EXT, ".data-version")
    if not os.path.isdir(DATA_EXT):
        if os.path.isdir(src):
            shutil.copytree(src, DATA_EXT)
        else:
            os.makedirs(DATA_EXT, exist_ok=True)
        if ver:
            with open(marker, "w", encoding="utf-8") as f:
                f.write(ver)
        return
    if not os.path.isdir(src):
        return
    if ver:
        try:
            if open(marker, encoding="utf-8").read().strip() == ver:
                return
        except OSError:
            pass
    skip = {"player_state.json", "battle_state.json", "last_error.json",
            "avatar_override.json", "outfit_override.json"}
    for name in os.listdir(src):
        if name in skip or name.startswith("player_state."):
            continue
        s = os.path.join(src, name)
        d = os.path.join(DATA_EXT, name)
        try:
            if os.path.isdir(s):
                shutil.copytree(s, d, dirs_exist_ok=True)
            else:
                shutil.copyfile(s, d)
        except OSError as exc:
            print("同步数据文件失败:", name, exc)
    if ver:
        with open(marker, "w", encoding="utf-8") as f:
            f.write(ver)


def python_exe():
    bundled = os.path.join(ROOT, "runtime", "python.exe")
    if os.path.isfile(bundled):
        return bundled
    return sys.executable


def start(exe, script, *args):
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    env = os.environ.copy()
    if DATA_EXT:
        env["BDL_DATA_DIR"] = DATA_EXT
    return subprocess.Popen(
        [exe, os.path.join(APP, "pc_bootstrap.py"), script, *args],
        cwd=APP,
        creationflags=flags,
        env=env,
    )


def wait_port(port, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        s = socket.socket()
        s.settimeout(0.4)
        try:
            s.connect(("127.0.0.1", port))
            s.close()
            return True
        except OSError:
            time.sleep(0.2)
        finally:
            try:
                s.close()
            except OSError:
                pass
    return False


def prepare_auto_login():
    """Write the auto-login shared object into Flash Player's storage."""
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return
    so_root = os.path.join(appdata, "Macromedia", "Flash Player", "#SharedObjects")
    sol = os.path.join(APP, "aobiso_template.sol")
    first = os.path.join(APP, "is_show_first_scan.sol")
    if not (os.path.isfile(sol) and os.path.isfile(first) and os.path.isdir(so_root)):
        return
    try:
        for name in os.listdir(so_root):
            base = os.path.join(so_root, name)
            if not os.path.isdir(base):
                continue
            shutil.copyfile(sol, os.path.join(base, "aobiso.sol"))
            shutil.copyfile(first, os.path.join(base, "is_show_first_scan.sol"))
            sub = os.path.join(base, "127.0.0.1")
            os.makedirs(sub, exist_ok=True)
            shutil.copyfile(sol, os.path.join(sub, "aobiso.sol"))
            shutil.copyfile(first, os.path.join(sub, "is_show_first_scan.sol"))
    except Exception as e:
        print("自动登录存档写入失败（可在登录页手动登录）：", e)


def main():
    if not os.environ.get("PC_LAUNCHER_BANNER"):
        print("=" * 60)
        print("妖怪手机（超凡巴迪龙）· PC 单机版")
        print("作者 QQ：1196350641")
        print("本作品游戏免费 · 禁倒卖 · 请勿付费购买")
        print("=" * 60)
    print("官方免费仓库：%s" % OFFICIAL_REPO)
    ok, notice_path = verify_notice()
    if not ok:
        print("-" * 60)
        print("启动已阻止：未找到合法的作者声明 / 反倒卖协议（LICENSE、说明.txt）。")
        print("本作品完全免费，禁止倒卖、付费下载、付费群、付费网盘与任何商业售卖。")
        print("请从官方仓库免费下载完整版本：%s" % OFFICIAL_REPO)
        print("作者 QQ：1196350641")
        print("-" * 60)
        if not NO_WAIT:
            try:
                input("按回车键退出...")
            except EOFError:
                pass
        return 1
    exe = python_exe()
    flash = os.path.join(ROOT, "flash", "flashplayer_32_sa.exe")
    try:
        prepare_data_dir()
    except Exception as exc:
        print("准备外部存档目录失败（将使用包内数据目录）：", exc)
    procs = []
    procs.append(start(exe, "http_server.py"))
    procs.append(start(exe, "game_server.py", "--host", "127.0.0.1", "--port", "9339"))
    procs.append(start(exe, "policy843.py"))

    if not wait_port(8081) or not wait_port(9339):
        print("本地服务启动失败（8081 / 9339 未监听）。")
        return 1
    wait_port(843, 3)
    time.sleep(0.5)
    prepare_auto_login()

    if not os.path.isfile(flash):
        print("缺少 flash/flashplayer_32_sa.exe")
        return 1
    subprocess.Popen([flash, "http://127.0.0.1:8081/start.swf"], cwd=os.path.dirname(flash))
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    # 全屏/放大快捷键：F11 切换全屏放大与窗口
    try:
        subprocess.Popen([exe, os.path.join(APP, "fullscreen_helper.py")], cwd=APP,
                         creationflags=flags)
    except Exception:
        pass
    time.sleep(6)
    try:
        subprocess.call([exe, os.path.join(APP, "resize_flash.py"), "--wait"],
                        creationflags=flags)
    except Exception:
        pass

    print("妖怪手机 PC 单机版已启动（Flash Player 桌面版 960x560）。")
    print("窗口已自动调整为完整显示游戏画面；按 F11 切换全屏放大 / 还原窗口。")
    if NO_WAIT:
        return 0
    try:
        input("\n游戏运行中，按回车键退出并关闭服务...\n")
    except EOFError:
        pass
    finally:
        for p in procs:
            try:
                p.terminate()
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
