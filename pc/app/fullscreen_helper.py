# -*- coding: utf-8 -*-
"""全屏/放大快捷键：按 F11 在窗口模式与全屏放大模式之间切换。

- 窗口模式：由 resize_flash.py 调整好的完整游戏窗口（960×560 等比放大）。
- 全屏模式：去掉标题栏/边框，铺满当前显示器（按 960:560 比例居中，不留白边），
  并发送 Flash Player「查看 → 显示全部」让游戏画面等比缩放到全屏。
- 再按 F11 恢复原窗口位置和大小。

本脚本由 play_pc.py 在启动 Flash Player 后以独立进程运行，不占用控制台，
按 F11 无需游戏窗口处于焦点（全局热键检测）。
"""
import ctypes
import time
from ctypes import wintypes

user32 = ctypes.windll.user32
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass

STAGE_W, STAGE_H = 960, 560
VK_F11 = 0x7A
WM_COMMAND = 0x0111
CMD_SHOW_ALL = 20034
HWND_TOPMOST = wintypes.HWND(-1)
HWND_NOTOPMOST = wintypes.HWND(-2)
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_SHOWWINDOW = 0x0040


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def setup_argtypes():
    user32.FindWindowW.restype = wintypes.HWND
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.GetWindowLongPtrW.restype = ctypes.c_longlong
    user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_longlong]
    user32.MonitorFromWindow.restype = wintypes.HMONITOR
    user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]


def find_flash():
    return user32.FindWindowW(None, "妖怪手机PC单机版 - 作者QQ1196350641 - 游戏免费 禁倒卖 请勿付费购买") or \
        user32.FindWindowW(None, "Adobe Flash Player 32")


def monitor_rect(hwnd):
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    mon = user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
    if mon and user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
        return mi.rcMonitor
    return wintypes.RECT(0, 0, user32.GetSystemMetrics(0), user32.GetSystemMetrics(1))


def show_all(hwnd):
    try:
        user32.PostMessageW(hwnd, WM_COMMAND, CMD_SHOW_ALL, 0)
    except Exception:
        pass


def enter_fullscreen(hwnd):
    wr = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(wr))
    old_style = user32.GetWindowLongPtrW(hwnd, -16)
    old_rect = (wr.left, wr.top, wr.right - wr.left, wr.bottom - wr.top)

    mon = monitor_rect(hwnd)
    mw, mh = mon.right - mon.left, mon.bottom - mon.top
    # 按 960:560（12:7）比例放进显示器，居中；两侧或上下留极窄黑边也不拉伸变形
    if mw * STAGE_H >= mh * STAGE_W:
        h = mh
        w = int(round(mh * STAGE_W / float(STAGE_H)))
    else:
        w = mw
        h = int(round(mw * STAGE_H / float(STAGE_W)))
    x = mon.left + (mw - w) // 2
    y = mon.top + (mh - h) // 2

    borderless = (old_style & ~0x00C00000 & ~0x00040000 & ~0x00010000 & ~0x00020000) | 0x80000000 | 0x10000000
    user32.SetWindowLongPtrW(hwnd, -16, borderless)
    user32.SetWindowPos(hwnd, HWND_TOPMOST, x, y, w, h,
                        SWP_FRAMECHANGED | SWP_SHOWWINDOW)
    user32.ShowWindow(hwnd, 9)
    try:
        user32.SetForegroundWindow(hwnd)
    except Exception:
        pass
    time.sleep(0.15)
    show_all(hwnd)
    time.sleep(0.8)
    show_all(hwnd)
    return hwnd, old_style, old_rect


def exit_fullscreen(state):
    hwnd, old_style, old_rect = state
    user32.SetWindowLongPtrW(hwnd, -16, old_style)
    user32.SetWindowPos(hwnd, HWND_NOTOPMOST, old_rect[0], old_rect[1], old_rect[2], old_rect[3],
                        SWP_FRAMECHANGED | SWP_SHOWWINDOW)
    time.sleep(0.15)
    show_all(hwnd)
    time.sleep(0.4)
    show_all(hwnd)


def main():
    setup_argtypes()
    fullscreen_state = None
    last_seen = time.time()
    while True:
        hwnd = find_flash()
        now = time.time()
        if not hwnd:
            if now - last_seen > 1.5:
                break
            time.sleep(0.08)
            continue
        last_seen = now
        down = bool(user32.GetAsyncKeyState(VK_F11) & 0x8000)
        if down:
            try:
                if fullscreen_state is None:
                    fullscreen_state = enter_fullscreen(hwnd)
                else:
                    exit_fullscreen(fullscreen_state)
                    fullscreen_state = None
            except Exception:
                fullscreen_state = None
            # 等按键松开，避免连续触发
            while user32.GetAsyncKeyState(VK_F11) & 0x8000:
                time.sleep(0.03)
        time.sleep(0.05)


if __name__ == "__main__":
    main()
