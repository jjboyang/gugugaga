# 大肥鱼工程维护

本工作目录用于维护大肥鱼桌宠工程。

- GitHub 仓库：https://github.com/jjboyang/gugugaga
- 主分支：`main`
- 在现有工程上继续开发，保留企鹅与大肥鱼角色切换功能。
- 项目入口为 `pet_app.py`；交互、动画与番茄时钟代码位于 `pet/`；测试位于 `tests/`。
- 开始修改前先检查工作区状态并阅读相关说明，保留已有的未提交改动。
- 功能修改后运行相关测试；完整测试命令为 `QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests`。
- 提交时说明改动与验证结果；不提交凭据、本地环境文件或个人专注记录。
- 修改大肥鱼动作前先看[动作复盘](docs/animation-review.md)。每次发现问题，记录可复现的画面、原因、修正和下次如何检查。验收要看实际动作，不能仅凭帧数或测试通过就判定合格。
