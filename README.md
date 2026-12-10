# 桌面无障碍树事件监听（Linux + Windows）

用操作系统的无障碍接口监听桌面应用界面变化：**不截图、不做 OCR**，
直接读应用暴露的界面树。同一套思路（读容器 → 读行 → 快照指纹去重 → 事件回调
→ 按需截图补视觉），两个平台各一份实现。

| 平台 | 目录 | 接口 | 事件机制 | 依赖 |
| --- | --- | --- | --- | --- |
| Linux | [linux/](linux/) | AT-SPI2（D-Bus） | pyatspi Registry 事件 | `python3-pyatspi` |
| Windows | [windows/](windows/) | UI Automation / MSAA | `SetWinEventHook` | `pip install uiautomation` |

## 入口

- **Linux**：[linux/README.md](linux/README.md) — 踩坑指南 + 性能数据（20ms、整会话可读）
- **Windows**：[windows/README.md](windows/README.md) — QQ NT 实测报告 + Electron a11y 激活坑

## 目录结构

```
.
├── README.md                  ← 本文件（总览）
├── LICENSE
├── linux/
│   ├── README.md
│   ├── atspi_watcher.py
│   ├── atspi_watcher_annotated.py   ← 逐行注释版（学习用）
│   ├── example.py
│   └── config.example.yaml
└── windows/
    ├── README.md
    ├── uia_watcher.py
    ├── example.py
    └── requirements.txt
```

## 两个平台怎么对应

| 能力 | Linux（AT-SPI2） | Windows（UIA） |
| --- | --- | --- |
| 找应用 | `pyatspi.Registry.getDesktop()` 按 app name | `EnumWindows` 按 pid / 标题 |
| 找容器 | `role=embedded` 的节点 | `PaneControl` 且 Name 匹配 |
| 读行 | `childCount + node[i]` | 容器直接子节点，或按 ClassName 递归（`ml-item`） |
| 节点标识 | name / role | `AutomationId`（QQ 里就是消息 ID） |
| 事件 | `object:children-changed` 等 | `EVENT_OBJECT_CREATE..VALUECHANGE` |
| 去重 | 时间列 + 预览指纹 | AutomationId（消息 ID）+ 文本 |
| 图片/表情 | 只有 `[图片]` 占位 | 只有 `ImageControl "图片"` 占位 |
| 视觉兜底 | 按需截图 + 视觉模型 | 同左 |

## 共同思路

1. 应用把界面树暴露给系统（Linux 靠 ATK/AT-SPI，Windows 靠 UIA provider）
2. 读「关心的容器」里的行和文本，不碰截图
3. 事件驱动，回调里只置脏，去抖后再读快照 diff
4. 用稳定 ID（时间列 / 消息 ID）去重，防窗口重绘重放
5. 读不到画面的内容（图片、卡片缩略图）才按需截图调视觉

## 许可

MIT
