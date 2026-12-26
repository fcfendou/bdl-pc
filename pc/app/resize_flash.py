# -*- coding: utf-8 -*-
"""把 Flash Player 32 投影器窗口调整为完整显示游戏内容，并居中。

关键点：
- Flash Player 32 投影器是 DPI-unaware 的，在 125%/150%/175% 缩放屏幕上会把
  960×560 的舞台按系统缩放倍率放大绘制（例如 150% → 1440×840 物理像素）。
  所以窗口客户区必须按系统缩放倍率同步放大，否则只会显示左上角一部分内容。
- 调整完尺寸后发送 Flash Player 菜单命令「查看 → 显示全部」（WM_COMMAND 20034），
  让舞台按窗口等比缩放，保证任何分辨率/缩放下都完整显示、不裁切、不留白边。
- 去掉最大化按钮和可拉伸边框，避免用户误最大化后内容停在左上角出现大片白边。
（全屏放大由 fullscreen_helper.py 监听 F11 实现。）
"""
import ctypes
import sys
import time
from ctypes import wintypes

user32 = ctypes.windll.user32
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
except Exception:
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass

TITLE = "妖怪手机PC单机版 - 作者QQ1196350641 - 游戏免费 禁倒卖 请勿付费购买"
STAGE_W, STAGE_H = 960, 560
WM_COMMAND = 0x0111
CMD_SHOW_ALL = 20034  # Flash Player 查看 → 显示全部


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def setup_argtypes():
    user32.FindWindowW.restype = wintypes.HWND
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.GetWindowLongPtrW.restype = ctypes.c_longlong
    user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_longlong]
    try:
        user32.GetDpiForSystem.restype = ctypes.c_uint
        user32.GetDpiForSystem.argtypes = []
    except Exception:
        pass


def system_scale():
    try:
        dpi = user32.GetDpiForSystem()
        if dpi and dpi >= 96:
            return dpi / 96.0
    except Exception:
        pass
    try:
        gdi32 = ctypes.windll.gdi32
        gdi32.GetDeviceCaps.argtypes = [wintypes.HDC, ctypes.c_int]
        hdc = user32.GetDC(0)
        dpi = gdi32.GetDeviceCaps(hdc, 88)  # LOGPIXELSX
        user32.ReleaseDC(0, hdc)
        if dpi and dpi >= 96:
            return dpi / 96.0
    except Exception:
        pass
    return 1.0


def find_flash(timeout=0.0):
    end = time.time() + timeout
    while True:
        hits = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def cb(hwnd, _):
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                if "Adobe Flash Player" in buf.value or "妖怪手机PC单机版" in buf.value:
                    r = wintypes.RECT()
                    user32.GetWindowRect(hwnd, ctypes.byref(r))
                    if r.right > r.left and r.bottom > r.top:
                        hits.append(hwnd)
            return True

        user32.EnumWindows(cb, 0)
        if hits:
            return hits[0]
        if time.time() >= end:
            return 0
        time.sleep(0.4)


def work_area(hwnd):
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    mon = user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
    if mon and user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
        return mi.rcWork
    return wintypes.RECT(0, 0, user32.GetSystemMetrics(0), user32.GetSystemMetrics(1))


def measure(hwnd):
    wr = wintypes.RECT()
    cr = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(wr))
    user32.GetClientRect(hwnd, ctypes.byref(cr))
    return wr, cr


def send_show_all(hwnd):
    """发送 Flash Player「查看 → 显示全部」，让内容等比铺满窗口。"""
    try:
        user32.PostMessageW(hwnd, WM_COMMAND, CMD_SHOW_ALL, 0)
    except Exception:
        pass


def main() -> int:
    setup_argtypes()
    wait_arg = "--wait" in sys.argv
    hwnd = find_flash(60.0 if wait_arg else 0.0)
    if not hwnd:
        print("no flash window")
        return 1
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    time.sleep(0.15)

    # 去掉最大化/拉伸边框，防止误最大化造成白边
    try:
        style = user32.GetWindowLongPtrW(hwnd, -16)  # GWL_STYLE
        style = style & ~0x00010000 & ~0x00040000  # WS_MAXIMIZEBOX / WS_THICKFRAME
        user32.SetWindowLongPtrW(hwnd, -16, style)
    except Exception:
        pass

    wr, cr = measure(hwnd)
    fw = (wr.right - wr.left) - cr.right
    fh = (wr.bottom - wr.top) - cr.bottom
    if fw < 0 or fw > 200:
        fw = 12
    if fh < 0 or fh > 200:
        fh = 86

    work = work_area(hwnd)
    work_w = work.right - work.left
    work_h = work.bottom - work.top

    scale = system_scale()
    # 默认窗口物理客户区：跟随系统缩放（上限 1.5 倍原生大小，避免占满桌面）
    want = min(max(1.0, scale), 1.5)
    fit = min((work_w - fw) / float(STAGE_W), (work_h - fh) / float(STAGE_H))
    if fit < want:
        want = max(0.5, fit)
    cw = int(round(STAGE_W * want))
    ch = int(round(STAGE_H * want))
    ww = cw + fw
    wh = ch + fh
    x = work.left + max(0, (work_w - ww) // 2)
    y = work.top + max(0, (work_h - wh) // 2)
    user32.SetWindowPos(hwnd, 0, x, y, ww, wh, 0x0004 | 0x0010 | 0x0020)  # NOZORDER|NOACTIVATE|FRAMECHANGED
    user32.SetWindowTextW(hwnd, TITLE)
    time.sleep(0.1)
    send_show_all(hwnd)
    wr2, cr2 = measure(hwnd)
    print("resized", hwnd, "client", cr2.right, cr2.bottom,
          "window", wr2.left, wr2.top, wr2.right - wr2.left, wr2.bottom - wr2.top,
          "scale", round(scale, 3))
    return 0


if __name__ == "__main__":
    sys.exit(main())
