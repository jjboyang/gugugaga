# 大肥鱼透明动作素材

动作来自 [PC2005-cloud/dsh-pet](https://github.com/PC2005-cloud/dsh-pet/tree/main/dsh-pet/assets/webm)，制作说明见 [MAKE-YOUR-OWN-PET](https://github.com/PC2005-cloud/dsh-pet/blob/main/MAKE-YOUR-OWN-PET.md)。

角色原型「溟月」出自 [上善无形](https://space.bilibili.com/4456176)，女仆鲸鱼娘设计出自 [ZipZipPipe](https://space.bilibili.com/4168597)。社区二创，非 DeepSeek 官方形象。角色与本目录改编素材遵循 [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/deed.zh-hans)，署名、非商业使用、相同方式共享。[原声明](https://www.bilibili.com/opus/1247156596114456581)

本版将透明 VP9 视频居中裁至 360×360，保留 24 fps，以独立 WebP 帧存入 ZIP。少量画面边缘的粒子会被裁掉。播放时按事件剪取、变速、镜像，叠加桌宠交互道具。无需解压这些 ZIP。预览视频也沿用上述许可。

| 本地文件 | 原动作 |
| --- | --- |
| idle.zip | 待机呼吸休闲 |
| drag.zip | 被鼠标拖拽悬空反馈 |
| walk.zip | 螃蟹走路 |
| start.zip | 睡觉-开始 |
| sleep.zip | 睡觉-循环 |
| wake.zip | 睡觉-起来 |
| wave.zip | 点击回应-元气挥手 |
| angry.zip | 点击回应-傲娇生气 |
| tap.zip | 点击回应-挠痒咯咯笑 |
| knock.zip | 原地敲击桌面互动 |
| hop.zip | 超大伸懒腰 |
| rice.zip | 吃白饭 |
| typing.zip | 写代码 |
| scroll.zip | 工作状态-忙碌点按 |
| look.zip | 东张西望 |
| think.zip | 工作状态-思考冒泡 |
| done.zip | 工作状态-雀跃庆祝 |
| read.zip | 轻快记录 |
| snack.zip | 大口吃零食 |
| shy.zip | 点击回应-害羞惊讶 |

重新导入素材时，请安装带 libvpx 的 FFmpeg 并执行 `python scripts/import_dafeiyu.py /path/to/dsh-pet/assets/webm`。可用 `--clip idle` 单独更新待机。仅支持本版 640×360、241 帧的源文件。

## 鲸鲸动作

上面的 20 个基础包保持原样。下列衍生素材和预览沿用相同署名与 CC BY-NC-SA 4.0 许可。

### 49 组新绘序列

每张成品帧均为 360 × 360 的透明 WebP，按从 0 开始的数字命名，无扩展名。播放时每次只显示一张完整画面。

躲手和戳回来以工程待机画面和上次全身画稿为参考，用 AI 逐格绘制完整人物。每帧从头到脚取自同一张画稿，整张等比缩放、校正站姿和色调后导出。没有拆分头身、替换局部、镜像人物、叠帧或用程序绘制中间动作。

点画面右侧时用 `illustrated/dodge.zip` 和 `illustrated/counter.zip`，左侧用 `illustrated/left/` 下的同名文件。四套共 360 张不同的全身画，每套 90 张，每秒播放 30 张。连点时等她睁开双眼、双手回到胸前，切入轻戳的准备动作。四种接点见 `pet/motion/repertoire.py` 中的 `_CHEEK_CUTS`。已过接点则播完躲手，再从头播放戳回来。

其余 47 组以项目原有待机、挥手和坐姿睡眠画面为参考，用 AI 绘制完整角色序列，整张等比缩放并按脚底或坐姿对齐。每组在原来 24 张的基础上，选取动作中的一张作为参考，另绘连续的 24 张，接到对应姿势处。每个素材包共 48 张，少数互动根据鼠标方向整体镜像。

翻身落稳后有一段侧卧轻蹭的动作，翻身方向在第 13 张切换。以原版待机和睡眠为基准，在打包时统一蓝发中间色和透明边缘。48 张的序列使用 `pet/motion/repertoire.py` 中的 48 Hz 时钟，每张显示 3 或 4 个时钟单位。下表为单次动作本身的时长，点播睡姿的入睡、安顿和起身另计。

| 分组 | 动作 | 素材包 | 动作时长 |
| --- | --- | --- | --- |
| 自己玩 | 揉肚子 | `belly.zip` | 3.00 秒 |
| 自己玩 | 挠痒痒 | `scratch.zip` | 3.00 秒 |
| 自己玩 | 吹泡泡 | `bubbles.zip` | 3.25 秒 |
| 自己玩 | 数手指 | `count.zip` | 3.25 秒 |
| 自己玩 | 东倒西歪 | `sway.zip` | 3.00 秒 |
| 自己玩 | 照镜子 | `mirror.zip` | 3.19 秒 |
| 自己玩 | 整理自己 | `tidy.zip` | 3.08 秒 |
| 想找你 | 躲手 | `dodge.zip` | 3.00 秒 |
| 想找你 | 戳回来 | `counter.zip` | 3.00 秒 |
| 想找你 | 求抱抱 | `hug.zip` | 3.65 秒 |
| 想找你 | 放下后理裙子 | `after_drop.zip` | 3.00 秒 |
| 想找你 | 舍不得 | `stay.zip` | 3.19 秒 |
| 小馋猫 | 嘴里塞满 | `stuffed.zip` | 3.00 秒 |
| 小馋猫 | 舔嘴 | `lick.zip` | 3.00 秒 |
| 小馋猫 | 吃撑了 | `full.zip` | 3.12 秒 |
| 小馋猫 | 等饭 | `meal.zip` | 3.00 秒 |
| 小馋猫 | 分你一口 | `offer.zip` | 3.69 秒 |
| 小心思 | 开心 | `happy.zip` | 3.00 秒 |
| 小心思 | 狂喜 | `joy.zip` | 3.00 秒 |
| 小心思 | 委屈 | `hurt.zip` | 3.19 秒 |
| 小心思 | 嫌弃 | `dislike.zip` | 3.00 秒 |
| 小心思 | 疑惑 | `puzzled.zip` | 3.19 秒 |
| 小心思 | 恍然大悟 | `aha.zip` | 3.00 秒 |
| 小心思 | 期待 | `eager.zip` | 3.17 秒 |
| 小心思 | 害羞 | `blush.zip` | 3.17 秒 |
| 小心思 | 震惊 | `shock.zip` | 3.00 秒 |
| 小心思 | 无语 | `speechless.zip` | 3.27 秒 |
| 小心思 | 憋笑 | `giggle.zip` | 3.00 秒 |
| 小心思 | 失落 | `lost.zip` | 3.33 秒 |
| 小心思 | 不服气 | `defiant.zip` | 3.00 秒 |
| 发现与成长 | 看视频 | `video.zip` | 3.48 秒 |
| 发现与成长 | 看到精彩处 | `exciting.zip` | 3.00 秒 |
| 发现与成长 | 看得无聊 | `bored.zip` | 3.15 秒 |
| 发现与成长 | 发现喜欢的东西 | `favorite.zip` | 3.15 秒 |
| 发现与成长 | 听音乐 | `listen.zip` | 3.27 秒 |
| 发现与成长 | 认真学习 | `study.zip` | 3.50 秒 |
| 发现与成长 | 遇到难题 | `stuck.zip` | 3.00 秒 |
| 发现与成长 | 学会新本领 | `mastered.zip` | 3.00 秒 |
| 发现与成长 | 练习失败 | `failed.zip` | 3.19 秒 |
| 发现与成长 | 回忆 | `recall.zip` | 3.31 秒 |
| 发现与成长 | 想分享 | `invite.zip` | 3.00 秒 |
| 发现与成长 | 分享没人回应 | `ignored.zip` | 3.40 秒 |
| 睡前和醒来 | 打哈欠 | `yawn.zip` | 3.21 秒 |
| 睡前和醒来 | 揉眼睛 | `rub.zip` | 3.08 秒 |
| 睡前和醒来 | 强撑不睡 | `resist.zip` | 3.00 秒 |
| 睡前和醒来 | 抱玩具睡 | `plush.zip` | 3.77 秒 |
| 睡前和醒来 | 做美梦 | `dream.zip` | 3.73 秒 |
| 睡前和醒来 | 翻身 | `turn.zip` | 3.65 秒 |
| 睡前和醒来 | 起床气 | `grumpy.zip` | 3.00 秒 |

### 12 个原有动作

| 动作 | 基础片段 |
| --- | --- |
| 偷偷看你、假装没看你 | idle |
| 求摸摸、开心蹭蹭 | tap |
| 偷藏零食和护食、心虚、打喷嚏 | shy |
| 鼓脸生闷气 | angry |
| 得意 | wave |
| 玩手指 | done |
| 发呆回神 | look |
| 小鸡啄米 | hop |

主动靠近和走回原位使用 `walk.zip`。原有互动的零食、爱心等效果仍由 `pet/motion/expression_frames.py` 处理。新增的 49 组直接返回素材帧，跳过这一步。

分组、播放速率和方向见 `pet/motion/repertoire.py`，触发条件见 `pet/motion/expressions.py`。替换画稿后运行 `python -m unittest discover -s tests -p "test_expressions.py"` 检查图像内容、顺序、透明边缘和鼠标衔接。
