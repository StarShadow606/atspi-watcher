# -*- coding: utf-8 -*-
"""
atspi_watcher_annotated.py —— 逐行注释版（学习用）

这是一个用 Linux AT-SPI（无障碍接口）监听桌面应用界面变化的框架。
逐行解释每个 Python 语法点和设计意图，适合入门学习。

阅读顺序建议：
  1. 先看 find_accessibility_bus()  —— 环境探测
  2. 再看 AccessibleNode            —— 类/属性/生成器
  3. 然后 AtspiWatcher              —— 事件驱动
  4. 最后 __main__                  —— 命令行用法
"""

# ============================================================
# 第一块：模块级说明和导入
# ============================================================

# 这行声明文件编码为 UTF-8。
# Python 3 默认就是 UTF-8，写这行是为了兼容老环境（Python 2 时代遗留习惯）。
# -*- coding: utf-8 -*-

# 这个字符串出现在文件最顶上，叫「模块文档字符串」（docstring）。
# 三引号可以写多行，Python 会把它存进 __doc__ 属性，help() 时能显示。
# 它不影响运行，是写给读代码的人看的。

# from __future__ import annotations  —— 让类型注解延迟求值。
# 好处：可以写 `list[str]` 这种新语法，即使运行在稍旧的 Python 版本上。
# 没有这行，Python 3.8 会报错（只有 3.9+ 才支持 list[str] 写法）。
from __future__ import annotations

# import 导入标准库模块。
# json  —— 处理 JSON 格式（这里用来打印快照）
# os    —— 操作系统接口（这里用来读环境变量、拼路径）
# time  —— 时间（这里用来格式化时间戳）
# typing —— 类型提示（Any/Callable 只是给人看的注解，运行时不做检查）
import json
import os
import time
from typing import Any, Callable

# pyatspi 是第三方库，就是「无障碍树」的 Python 绑定。
# Ubuntu 上装法：sudo apt install python3-pyatspi gir1.2-atspi-2.0
# 导入失败会抛 ImportError，整个程序起不来。
import pyatspi


# ============================================================
# 第二块：工具函数
# ============================================================

def find_accessibility_bus() -> str:
    """定位当前会话的 AT-SPI 总线地址。

    Chromium 系应用通常把总线放在 $XDG_RUNTIME_DIR/at-spi/bus_$DISPLAY，
    而不是用户会话总线。找不到时回退到 DBUS_SESSION_BUS_ADDRESS。

    注意 `-> str` 是返回值类型注解，只是提示，不强制。
    """
    # candidates 是一个空列表，后面往里追加候选路径。
    candidates = []

    # os.environ 是一个字典，存所有环境变量。
    # .get("XDG_RUNTIME_DIR", "")  取不到就返回空字符串（不是抛异常）。
    xdg = os.environ.get("XDG_RUNTIME_DIR", "")

    # DISPLAY 通常是 ":99" 这种格式。
    # .lstrip(":") 去掉开头的冒号 → "99"。
    # 为什么要去？因为文件名是 bus_99，不是 bus_:99。
    display = os.environ.get("DISPLAY", ":0").lstrip(":")

    # if xdg: 判断非空（非空字符串为真）。
    if xdg:
        # os.path.join 拼接路径，自动处理斜杠。
        # f"bus_{display}" 是 f-string：把变量 display 插进字符串。
        candidates.append(os.path.join(xdg, "at-spi", f"bus_{display}"))
        candidates.append(os.path.join(xdg, "at-spi", "bus"))

    # 经典默认路径（老系统可能是这个）。
    candidates.append("/run/user/1000/at-spi/bus_0")

    # for p in candidates: 遍历列表，p 依次是每个路径。
    for p in candidates:
        # os.path.exists 判断路径是否存在（文件或目录都算）。
        if os.path.exists(p):
            # 找到就立刻返回，后面的不再检查（return 会直接结束函数）。
            return f"unix:path={p}"

    # 所有候选都不存在 → 回退到环境变量里已有的值（可能是空的）。
    return os.environ.get("DBUS_SESSION_BUS_ADDRESS", "")


def _clean_text(s: str | None) -> str:
    """去掉 U+FFFC（对象替换符）和空白。

    参数类型 `str | None` 表示「字符串或 None」（Python 3.10+ 写法，
    等价于 Union[str, None]）。返回类型固定为 str。
    """
    # (s or "") —— 如果 s 是 None 或空串，用 "" 替代，避免 None.replace 报错。
    # .replace("\ufffc", "") —— 把对象替换符删掉（\ufffc 就是 ￼ 这个不可见字符）。
    # .strip() —— 去掉首尾空白（空格、换行、制表符）。
    return (s or "").replace("\ufffc", "").strip()


# ============================================================
# 第三块：节点包装类
# ============================================================

class AccessibleNode:
    """无障碍树节点的轻量包装（规避 pyatspi 迭代器只给第一个子节点的坑）。

    class 定义了一个「类」，可以理解为自定义数据类型。
    Python 类名习惯首字母大写。
    """

    # __init__ 是构造函数。创建对象时自动调用。
    # self 指「这个对象自己」，必须作为第一个参数。
    # raw 是传进来的原始 pyatspi 节点。
    def __init__(self, raw: Any):
        # 把原始节点存到对象属性里，后面用 self.raw 访问。
        self.raw = raw

    # @property 装饰器：把方法变成「属性」使用。
    # 调用时写 node.role（不加括号），而不是 node.role()。
    @property
    def role(self) -> str:
        """返回节点的角色名（如 section / button / embedded）。"""
        # try/except 捕获异常，防止节点失效时报错崩掉整个程序。
        try:
            # get_role_name() 是 pyatspi 的方法。
            # `or ""` 防止返回 None。
            return self.raw.get_role_name() or ""
        except Exception:
            # Exception 是绝大多数异常的基类，一网打尽。
            return ""

    @property
    def name(self) -> str:
        """返回节点名字（通常是界面上显示的文字）。"""
        try:
            # 调用上面定义的 _clean_text，过滤 U+FFFC 和空白。
            return _clean_text(self.raw.name)
        except Exception:
            return ""

    @property
    def child_count(self) -> int:
        """返回子节点数量。"""
        try:
            # childCount 是 pyatspi 的属性（注意是大写 C）。
            return self.raw.childCount
        except Exception:
            return 0

    def children(self):
        """逐个子节点（必须用索引访问，迭代器不可靠）。

        这是一个「生成器」函数：里面有 yield，调用时返回生成器对象，
        遍历时才一个个产出值，省内存。
        """
        # range(n) 生成 0..n-1 的整数序列。
        for i in range(self.child_count):
            try:
                # self.raw[i] 用索引访问第 i 个子节点。
                # 为什么不用 `for child in self.raw`？
                # 因为 pyatspi 的迭代器有 bug，只给第一个子节点。
                # 包一层 AccessibleNode 再 yield 出去。
                yield AccessibleNode(self.raw[i])
            except Exception:
                # 单个子节点取失败不影响其他，continue 跳过这个。
                continue

    def texts(self, max_depth: int = 6) -> list[str]:
        """递归收集子树里的所有非空文本（去重保序）。

        max_depth 是默认参数，调用时可不传，默认 6 层。
        """
        # set 是集合，查找复杂度 O(1)，用来快速判断「已出现过」。
        seen: set[str] = set()
        # list 存结果，保持插入顺序。
        out: list[str] = []

        # 内部函数 walk，只在 texts 内部用。
        # 这叫「闭包」：能访问外层的 seen 和 out。
        def walk(node: "AccessibleNode", depth: int):
            # 递归终止条件：超过最大深度就返回。
            if depth > max_depth:
                return

            # 元组（tuple）打包两个文本来源：节点名 + 文本内容。
            for t in (node.name, self._node_text(node)):
                # t 非空 且 没出现过 → 收集
                if t and t not in seen:
                    seen.add(t)
                    out.append(t)

            # 递归处理每个子节点，深度 +1。
            for c in node.children():
                walk(c, depth + 1)

        # 从 self 自己开始（深度 0）。
        walk(self, 0)
        return out

    # @staticmethod 表示这是「静态方法」：不需要 self，和类本身关系不大。
    @staticmethod
    def _node_text(node: "AccessibleNode") -> str:
        """读取节点的文本内容（有些节点的文字存在 Text 接口里，不在 name）。"""
        try:
            # queryText() 返回文本接口，没有就返回 None。
            ti = node.raw.queryText()
            # `ti and ...` 短路求值：ti 为空就不看后面了。
            if ti and ti.characterCount > 0:
                # min(200, ...) 限制最多读 200 字符，防止超长。
                # getText(起始位置, 长度)
                return _clean_text(ti.getText(0, min(200, ti.characterCount)))
        except Exception:
            # pass 表示「什么都不做」，故意忽略异常。
            pass
        return ""

    def find(self, predicate: Callable[["AccessibleNode"], bool], max_depth: int = 18):
        """深度优先找第一个匹配的节点。

        predicate 是一个「函数参数」：调用方传个判断函数进来，
        这里对每个节点调用它，返回 True 就认为找到了。
        """
        # 先检查自己。
        if predicate(self):
            return self
        # 深度用完就放弃。
        if max_depth <= 0:
            return None
        # 递归找子节点，注意 max_depth - 1。
        for c in self.children():
            hit = c.find(predicate, max_depth - 1)
            # 找到了立刻返回（短路，不再往下找）。
            if hit:
                return hit
        # 全都没找到。
        return None


# ============================================================
# 第四块：监听器主类
# ============================================================

class AtspiWatcher:
    """通用 AT-SPI 事件监听器。

    用法（这是文档注释，不是代码）：
        watcher = AtspiWatcher(app_name="YourApp", containers=["会话列表"])
        watcher.run()
    """

    # __init__ 的参数里带默认值的可以省略不传。
    def __init__(
        self,
        app_name: str,
        containers: list[str],
        on_change: Callable[[str, dict], None] | None = None,
        # 元组默认值：三个事件类型。
        # 元组用括号，不可变；列表用方括号，可变。
        event_types: tuple[str, ...] = (
            "object:children-changed",   # 子节点增删（新消息）
            "object:property-change",    # 属性变化（改名、改值）
            "object:text-changed",       # 文本变化（编辑中）
        ),
    ):
        # 把参数存成对象属性，供其他方法使用。
        self.app_name = app_name
        # list(containers) 复制一份，避免外部修改原列表影响内部。
        self.containers = list(containers)
        self.on_change = on_change
        self.event_types = event_types
        # _ 开头表示「内部使用」，约定俗成，不强制。
        # 字典存每个容器上次的快照，用于判断「变没变」。
        self._last_snapshot: dict[str, str] = {}
        # 构造函数里顺便探测一次总线地址。
        self._bus = find_accessibility_bus()

    # ------------------------------------------------------------
    # 读取部分
    # ------------------------------------------------------------

    def find_app(self) -> Any | None:
        """在桌面上找目标应用。"""
        try:
            # getDesktop(0) 拿到桌面对象（第 0 个屏幕）。
            desktop = pyatspi.Registry.getDesktop(0)
            # 遍历桌面上所有应用。
            for app in desktop:
                try:
                    # .lower() 转小写做「模糊匹配」。
                    # `app.name or ""` 防止 None。
                    if self.app_name.lower() in (app.name or "").lower():
                        return app
                except Exception:
                    continue
        except Exception:
            pass
        return None

    def find_container(self, root: Any, name: str) -> AccessibleNode | None:
        """在应用子树里找 role=embedded 且名字匹配的容器。

        container 就是界面上那块区域（比如「会话列表」那一栏）。
        """
        # 先把原始节点包一层，才能用 .find()。
        node = AccessibleNode(root)
        # lambda 是匿名函数：lambda 参数: 表达式。
        # 这里判断「角色是 embedded 且名字包含目标」。
        return node.find(
            lambda n: n.role == "embedded" and name in n.name,
        )

    def read_container(self, name: str) -> list[str]:
        """读某个容器的全部文本（一行一个条目，保留完整行）。"""
        # 列表推导式：[表达式 for 元素 in 可迭代]
        # 这里把每行的 "text" 字段提取出来组成列表。
        return [row["text"] for row in self.read_container_rows(name)]

    def read_container_rows(self, name: str) -> list[dict]:
        """读容器结构：每行返回 {text, texts, children, name}。"""
        app = self.find_app()
        # 找不到应用返回空列表（不是 None，调用方不用额外判断）。
        if app is None:
            return []
        box = self.find_container(app, name)
        if box is None:
            return []

        rows = []
        for item in box.children():
            texts = item.texts(6)
            # 字典字面量：{"键": 值, ...}
            # "\n".join(list) 用换行符把列表拼成一个字符串。
            rows.append({
                "text": "\n".join(texts),
                "texts": texts,
                "children": item.child_count,
                "name": item.name,
            })
        return rows

    def snapshot(self) -> dict[str, str]:
        """所有关心容器的内容指纹（用于 diff）。"""
        result = {}
        for name in self.containers:
            try:
                result[name] = "\n".join(self.read_container(name))
            except Exception:
                # 单个容器读失败就存空串，不影响其他。
                result[name] = ""
        return result

    # ------------------------------------------------------------
    # 事件部分
    # ------------------------------------------------------------

    def _ancestor_in_containers(self, node: Any) -> str:
        """向上找最近的关心容器名，找不到返回空串。

        为什么往上找？事件是从「叶子节点」（某个 static 文本）冒上来的，
        要判断这个变化是否发生在「会话列表」里，就得往父节点爬。
        """
        cur = node
        # 最多爬 20 层，防止死循环（树可能有环或异常）。
        for _ in range(20):
            try:
                # .parent 返回父节点。
                cur = cur.parent
                if cur is None:
                    break
                if cur.getRoleName() == "embedded":
                    nm = _clean_text(cur.name)
                    # any(条件 for 元素 in 列表) —— 任意一个满足就 True。
                    if nm and any(c in nm for c in self.containers):
                        return nm
            except Exception:
                break
        return ""

    def _on_event(self, event) -> bool:
        """事件回调。每次界面变化被 AT-SPI 推送过来时调用。"""
        try:
            et = event.type or ""
            # .endswith(元组) —— 结尾匹配任意一个就 True。
            # 这些事件和「内容变化」无关，直接忽略。
            if et.endswith((":focused", ":defocused", ":showing", ":visible")):
                return True

            src = event.source
            if src is None:
                return True

            container = self._ancestor_in_containers(src)
            # 不在关心的容器里 → 不管。
            if not container:
                return True

            # 读一次当前快照。
            snap = self.snapshot()

            # 字典推导式：{k: v for k, v in 字典.items() if 条件}
            # 只保留「和上次不一样」的容器。
            changed = {k: v for k, v in snap.items()
                       if self._last_snapshot.get(k) != v}

            if changed:
                # 更新快照。
                self._last_snapshot.update(snap)
                # 有回调才调用。
                if self.on_change:
                    self.on_change(container, changed)
        except Exception:
            pass
        # 返回 True 让 pyatspi 继续分发事件给其他监听者。
        return True

    def run(self) -> None:
        """阻塞监听（事件驱动，无轮询）。"""
        # 设置环境变量，让 pyatspi 连到正确的总线。
        if self._bus:
            os.environ["DBUS_SESSION_BUS_ADDRESS"] = self._bus

        # 先拍一张基线快照（否则第一事件时 _last_snapshot 是空的，
        # 会把所有容器都当成「变化了」）。
        self._last_snapshot = self.snapshot()

        # 注册监听器。*self.event_types 是「解包」：
        # 把元组的三个元素依次作为参数传进去。
        pyatspi.Registry.registerEventListener(self._on_event, *self.event_types)

        # start() 会阻塞在这里，进入事件循环，直到收到中断信号。
        pyatspi.Registry.start()


# ============================================================
# 第五块：命令行入口
# ============================================================

# `if __name__ == "__main__":`
# Python 的约定：直接运行这个文件时，__name__ 是 "__main__"；
# 被 import 时，__name__ 是模块名。所以这块只在「直接运行」时执行。
if __name__ == "__main__":
    import argparse

    # argparse 负责解析命令行参数。
    parser = argparse.ArgumentParser(description="AT-SPI 事件监听演示")

    # "--app" 是必填（required=True）。
    parser.add_argument("--app", required=True, help="目标应用名")
    parser.add_argument("--containers", default="", help="容器名，逗号分隔")
    # action="store_true"：出现这个开关就是 True，不出现就是 False。
    parser.add_argument("--dump", action="store_true", help="只读一次就退出")

    # parse_args() 解析 sys.argv，返回命名空间对象。
    args = parser.parse_args()

    # 列表推导式 + 条件过滤：按逗号拆分、去空白、去掉空串。
    containers = [c.strip() for c in args.containers.split(",") if c.strip()]

    # 创建监听器对象。
    watcher = AtspiWatcher(args.app, containers)

    # f-string 里 `or '(默认)'`：如果 _bus 为空串，显示默认提示。
    print(f"[atspi] 总线: {watcher._bus or '(默认)'}")

    if args.dump:
        # json.dumps：把 Python 对象转成 JSON 字符串。
        # ensure_ascii=False 让中文正常显示（而不是 \uXXXX 转义）。
        # indent=2 让输出带缩进，便于阅读。
        print(json.dumps(watcher.snapshot(), ensure_ascii=False, indent=2))
    else:
        # 定义一个回调函数（嵌套在 else 块里）。
        def on_change(name, changed):
            # strftime 格式化时间："%H:%M:%S" → "23:04:41"
            print(f"[{time.strftime('%H:%M:%S')}] {name} 变化:")
            for k, v in changed.items():
                # v[:200] 截取前 200 字符，避免刷屏。
                print(f"  {k}: {v[:200]}")

        watcher.on_change = on_change
        print(f"[atspi] 监听中（{args.app} / {containers}）…")
        # 进入阻塞循环。
        watcher.run()

