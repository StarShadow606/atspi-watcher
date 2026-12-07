# AT-SPI Event Watcher

用 Linux **无障碍接口（AT-SPI）** 监听桌面应用界面变化的框架。

**不截图、不做 OCR** —— 直接读应用暴露的结构化数据。

## 为什么

大多数 GUI 自动化靠「截图 + 图像识别」，问题：

- 慢（每次几百毫秒到几秒）
- 不准（字体、缩放、主题都能让识别翻车）
- 贵（每次都要调视觉模型）

AT-SPI 是另一条路：**应用自己把界面结构暴露出来**，你直接读：

```
role=embedded  name="会话列表"
  ├─ panel
  │   ├─ static  "张三"
  │   ├─ static  "12:04"
  │   └─ static  "在吗？"
  └─ panel
      └─ ...
```

**结构化、精确、毫秒级、零成本。**

## 前提

### 1. 应用必须启用无障碍

**Chromium / Electron 系**（Discord、Slack、VS Code 等）：

```bash
# 方式 A：启动参数
yourapp --force-renderer-accessibility

# 方式 B：环境变量
ACCESSIBILITY_ENABLED=1 yourapp
```

**GTK 应用**：GTK4 默认开启；GTK3 需要：

```bash
GTK_MODULES=gail:atk-bridge yourapp
```

### 2. 安装依赖

```bash
sudo apt install python3-pyatspi gir1.2-atspi-2.0
```

### 3. 确认 AT-SPI 能看到应用

```bash
python3 -c "
import pyatspi
d = pyatspi.Registry.getDesktop(0)
for app in d:
    print(app.name)
"
```

## 用法

### 命令行演示

```bash
# 读一次快照
python3 atspi_watcher.py --app YourApp --containers 会话列表 --dump

# 持续监听
python3 atspi_watcher.py --app YourApp --containers 会话列表
```

### 作为库

```python
from atspi_watcher import AtspiWatcher

def on_change(container, changed):
    print(f"{container} 变了: {changed}")

watcher = AtspiWatcher(
    app_name="YourApp",
    containers=["会话列表", "消息列表"],
    on_change=on_change,
)
watcher.run()   # 阻塞监听
```

## 踩过的坑

> 这些是最耗时的部分，写下来省你几天。

### 坑 1：a11y 总线不在 `/run/user/$UID`

Chromium 系应用会把 AT-SPI 总线放在 **`$XDG_RUNTIME_DIR/at-spi/bus_$DISPLAY`**：

```python
# 错：连用户会话总线，看不到应用
DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/1000/bus"

# 对：连应用自己的 a11y 总线
DBUS_SESSION_BUS_ADDRESS="unix:path=/tmp/runtime-xxx/at-spi/bus_99"
```

`find_accessibility_bus()` 会自动探测。

### 坑 2：应用重启后事件订阅失效

应用重启后，它注册的 AT-SPI 对象全变了。你的监听器还连着旧对象，会一直报：

```
atspi_error: The application no longer exists
```

**解决办法**：

- systemd 里加 `BindsTo=yourapp.service`（应用重启，监听器跟着重启）
- 或者在回调里检测错误码，重新 `find_app()`

### 坑 3：pyatspi 的迭代器只返回第一个子节点

```python
# 错：只拿到第一个 child
for child in node:
    ...

# 对：用索引
for i in range(node.childCount):
    child = node[i]
```

这是 pyatspi 绑定层的已知问题，`AccessibleNode.children()` 已经处理。

### 坑 4：文本里有 U+FFFC

`￼`（U+FFFC，对象替换符）表示「这里有个嵌入对象」。直接读会拿到一串 `￼￼￼`。

**解决办法**：`.replace("\ufffc", "").strip()`，`_clean_text()` 已经处理。

### 坑 5：虚拟列表读不到文本

Chromium 的虚拟滚动列表（聊天记录、长列表）在无障碍树里可能只暴露容器：

```
[embedded] "消息列表"
  └─ [section] ""       ← 没有文本
     └─ [section] ""
```

**这种情况只能退回截图 + 视觉模型**。但**列表结构的变化**（子节点增删）仍然可观测，足够判断「有没有新内容」。

### 坑 6：窗口打开/重绘会「重放」旧消息

打开应用窗口、切换主题、调整大小时，应用会销毁重建整个列表，
AT-SPI 会突突突发一串：

```
EVENT object:children-changed:remove [section] '' @消息列表
EVENT object:children-changed:remove [section] '' @会话列表
```

**重建后的「最后一行」还是旧内容**。如果你的去重只按「内容」且窗口期很短
（比如 2 分钟），那几小时后再打开窗口，同一条消息会被当成新的处理一遍，
用户就收到重复回复。

**解决办法：用「时间列 + 预览」当指纹**

```python
# 应用列表的第一行通常是「名字 / 时间 / 预览」
fp = watcher.fingerprint_row("消息列表", 0)
if fp == last_fp:
    skip          # 重绘而已，不是新事件
last_fp = fp
```

时间列的格式由应用决定（`12:34` / `星期六` / `11/29`），
**不需要解析成真正的时间戳**，只要判断「变没变」。

### 坑 7：可视区 ≠ 数据结构，长卡片会把新消息挤出屏幕

如果你用「截图 + 视觉模型」读列表，**只能看到一屏**。一旦列表里出现
很高的卡片（合并转发、长图、长引用块），后面的新消息会被挤出可视区：

```
┌──────────────────┐
│ [合并转发卡片]     │  ← 占了大半个屏幕
│  ……              │
│  ……              │
└──────────────────┘
   ↑ 新消息在这下面，看不见
```

**但 AT-SPI 读的是整个虚拟列表**，不是可视区：

```python
texts = watcher.read_all_texts("消息列表")   # 30 条全在
last = texts[-1]                             # 最后一条（不受滚动影响）
```

**实测数据**：同一个会话，截图只能看到 6 条，AT-SPI 读到 30 条。

**所以：能用 AT-SPI 读文本的地方，别用截图。**

## 进阶：AT-SPI + 视觉模型的分层配合

AT-SPI 不是万能的。有些内容它读不到：

| 内容 | AT-SPI | 视觉模型 |
| --- | --- | --- |
| 文本消息 | ✅ | ✅ |
| 卡片标题/播放量 | ✅ | ✅ |
| **卡片缩略图** | ❌ | ✅ |
| **图片/表情画面** | ❌（`[动画表情]` 占位） | ✅ |
| **引用框缩略图** | ❌ | ✅ |

**所以不要二选一，而是按需调用**：

```python
from atspi_watcher import should_use_vision

texts = watcher.read_all_texts("消息列表")
need = should_use_vision(texts, len(texts) - 1)

if need:                       # "card" 或 "image"
    img = screenshot()
    desc = vision_model(img)   # 你的视觉模型
    text = f"[视觉:{need}] {desc} | {text}"
else:
    text = texts[-1]           # 纯文字，AT-SPI 就够
```

**实测收益**：纯文字消息 20ms（AT-SPI），只有卡片/图片才付 1.3s 的视觉成本。

**别忘了我方消息要跳过**：`should_use_vision(..., is_self=True)` 直接返回 `None`，
否则「我回复了一句话」会被前面扫到的旧卡片标记误判成需要看图。

## 架构

```
应用（Chromium/GTK）
  │  维护无障碍树
  ▼
at-spi2-registryd（D-Bus 注册中心）
  │  推送事件
  ▼
AtspiWatcher（本框架）
  ├─ snapshot()          读容器内容
  ├─ _on_event()         事件过滤
  └─ on_change()         回调
```

## 已知限制：嵌套容器（合并转发 / 聊天记录）

列表里的合并卡片能读到：

```
[embedded] "消息列表"
  └─ [section]
      ├─ static "星影的聊天记录"        ← 标题
      ├─ static "星影: [动画表情]"      ← 预览
      ├─ static "星影: 鱼鱼"
      └─ static "查看19条转发消息"      ← 条数
```

**但点开后的详情窗口读不到内容**：

```python
frame = app[1]                 # name='星影的聊天记录'
frame.childCount               # → 1（只有 frame 壳）
frame.texts()                  # → ['星影的聊天记录']（只有标题）
```

详情窗口是独立的 Electron BrowserWindow，内容渲染在 canvas /
虚拟列表里，无障碍树不暴露。

**解决办法**：

1. **卡片信息用 AT-SPI**（标题、预览、条数），足够判断「是什么」
2. **完整内容用截图 + 视觉模型**，点开后再截
3. 展开卡片用 `clickAncestor`（static 节点直接 `click` 无效）：

```python
na = node.queryAction()
names = [na.getName(i) for i in range(na.nActions)]
if "clickAncestor" in names:
    na.doAction(na.getIndex("clickAncestor"))
```

**为什么 clickAncestor 有效**：`查看N条转发消息` 是 static 文本，
点击事件挂在它的祖先 section 上；直接 `click` 找不到 action，
必须让无障碍层往上冒泡到有 action 的祖先。

## 性能

| 操作 | 耗时 |
| --- | --- |
| `snapshot()` | 5~20 ms |
| 事件回调 | < 1 ms |
| 空闲 CPU | ≈ 0% |

**对比截图 + vision：1.3 秒 / 次。**

## 相关

- [AT-SPI 官方文档](https://www.freedesktop.org/wiki/Accessibility/AT-SPI2/)
- [pyatspi 源码](https://gitlab.gnome.org/GNOME/pyatspi2)

## 许可

MIT

