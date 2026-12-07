# -*- coding: utf-8 -*-
"""atspi_watcher.py —— 基于 Linux AT-SPI 的通用桌面应用事件监听框架。

用途
----
监听 Chromium/GTK 系应用的界面变化（不依赖截图或 OCR）：
  - 应用注册到 AT-SPI 后，界面变化会以 D-Bus 事件推送
  - 从无障碍树直接读结构化数据（控件名、文本、树结构）
  - 事件驱动，零轮询

前提
----
1. 应用必须启用无障碍接口：
   Chromium 系：启动参数 --force-renderer-accessibility
                或环境变量 ACCESSIBILITY_ENABLED=1
   GTK：默认开启（GTK4），GTK3 需 GTK_MODULES=gail:atk-bridge
2. 需要 python3-pyatspi（Ubuntu: apt install python3-pyatspi gir1.2-atspi-2.0）

坑（见 docs/atspi-guide.md）
----
1. a11y 总线不在 /run/user/$UID，而在 $XDG_RUNTIME_DIR/at-spi/bus_$DISPLAY
2. 应用重启后事件订阅失效（需重连或 BindsTo）
3. pyatspi 的迭代器只返回第一个子节点（必须用 childCount + node[i]）
4. 文本里可能有 U+FFFC（对象替换符），要过滤
"""
from __future__ import annotations

import json
import os
import time
from typing import Any, Callable

import pyatspi


def find_accessibility_bus() -> str:
    """定位当前会话的 AT-SPI 总线地址。

    Chromium 系应用通常把总线放在 $XDG_RUNTIME_DIR/at-spi/bus_$DISPLAY，
    而不是用户会话总线。找不到时回退到 DBUS_SESSION_BUS_ADDRESS。
    """
    candidates = []
    xdg = os.environ.get("XDG_RUNTIME_DIR", "")
    display = os.environ.get("DISPLAY", ":0").lstrip(":")
    if xdg:
        candidates.append(os.path.join(xdg, "at-spi", f"bus_{display}"))
        candidates.append(os.path.join(xdg, "at-spi", "bus"))
    candidates.append("/run/user/1000/at-spi/bus_0")
    for p in candidates:
        if os.path.exists(p):
            return f"unix:path={p}"
    return os.environ.get("DBUS_SESSION_BUS_ADDRESS", "")


def _clean_text(s: str | None) -> str:
    """去掉 U+FFFC（对象替换符）和空白。"""
    return (s or "").replace("\ufffc", "").strip()


class AccessibleNode:
    """无障碍树节点的轻量包装（规避 pyatspi 迭代器只给第一个子节点的坑）。"""

    def __init__(self, raw: Any):
        self.raw = raw

    @property
    def role(self) -> str:
        try:
            return self.raw.get_role_name() or ""
        except Exception:
            return ""

    @property
    def name(self) -> str:
        try:
            return _clean_text(self.raw.name)
        except Exception:
            return ""

    @property
    def child_count(self) -> int:
        try:
            return self.raw.childCount
        except Exception:
            return 0

    def children(self):
        """逐个子节点（必须用索引访问，迭代器不可靠）。"""
        for i in range(self.child_count):
            try:
                yield AccessibleNode(self.raw[i])
            except Exception:
                continue

    def texts(self, max_depth: int = 6) -> list[str]:
        """递归收集子树里的所有非空文本（去重保序）。"""
        seen: set[str] = set()
        out: list[str] = []

        def walk(node: "AccessibleNode", depth: int):
            if depth > max_depth:
                return
            for t in (node.name, self._node_text(node)):
                if t and t not in seen:
                    seen.add(t)
                    out.append(t)
            for c in node.children():
                walk(c, depth + 1)

        walk(self, 0)
        return out

    @staticmethod
    def _node_text(node: "AccessibleNode") -> str:
        try:
            ti = node.raw.queryText()
            if ti and ti.characterCount > 0:
                return _clean_text(ti.getText(0, min(200, ti.characterCount)))
        except Exception:
            pass
        return ""

    def find(self, predicate: Callable[["AccessibleNode"], bool], max_depth: int = 18):
        """深度优先找第一个匹配的节点。"""
        if predicate(self):
            return self
        if max_depth <= 0:
            return None
        for c in self.children():
            hit = c.find(predicate, max_depth - 1)
            if hit:
                return hit
        return None


def should_use_vision(
    texts: list[str],
    last_idx: int = -1,
    window: int = 8,
    card_markers: tuple = ("卡片", "卡片消息", "视频", "小程序", "链接"),
    image_markers: tuple = ("[图片]", "图片", "[动画表情]", "[表情包]"),
    is_self: bool = False,
) -> str | None:
    """判断最后一条是否需要「截图 + 视觉模型」补充。

    AT-SPI 能读文本和结构标记，但读不到：
      - 卡片/视频的缩略图（只能看到标题和播放量）
      - 图片/表情的画面内容（只有占位符）
      - 引用框里的缩略图

    所以按需调用视觉模型，而不是每条消息都调：

    ```python
    texts = watcher.read_all_texts("消息列表")
    need = should_use_vision(texts, len(texts) - 1)
    if need:
        shot = watcher.screenshot()
        desc = vision_model(shot)      # 你自己的视觉模型调用
        text = f"[视觉:{need}] {desc} | {text}"
    ```

    返回 "card" / "image" / None。
    """
    if is_self:
        return None          # 自己发的不需要看图
    if not texts:
        return None
    if last_idx < 0:
        last_idx = len(texts) - 1
    if last_idx >= len(texts):
        return None

    last = (texts[last_idx] or "").strip()
    tail = [(t or "").strip() for t in texts[max(0, last_idx - window):last_idx + 1]]

    if any(m in t for t in tail for m in card_markers):
        return "card"
    if last in image_markers or any(last.startswith(m) for m in image_markers):
        return "image"
    return None


class AtspiWatcher:
    """通用 AT-SPI 事件监听器。

    用法：
        watcher = AtspiWatcher(
            app_name="YourApp",                 # 目标应用（AT-SPI 里的 app.name）
            containers=["会话列表"],             # 关心的容器名（embedded 节点）
            on_change=my_callback,              # 变化回调
        )
        watcher.run()                            # 阻塞监听
    """

    def __init__(
        self,
        app_name: str,
        containers: list[str],
        on_change: Callable[[str, dict], None] | None = None,
        event_types: tuple[str, ...] = (
            "object:children-changed",
            "object:property-change",
            "object:text-changed",
        ),
    ):
        self.app_name = app_name
        self.containers = list(containers)
        self.on_change = on_change
        self.event_types = event_types
        self._last_snapshot: dict[str, str] = {}
        self._bus = find_accessibility_bus()

    # ---------- 读取 ----------

    def find_app(self) -> Any | None:
        """在桌面上找目标应用。"""
        try:
            desktop = pyatspi.Registry.getDesktop(0)
            for app in desktop:
                try:
                    if self.app_name.lower() in (app.name or "").lower():
                        return app
                except Exception:
                    continue
        except Exception:
            pass
        return None

    def find_container(self, root: Any, name: str) -> AccessibleNode | None:
        """在应用子树里找 role=embedded 且名字匹配的容器。"""
        node = AccessibleNode(root)
        return node.find(
            lambda n: n.role == "embedded" and name in n.name,
        )

    def read_container(self, name: str) -> list[str]:
        """读某个容器的全部文本（一行一个条目，保留完整行）。"""
        return [row["text"] for row in self.read_container_rows(name)]

    def read_container_rows(self, name: str) -> list[dict]:
        """读容器结构：每行返回 {text, texts, children, name}。

        会话列表这类场景里，一行的文本分散在多个子节点
        （名字、时间、预览各占一个 static），这里把它们拼起来。
        """
        app = self.find_app()
        if app is None:
            return []
        box = self.find_container(app, name)
        if box is None:
            return []

        rows = []
        for item in box.children():
            texts = item.texts(6)
            rows.append({
                "text": "\n".join(texts),
                "texts": texts,
                "children": item.child_count,
                "name": item.name,
            })
        return rows

    def fingerprint_row(self, name: str, row_index: int = 0) -> str:
        """给容器某一行算「稳定指纹」（时间 + 内容）。

        WHY：窗口打开/重绘时，应用会销毁重建整个列表
        （你会看到一串 `children-changed:remove`）。重建后的「最后一行」
        还是旧内容，如果只按内容去重，几小时后又会被当成新消息重放。

        指纹用「时间列 + 预览」组合：两者都没变 → 说明是重绘，不是新事件。
        时间列的格式由应用决定（12:34 / 星期六 / 11/29），不解析成时间戳，
        只用来判断「变没变」。
        """
        rows = self.read_container_rows(name)
        if not rows or row_index >= len(rows):
            return ""
        texts = rows[row_index].get("texts") or []
        # 取前两段最重要的：通常是「时间」和「预览」，拼起来当指纹
        return "|".join(t.strip() for t in texts[:3] if t.strip())

    def read_all_texts(self, name: str) -> list[str]:
        """读容器里的**全部**文本（不受可视区限制）。

        WHY（2026-12-07 实测）：滚动列表在无障碍树里暴露的是**整个数据集**，
        不是屏幕上那一屏。所以哪怕用户的消息被长卡片挤出可视区，
        这里依然读得到。

        对比「截图 + 视觉模型」：截图只有一屏，卡片一长就把新消息挤出去了。
        """
        app = self.find_app()
        if app is None:
            return []
        box = self.find_container(app, name)
        if box is None:
            return []
        out = []
        for t in box.texts(8):
            t = (t or "").replace("\ufffc", "").strip()
            if t and t != name:
                out.append(t)
        return out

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

    def _ancestor_in_containers(self, node: Any) -> str:
        """向上找最近的关心容器名，找不到返回空串。"""
        cur = node
        for _ in range(20):
            try:
                cur = cur.parent
                if cur is None:
                    break
                if cur.getRoleName() == "embedded":
                    nm = _clean_text(cur.name)
                    if nm and any(c in nm for c in self.containers):
                        return nm
            except Exception:
                break
        return ""

    def _on_event(self, event) -> bool:
        try:
            et = event.type or ""
            if et.endswith((":focused", ":defocused", ":showing", ":visible")):
                return True
            src = event.source
            if src is None:
                return True
            container = self._ancestor_in_containers(src)
            if not container:
                return True
            # 容器内容变了才回调
            snap = self.snapshot()
            changed = {k: v for k, v in snap.items() if self._last_snapshot.get(k) != v}
            if changed:
                self._last_snapshot.update(snap)
                if self.on_change:
                    self.on_change(container, changed)
        except Exception:
            pass
        return True

    def run(self) -> None:
        """阻塞监听（事件驱动，无轮询）。"""
        if self._bus:
            os.environ["DBUS_SESSION_BUS_ADDRESS"] = self._bus
        self._last_snapshot = self.snapshot()
        pyatspi.Registry.registerEventListener(self._on_event, *self.event_types)
        pyatspi.Registry.start()


# ---------- 命令行演示 ----------

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="AT-SPI 事件监听演示")
    parser.add_argument("--app", required=True, help="目标应用名（AT-SPI app.name）")
    parser.add_argument("--containers", default="", help="关心的容器名，逗号分隔")
    parser.add_argument("--dump", action="store_true", help="只读一次快照就退出")
    args = parser.parse_args()

    containers = [c.strip() for c in args.containers.split(",") if c.strip()]
    watcher = AtspiWatcher(args.app, containers)

    print(f"[atspi] 总线: {watcher._bus or '(默认)'}")
    if args.dump:
        print(json.dumps(watcher.snapshot(), ensure_ascii=False, indent=2))
    else:
        def on_change(name, changed):
            print(f"[{time.strftime('%H:%M:%S')}] {name} 变化:")
            for k, v in changed.items():
                print(f"  {k}: {v[:200]}")

        watcher.on_change = on_change
        print(f"[atspi] 监听中（{args.app} / {containers}）…")
        watcher.run()

