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

12 个动作沿用本目录原有的 360 × 360 透明整帧和上方署名、许可。动作编排在 `pet/motion/expression_frames.py` 中。角色素材源帧率为 24 fps，播放时按动作节奏选帧，部分动作按方向做整帧镜像。小鱼干复用现有喂食道具。汗滴、爱心、喷嚏线等由播放器叠加到副本上，原素材和帧缓存保持不变。

| 动作 | 使用原片段 |
| --- | --- |
| 偷偷看你、假装没看你 | idle |
| 求摸摸、开心蹭蹭 | tap |
| 偷藏零食和护食、心虚、打喷嚏 | shy |
| 鼓脸生闷气 | angry |
| 得意 | wave |
| 玩手指 | done |
| 发呆回神 | look |
| 小鸡啄米 | hop |

动作时长和触发条件在 `pet/motion/expressions.py` 中。更新编排后运行 `python -m unittest discover -s tests -p "test_expressions.py"`，检查角色取帧、贴图和鼠标衔接。
