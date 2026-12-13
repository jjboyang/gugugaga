# 企鹅与外部脚本

## 企鹅状态

通过本机 IPC 发送阶段信号即可切换动画。

| 阶段 | 触发条件 | 表现 |
|------|---------|------|
| `idle` | 会话开始 / 闲置超时 | 眨眼，闲时随机招手、走动或吃东西 |
| `question` | 用户发送消息 | 歪头想一想，再举起鳍 |
| `reading` | 读取文件 (Read/Grep/Glob) | 捧书阅读 |
| `thinking` | 工具调用间隙 / 推理中 | 托腮思考 |
| `writing` | 编辑文件 (Edit/Write) | 抱电脑检查工作 |
| `executing` | 执行命令 (Bash) | 原地踏步 |
| `done` | 任务完成 (Stop) | 蹲下起跳，落地后挥鳍 |
| `sleep` | idle 持续 20 秒后自动触发 | 揉眼、坐下、抱膝睡觉 |
| `waddle` | 走动阶段 | 主程序已关闭睡眠后自动走向屏幕中央 |
| `angry` | 快速连点 4 次 | 鼓脸、跺脚、抱臂 |
| `dragged` | 鼠标拖拽中 | 帽子被拎起，悬空蹬脚，停下后逐渐回正 |

## 企鹅动作菜单

右键选择「企鹅动作」，可在三组动作中点播。点播结束后恢复当前状态，拖动可中断点播。企鹅沿用自己的「咕咕嘎嘎」台词。大肥鱼的探索和聊天仍由她自己使用。

- **打招呼**包含挥手、敲屏、害羞偷看、点头、鼓脸跺脚和开心跳跃。
- **忙一会儿**包含翻书、敲键盘、滑平板、歪头思考、有主意了和完成工作。
- **歇一歇**包含东张西望、伸懒腰、吃白饭、吃小鱼烧、喝茶碰杯和睡个小觉。

## 从外部脚本发起提问

```bash
# 以参数传入 JSON：
python scripts/ask-via-pet.py '{"text":"请选择一个","options":[{"label":"A","description":"选项A"},{"label":"B"}]}'

# 或通过管道：
echo '{"text":"请选择一个","options":[...]}' | python scripts/ask-via-pet.py
```

## 交互

| 操作 | 效果 |
|------|------|
| 拖拽企鹅 | 移动到任意位置，带摇摆物理效果 |
| 单击企鹅 | 点中间会点头，点侧边捂脸偷看。睡觉时点击会醒来伸懒腰 |
| 快速连点 4 次 | 触发愤怒动画 |
| 右键企鹅 | 打开桌宠菜单 |
| 三击宠物肚子（下方 45% 区域，1.5 秒内） | 大肥鱼随机回复「鲸鲸」「deep deep」「seek seek」「别吵别吵」，连续两次不重复；企鹅回复「咕咕嘎嘎」 |

连点回复采用角色配色的圆润对话气泡：大肥鱼为蓝白渐变、深蓝文字和台词对应的小插画，企鹅为暖白配色。气泡带指向宠物的小尾巴，轻轻弹出，约 2.4 秒后淡出；跟随宠物移动并避开屏幕边缘，不抢焦点、不拦截鼠标。切换角色会清除当前气泡和未完成的连点。

运行 `python scripts/preview/preview-dialogue.py --output preview/interaction/replies.png` 可导出真实控件在浅色 / 深色桌面上的预览。

## 环境变量

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `DESKTOP_PET_HOST` | `127.0.0.1` | IPC 监听地址 |
| `DESKTOP_PET_PORT` | `19847` | IPC 监听端口 |
| `DESKTOP_PET_SILENCE_IDLE_MS` | `25000` | 活跃阶段无信号后回 idle 的等待时间（毫秒），设 0 禁用 |
| `DESKTOP_PET_IDLE_SLEEP_MS` | 大肥鱼 `120000`，企鹅 `20000` | idle 后进入 sleep 的等待时间（毫秒），设 0 禁用 |
| `DESKTOP_PET_SLEEP_WADDLE_MS` | `20000` | sleep 后进入 waddle（主入口强制关闭）的等待时间（毫秒），设 0 禁用 |
| `PET_DEBUG` | `0` | 设为 1 显示红色调试边框 |

## 测试

启动桌宠后，运行测试脚本验证阶段切换：

```bash
# 正常速度
python scripts/test-thinking-cycle.py

# 快速模式
python scripts/test-thinking-cycle.py --fast
```

Windows 可视化演示：

```powershell
.\scripts\demo-pet.ps1 -Seconds 3
```
