import sys
sys.path.insert(0, ".")

from atspi_watcher import AtspiWatcher

def demo():
    """最小示例：读一次快照并打印。"""
    w = AtspiWatcher(app_name="YourApp", containers=["会话列表"])
    print("总线:", w._bus or "(默认)")
    snap = w.snapshot()
    for name, content in snap.items():
        print(f"\n=== {name} ===")
        print(content[:500] if content else "(空)")

if __name__ == "__main__":
    demo()

