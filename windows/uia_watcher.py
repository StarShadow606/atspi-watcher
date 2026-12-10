# -*- coding: utf-8 -*-
"""uia_watcher.py —— Windows UI Automation 版桌面事件监听框架。

atspi-watcher 的 Windows 移植：同样的思想
（读无障碍树 + 事件驱动 + 快照去重），底层换成 Windows 的 UI Automation（UIA）
与 MSAA WinEvent，不截图、不做 OCR。

用途
----
监听 Chromium / Electron / Win32 / UWP 应用的界面变化：
  - 从 UIA 树直接读结构化数据（控件类型、名称、AutomationId、文本）
  - WinEvent 事件驱动（SetWinEventHook），零轮询
  - 快照 + 消息 ID 指纹去重（窗口重绘会重放旧消息）

前提
----
1. 应用必须暴露无障碍树：
   - 原生 Win32 / UWP / WinUI：默认暴露
   - Chromium / Electron：需要 a11y 激活（--force-renderer-accessibility、
     屏幕阅读器运行、或应用自身调用 setAccessibilitySupportEnabled）。
     ⚠ 实测 QQ NT 9.9.38：登录窗口不暴露，登录进主界面后 a11y 才激活。
     先用 --dump 验证目标窗口是否可读，再跑监听。
2. 安装依赖：pip install uiautomation

用法
----
    # 读一次快照
    python uia_watcher.py --pid 1234 --containers 消息列表 --dump

    # 持续监听（事件驱动）
    python uia_watcher.py --pid 1234 --containers 消息列表

    # 用窗口标题找（窗口无标题时用 --pid）
    python uia_watcher.py --title QQ --containers 会话列表

坑（见 README）
----
1. Electron 应用默认不暴露无障碍树，登录态切换后才会激活
2. 登录窗口是空壳，主界面才可读
3. 图片/表情只有 ImageControl 占位，读不到画面 → 按需截图 + 视觉
4. 合并转发只给预览（fwd-content），展开后才有全部
5. 窗口重绘会重放旧消息 → 用行 AutomationId（消息 ID）去重
"""
from __future__ import annotations

import ctypes
import json
import sys
import time
from ctypes import wintypes
from typing import Any, Callable

import uiautomation as auto

# ============================================================
# Win32 封装
# ============================================================

user32 = ctypes.windll.user32

WINEVENTPROC = ctypes.WINFUNCTYPE(
    None,
    wintypes.HANDLE,   # HWINEVENTHOOK
    wintypes.DWORD,    # event
    wintypes.HWND,     # hwnd
    wintypes.LONG,     # idObject
    wintypes.LONG,     # idChild
    wintypes.DWORD,    # idEventThread
    wintypes.DWORD,    # dwmsEventTime
)

_EWPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

EVENT_OBJECT_CREATE = 0x8000
EVENT_OBJECT_DESTROY = 0x8001
EVENT_OBJECT_SHOW = 0x8002
EVENT_OBJECT_HIDE = 0x8003
EVENT_OBJECT_REORDER = 0x8004
EVENT_OBJECT_NAMECHANGE = 0x800C
EVENT_OBJECT_VALUECHANGE = 0x800E
WINEVENT_OUTOFCONTEXT = 0x0000


def enum_visible_windows() -> list[tuple[int, str, str]]:
    """枚举所有可见顶层窗口，返回 [(hwnd, class, title)]。"""
    out: list[tuple[int, str, str]] = []

    @_EWPROC
    def cb(hwnd, lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        cls = ctypes.create_unicode_buffer(128)
        title = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls, 128)
        user32.GetWindowTextW(hwnd, title, 256)
        out.append((int(hwnd), cls.value, title.value))
        return True

    user32.EnumWindows(cb, 0)
    return out


def find_window(
    pid: int | None = None,
    title: str | None = None,
    class_name: str | None = None,
) -> int:
    """按 pid / 标题 / 类名找最合适的可见顶层窗口，返回 hwnd（找不到返回 0）。"""
    candidates = []
    for hwnd, cls, text in enum_visible_windows():
        if pid is not None:
            p = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
            if p.value != pid:
                continue
        if title and title.lower() not in text.lower():
            continue
        if class_name and cls != class_name:
            continue
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        area = max(0, rect.right - rect.left) * max(0, rect.bottom - rect.top)
        candidates.append((area, hwnd))
    if not candidates:
        return 0
    candidates.sort(reverse=True)
    return candidates[0][1]


# ============================================================
# 节点工具
# ============================================================

def _clean_text(s: str | None) -> str:
    """去掉对象替换符和空白。"""
    return (s or "").replace("\ufffc", "").strip()


def _row_texts(row: Any, max_depth: int = 8) -> list[str]:
    """递归收集一行内部的所有非空文本（去重保序）。

    行内层级通常 6~8 层（消息 → 气泡 → 内容 → 图片/文本），
    深度太浅会漏掉图片占位和正文。
    """
    seen: set[str] = set()
    out: list[str] = []

    def walk(node: Any, depth: int) -> None:
        if depth > max_depth:
            return
        try:
            name = _clean_text(node.Name)
        except Exception:
            return
        if name and name not in seen:
            seen.add(name)
            out.append(name)
        try:
            kids = node.GetChildren()
        except Exception:
            return
        for k in kids:
            walk(k, depth + 1)

    walk(row, 0)
    return out


def should_use_vision(
    texts: list[str],
    last_idx: int = -1,
    window: int = 8,
    card_markers: tuple = ("聊天记录", "卡片", "视频", "小程序", "链接"),
    image_markers: tuple = ("图片", "[图片]", "[动画表情]", "[表情包]"),
    is_self: bool = False,
) -> str | None:
    """判断最后一条是否需要「截图 + 视觉模型」补充。

    UIA 能读文本和结构标记，但读不到：
      - 卡片/视频的缩略图（只能看到标题和播放量）
      - 图片/表情的画面内容（只有占位符）
      - 引用框里的缩略图

    返回 "card" / "image" / None。
    """
    if is_self:
        return None
    if not texts:
        return None
    if last_idx < 0:
        last_idx = len(texts) - 1
    if last_idx >= len(texts):
        return None

    last = (texts[last_idx] or "").strip()
    tail = [(t or "").strip() for t in texts[max(0, last_idx - window): last_idx + 1]]

    if any(m in t for t in tail for m in card_markers):
        return "card"
    if last in image_markers or any(last.startswith(m) for m in image_markers):
        return "image"
    return None


# ============================================================
# 主监听器
# ============================================================

class UiaWatcher:
    """Windows UIA 事件监听器（API 形状对齐 atspi_watcher.AtspiWatcher）。

    用法：
        watcher = UiaWatcher(
            pid=1234,                        # 目标进程
            containers=["消息列表"],          # 关心的容器名（Pane 名字）
            on_change=my_callback,           # 变化回调
        )
        watcher.run()                        # 阻塞监听
    """

    def __init__(
        self,
        pid: int | None = None,
        hwnd: int | None = None,
        title: str | None = None,
        containers: list[str] | None = None,
        on_change: Callable[[dict], None] | None = None,
        item_class: str | None = None,
        max_depth: int = 25,
        debounce: float = 0.25,
    ):
        self.pid = pid
        self.hwnd = hwnd or 0
        self.title = title
        self.containers = list(containers or ["消息列表"])
        # 行选择器：None = 容器的直接子节点；给了类名则递归找 class 含该串的节点。
        # QQ 的消息行在 ml-root → ml-list → ml-item，需传 "ml-item"。
        self.item_class = item_class
        self.on_change = on_change
        self.max_depth = max_depth
        self._debounce = debounce
        self._last_snapshot: dict[str, str] = {}
        self._dirty = False
        self._last_evt = 0.0
        self._running = False
        self._hook = None
        self._cb = None
        self._resolve_window()

    # ---------- 定位 ----------

    def _resolve_window(self) -> None:
        if not self.hwnd:
            self.hwnd = find_window(pid=self.pid, title=self.title)
        if self.hwnd:
            p = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(self.hwnd, ctypes.byref(p))
            self.pid = p.value

    def find_app(self) -> Any | None:
        """返回目标窗口的 UIA 元素（找不到返回 None）。"""
        if not self.hwnd:
            return None
        try:
            return auto.ControlFromHandle(self.hwnd)
        except Exception:
            return None

    def find_container(self, name: str) -> Any | None:
        """在窗口子树里找名字匹配的容器（通常是 PaneControl）。"""
        root = self.find_app()
        if root is None:
            return None

        def walk(node: Any, depth: int) -> Any | None:
            if depth > self.max_depth:
                return None
            try:
                if node.ControlTypeName == "PaneControl" and name in (node.Name or ""):
                    return node
            except Exception:
                pass
            try:
                kids = node.GetChildren()
            except Exception:
                return None
            for k in kids:
                hit = walk(k, depth + 1)
                if hit is not None:
                    return hit
            return None

        return walk(root, 0)

    # ---------- 读取 ----------

    def read_container_rows(self, name: str) -> list[dict]:
        """读容器结构：每行返回 {id, name, text, texts}。

        行 = self.item_class 为 None 时取容器的直接子节点；
        否则递归找 ClassName 包含 item_class 的节点（QQ 的行是容器的孙子）。
        id 是 AutomationId：QQ/Chromium 系应用在这里放的是消息 ID，可用于去重。
        """
        box = self.find_container(name)
        if box is None:
            return []

        if self.item_class:
            items = []

            def walk(node: Any, depth: int) -> None:
                if depth > self.max_depth:
                    return
                try:
                    cls = node.ClassName or ""
                except Exception:
                    return
                if self.item_class in cls:
                    items.append(node)
                    return
                try:
                    kids = node.GetChildren()
                except Exception:
                    return
                for k in kids:
                    walk(k, depth + 1)

            walk(box, 0)
        else:
            try:
                items = box.GetChildren()
            except Exception:
                return []

        rows = []
        for item in items:
            try:
                aid = item.AutomationId or ""
                nm = _clean_text(item.Name)
            except Exception:
                continue
            texts = _row_texts(item)
            rows.append({"id": aid, "name": nm, "text": "\n".join(texts), "texts": texts})
        return rows

    def read_container(self, name: str) -> list[str]:
        """读容器里每行的文本（一行一个条目）。"""
        return [row["text"] for row in self.read_container_rows(name)]

    def read_all_texts(self, name: str, max_depth: int = 8) -> list[str]:
        """读容器里的**全部**文本（不受可视区限制）。

        和 Linux 版一样：滚动列表在无障碍树里暴露的是整个数据集，
        不是屏幕上那一屏。
        """
        box = self.find_container(name)
        if box is None:
            return []
        out = []
        for t in _row_texts(box, max_depth):
            if t and t != name:
                out.append(t)
        return out

    def fingerprint_row(self, name: str, row_index: int = 0) -> str:
        """给容器某一行算「稳定指纹」（消息 ID + 文本）。

        窗口重绘时应用会销毁重建整个列表，重建后的「最后一行」还是旧内容。
        用 ID（AutomationId）+ 文本组合判断「变没变」。
        """
        rows = self.read_container_rows(name)
        if not rows or row_index >= len(rows):
            return ""
        row = rows[row_index]
        return "|".join([row.get("id", "")] + [t for t in (row.get("texts") or [])[:2]])

    def snapshot(self) -> dict[str, str]:
        """所有关心容器的内容指纹（用于 diff）。"""
        result = {}
        for name in self.containers:
            try:
                result[name] = "\n".join(self.read_container(name))
            except Exception:
                result[name] = ""
        return result

    # ---------- 事件 ----------

    def run(self) -> None:
        """阻塞监听（WinEvent 事件驱动 + 消息泵，零轮询）。"""
        self._resolve_window()
        if not self.hwnd:
            raise RuntimeError("找不到目标窗口（用 --pid/--title 指定）")

        self._last_snapshot = self.snapshot()
        self._dirty = False
        self._last_evt = 0.0
        self._running = True

        @WINEVENTPROC
        def _cb(hook, event, hwnd, idobj, idchild, thread, mstime):
            self._dirty = True
            self._last_evt = time.time()
            return None

        self._cb = _cb
        self._hook = user32.SetWinEventHook(
            EVENT_OBJECT_CREATE,
            EVENT_OBJECT_VALUECHANGE,
            0,
            _cb,
            self.pid or 0,
            0,
            WINEVENT_OUTOFCONTEXT,
        )
        if not self._hook:
            raise RuntimeError("SetWinEventHook 失败")

        msg = wintypes.MSG()
        try:
            while self._running:
                while user32.PeekMessageW(ctypes.byref(msg), 0, 0, 0, 1):
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
                if self._dirty and (time.time() - self._last_evt) >= self._debounce:
                    self._dirty = False
                    snap = self.snapshot()
                    changed = {
                        k: v for k, v in snap.items()
                        if self._last_snapshot.get(k) != v
                    }
                    if changed:
                        self._last_snapshot.update(snap)
                        if self.on_change:
                            self.on_change(changed)
                time.sleep(0.02)
        finally:
            if self._hook:
                user32.UnhookWinEvent(self._hook)
                self._hook = None
            self._running = False

    def stop(self) -> None:
        self._running = False


# ============================================================
# 命令行入口
# ============================================================

if __name__ == "__main__":
    import argparse

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Windows UIA 事件监听演示")
    parser.add_argument("--pid", type=int, help="目标进程 PID")
    parser.add_argument("--hwnd", type=int, help="目标窗口 HWND")
    parser.add_argument("--title", help="窗口标题关键字")
    parser.add_argument("--containers", default="消息列表,会话列表", help="容器名，逗号分隔")
    parser.add_argument("--item-class", default=None,
                        help="行选择器：Class 含该串的节点才是行（QQ 用 ml-item）")
    parser.add_argument("--dump", action="store_true", help="只读一次快照就退出")
    args = parser.parse_args()

    containers = [c.strip() for c in args.containers.split(",") if c.strip()]
    watcher = UiaWatcher(
        pid=args.pid, hwnd=args.hwnd, title=args.title,
        containers=containers, item_class=args.item_class,
    )

    if not watcher.hwnd:
        sys.exit("找不到窗口：用 --pid / --hwnd / --title 指定")

    print(f"[uia] 窗口: hwnd={watcher.hwnd} pid={watcher.pid}")

    if args.dump:
        for name in containers:
            rows = watcher.read_container_rows(name)
            print(f"\n=== {name} ({len(rows)} 行) ===")
            for row in rows:
                print(json.dumps(row, ensure_ascii=False))
    else:
        def on_change(changed):
            print(f"[{time.strftime('%H:%M:%S')}] 变化:")
            for k, v in changed.items():
                print(f"  {k}: {v[:200]}")

        watcher.on_change = on_change
        print(f"[uia] 监听中（{containers}）…")
        watcher.run()
