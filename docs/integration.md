# 企鹅与外部脚本

## 企鹅状态

通过本机 IPC 发送阶段信号即可切换动画。

| 阶段 | 触发条件 | 表现 |
|------|---------|------|
| `idle` | 会话开始 / 闲置超时 | 缓慢眨眼、微微晃动 |
| `question` | 用户发送消息 | 歪头、冒出问号 |
| `reading` | 读取文件 (Read/Grep/Glob) | 捧书阅读 |
| `thinking` | 工具调用间隙 / 推理中 | 托腮思考、旋转圆点 |
| `writing` | 编辑文件 (Edit/Write) | 敲键盘 |
| `executing` | 执行命令 (Bash) | 飞速奔跑 + 旋转光环 |
| `done` | 任务完成 (Stop) | 开心跳起、星星环绕 |
| `sleep` | idle 持续 20 秒后自动触发 | 趴枕头睡觉、飘 Zzz |
| `waddle` | 走动阶段 | 主程序已关闭睡眠后自动走向屏幕中央 |
| `angry` | 快速连点 4 次 | 生气、颤抖 |
| `dragged` | 鼠标拖拽中 | 被拎起、摇摆旋转 |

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
| 单击企鹅 | 唤醒（如果在睡觉或 waddle） |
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
