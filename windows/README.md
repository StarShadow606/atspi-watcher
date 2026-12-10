# UIA Event Watcher (Windows)

atspi-watcher 的 Windows 移植版：用 **Windows 无障碍接口（UI Automation / MSAA WinEvent）**
监听桌面应用界面变化。**不截图、不做 OCR**，直接读应用暴露的结构化数据。

## 为什么

Linux 上 AT-SPI 让应用把界面树暴露出来，Windows 上对应的是：

| 能力 | Linux（AT-SPI2） | Windows（UIA） |
| --- | --- | --- |
| 读界面树 | `role=embedded` 容器 → 行 → 文本 | `PaneControl` 容器 → 行 → `TextControl` |
| 节点标识 | name / role | `AutomationId`（QQ 里就是消息 ID） |
| 事件 | D-Bus `object:children-changed` | `SetWinEventHook`（EVENT_OBJECT_*） |
| 跨进程 | D-Bus 总线 | COM / RPC（UIA 客户端） |
| 宿主 | `at-spi2-registryd` | 无总线，直接按 hwnd/pid 定位 |

本框架的 API 形状和 `atspi_watcher.py` 对齐（`find_container / read_container_rows /
snapshot / fingerprint_row / on_change / run`），两个平台可以用同一套代码习惯。

## 安装

```bash
pip install uiautomation
```

（`uiautomation` 纯 Python + `comtypes`，无需编译。）

## 用法

```bash
# 读一次快照（先验证树可读，再跑监听）
python uia_watcher.py --pid 1234 --containers 消息列表 --dump

# 持续监听（事件驱动）
python uia_watcher.py --pid 1234 --containers 消息列表

# 用窗口标题定位（QQ 建议加 --item-class ml-item）
python uia_watcher.py --title QQ --containers 消息列表 --item-class ml-item
```

`--item-class`：行选择器。默认取容器的直接子节点；QQ 的消息行藏得深
（`ml-root → ml-list → ml-item`），要传 `--item-class ml-item`。

作为库：

```python
from uia_watcher import UiaWatcher

def on_change(changed):
    for name, content in changed.items():
        print(name, "变了:", content[-200:])

watcher = UiaWatcher(pid=1234, containers=["消息列表"], on_change=on_change)
watcher.run()   # 阻塞监听
```

## 2026-12-10 实测：QQ NT 9.9.38（Windows 10 19045）

结论：**主界面完全可读**，与截图逐条一致。

```
消息列表  (PaneControl, class=ml-area v-list-area)
 └ ml-list list
    ├ ml-item  aid=7717605045983719865        ← 消息 ID
    │   ├ message__timestamp: "17:29"
    │   ├ 发送者: 忘忧の / LV 94 现世男娘
    │   └ ImageControl "图片" (class=pic-element)
    ├ ml-item  aid=7717610534536121817
    │   ├ 时刻: 17:50、发送者: 代律もす
    │   └ forward-msg "群聊的聊天记录"
    │        fwd-content: "QQ用户: [视频]" / "QQ用户: 我没什么意思，更…"
    │        count: "查看4条转发消息"
    └ ml-item (表情回应 ❔×1、@提及、回复引用都能读到)
```

- 会话列表：281 个元素、93 个非空文本（昵称/时间/预览/未读数/免打扰全有）
- 消息列表：490 个元素、155 个非空文本（13 条消息，屏幕只显示了 1 条，
  树里能看到可视区外的历史；虚拟列表会按缓冲窗口渲染，滚动后行数会变）
- 图片/表情：只有 `ImageControl name="图片"` 占位（`pic-element--gif` 可区分动图）
- 合并转发：标题 + 前几条 `fwd-content` + 「查看N条转发消息」

## 踩过的坑

### 坑 1：Electron 应用默认不暴露无障碍树

第一次读 QQ 主窗口只拿到 10 个空 `PaneControl`，什么内容都没有。
**原因**：Chromium/Electron 的 a11y 默认关闭，要等「有辅助技术在场」才激活。

实测有效的激活时机：**登录进主界面之后自动激活**（登录窗口本身是空壳）。
如果读到空树，先确认：

1. 目标窗口是不是「登录/欢迎页」——换成主界面再试
2. 应用是否支持 `--force-renderer-accessibility`（Chromium 系）
3. 系统是否在跑屏幕阅读器/自动化工具（AT 在场）

### 坑 2：登录窗口 ≠ 主界面

登录窗口的 UIA 树永远只有壳（Chromium 在登录页不建 a11y 树）。
`--dump` 看到空树不一定是没激活，可能只是读错了窗口。

### 坑 3：窗口重绘会「重放」旧消息

打开/切换聊天、调整窗口大小时，应用会销毁重建消息列表，
事件会突突发一串 `EVENT_OBJECT_DESTROY` / `EVENT_OBJECT_CREATE`。

**去重靠行 `AutomationId`（消息 ID）**——它是稳定的，重绘后不变。
`fingerprint_row()` 已经把 ID 拼进指纹。

### 坑 4：图片/表情读不到画面

和 Linux 版一样：UIA 只有 `ImageControl name="图片"` 占位，
看不到图里是什么。按需截图 + 视觉模型，用 `should_use_vision()` 判断。

### 坑 5：UIA 事件 vs WinEvent

`uiautomation` 库本身没有事件 API（只有轮询）。
本框架用 `SetWinEventHook(EVENT_OBJECT_CREATE..EVENT_OBJECT_VALUECHANGE)`，
在程序自己的消息泵上收事件（`WINEVENT_OUTOFCONTEXT`），回调里只置脏标记，
主循环去抖后再读快照 diff——避免在回调里跨进程读树卡死。

### 坑 6：中文控制台乱码

Python 输出中文到管道会成乱码，脚本里一律 `sys.stdout.reconfigure(encoding="utf-8")`。

## 已知限制

- 只暴露「应用愿意暴露的」：自绘 canvas、虚拟列表里没实现的节点读不到
- 合并转发卡片：只能读预览行，展开后的详情窗口需要点开再读
- `--force-renderer-accessibility` 对部分 Electron 应用无效（实测 QQ 9.9.38 无效，
  必须靠登录进主界面激活）
- 跨进程 UIA 调用可能被挂死的目标进程拖住 → 用超时/独立线程

## 相关

- [UI Automation 文档](https://learn.microsoft.com/windows/win32/winauto/entry-uiauto-win32)
- [Linux 版（atspi-watcher）](../linux/README.md)
- [uiautomation（Python 绑定）](https://github.com/yinkaisheng/Python-UIAutomation-for-Windows)

## 许可

MIT
