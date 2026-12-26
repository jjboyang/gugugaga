# 大肥鱼桌宠

默认启动大肥鱼。空闲时右键打开「鲸鲸动作」，可点播[6 组共 61 个动作](docs/dafeiyu.md#鲸鲸动作)。右键桌宠可切换到企鹅，也可以开启工作模式、开始番茄时钟或跟她聊聊。

切换为小企鹅后，右键选择「企鹅动作」即可点播 18 个动作。选择「过来一下」再移动鼠标，她会迈着小碎步走到指针旁。工作模式下键盘输入触发打字，滚轮触发滑平板。

## 快速启动

- **macOS**：双击仓库根目录的 `start-pet.command`，或运行 `./scripts/macos/start-pet.sh`
- **Windows**：双击或运行 `scripts\windows\start-pet.cmd`

Windows 启动脚本会复用兼容的 `.venv`。已有环境的 Python 不兼容时，脚本在找到可用的 Python 后将旧环境移到 `.venv-backup-*`，然后创建新环境。

首次运行会创建虚拟环境并安装依赖。两套角色素材都已随工程提供。鲸鲸动作直接读取[原有的 20 个素材包和新增的 49 组逐帧画稿](pet/characters/dafeiyu/clips/CREDITS.md)，无需解压或另装美术素材。大肥鱼动作素材限非商业使用，改编须署名并以相同方式共享。

### 手动运行

- Python 3.11+
- Windows / macOS / Linux
- Windows 使用标准 64 位 CPython 3.11 至 3.15。Python 3.15 使用 WinRT 4，依赖通过预编译包安装。

```bash
python -m pip install -r requirements.txt
python pet_app.py
```

## 使用指南

- [愿望与成长](docs/growth.md) · 自主许愿、认知和性格成长、情感陪伴与技能练习
- [鲸鲸的长期记忆](docs/memory.md) · 回忆、关联、喜好变化与记忆管理
- [自主学习和能力成长](docs/life.md#自主学习和能力成长) · 学歌词与字幕、教她一句话、授权翻译和复用方法
- [鲸鲸的日常](docs/life.md) · 自主生活、桌面活动权限、QQ 音乐试听与一起听
- [大肥鱼互动](docs/dafeiyu.md) · 叫过来、戳脸、投喂、连点回复
- [工作和番茄时钟](docs/focus.md) · 输入计数、专注统计、提醒及数据保存
- [鲸鲸的语音消息](docs/exploration.md#鲸鲸的语音消息) · 导入音色包、安装可选的本地合成、点按回放
- [聊天、探索和听歌记忆](docs/exploration.md) · 分享内容、网站访问、模型连接与本地记录
- [企鹅和外部脚本](docs/integration.md) · 状态切换、提问、环境变量及联调
- [骨骼动画](docs/rig.md) · 旧版渲染器、动作参数和离线预览

## 导出诊断日志

遇到异常时，右键大肥鱼或小企鹅，选择「设置」→「导出诊断日志」，再选保存位置。默认文件名带有导出时间。只需分享这个 `.log` 文件，最好附上问题发生的大致时间和当时的操作。如果桌宠意外退出，重新启动后也可以导出之前的记录。

日志在本机自动记录启动与退出、系统与 Qt 版本、菜单操作、窗口位置、探索阶段、请求耗时及状态码、部分 Qt 警告和未捕获的 Python 异常类型与代码行号。日常记录包含等待原因、精力、活动选择和预计下次安排时间。探索记录包含网站域名、候选数量、跳过的近期视频数量、重试动作和本轮结束原因。日志不保存完整网址、搜索词、密钥、聊天正文、音视频、键盘输入或原始异常消息，也不会自动上传。启动脚本的安装错误和 macOS 输入法的系统输出不在其中。

如果无法进入设置，macOS 可在 Finder 按 ⌘⇧G 前往 `~/.desktop-pet/logs`，Windows 可在资源管理器打开 `%USERPROFILE%\.desktop-pet\logs`。当前文件是 `dafeiyu.log`，每份约 512 KiB，最多保留两份旧日志。通过设置导出时会按时间顺序合并。

## 开发导航

| 位置 | 内容 |
| --- | --- |
| `pet_app.py` | 启动、角色切换和各功能之间的连接 |
| `pet/` | 主窗口、动画状态机、气泡、IPC 和公共资源路径 |
| `pet/life/` | 日常状态、活动调度、听歌与授权的客户端操作 |
| `pet/motion/` | 动作播放、骨骼渲染、待机和互动手势 |
| `pet/explore/`、`pet/family/` | 自主探索与视频读取、聊天与分享记忆 |
| `pet/music/`、`pet/work/`、`pet/focus/` | 听歌记录、输入监听与番茄时钟 |
| `pet/characters/dafeiyu/` | 大肥鱼动作包、图集、骨骼和番茄道具 |
| `pet/characters/penguin/` | 企鹅的 5 张基础图集和 1 张挥手整帧图集，播放逻辑见 `pet/motion/penguin.py` |
| `assets/`、`pet/sprites/` | 旧版企鹅原图与独立精灵帧。仅重建旧版时运行 `python -m pet.generate_sprites` |
| `scripts/` | 平台启动、外部通信、素材导入与 `preview/` 离线预览 |
| `tests/` | 自动化测试 |

在项目根目录运行全量测试。

```bash
QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests
```

PowerShell 下先执行 `$env:QT_QPA_PLATFORM = "offscreen"`，再运行 `python -m unittest discover -s tests`。
