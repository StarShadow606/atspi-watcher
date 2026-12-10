# -*- coding: utf-8 -*-
"""最小示例：读一次目标窗口的容器快照并打印。"""
import sys

sys.path.insert(0, ".")

from uia_watcher import UiaWatcher


def demo(pid: int) -> None:
    watcher = UiaWatcher(
        pid=pid,
        containers=["会话列表", "消息列表"],
        item_class="ml-item",  # QQ 的消息行
    )
    print(f"窗口: hwnd={watcher.hwnd} pid={watcher.pid}")
    snap = watcher.snapshot()
    for name, content in snap.items():
        print(f"\n=== {name} ===")
        print(content[:1000] if content else "(空)")


if __name__ == "__main__":
    demo(int(sys.argv[1]) if len(sys.argv) > 1 else 0)
