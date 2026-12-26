# AGENTS.md

给在本仓库工作的 agent。MMDKit 是在 Unreal Engine 5.8 里做 MMD 视频的 Python 工具包。

做一支视频：按 `.claude/skills/mmd-video/SKILL.md` 一步步做。
改工具包本身：读 `docs/architecture.md`，再看下面「改代码」。

## 规则

- **正式渲染由用户启动。** `render` 和 `go` 只排队。需要渲染试看的几帧时，先问用户。
- **先看计划再写。** 会写工程的步骤先加 `--dry-run`，错误 0 再正式执行。
- **不动用户的原始素材。** 模型、动作、镜头、音频和原来的动画资产都不改。
- **不提交素材。** 模型、动作、镜头、音频、渲染结果都不进仓库。
- **先问再占用电脑。** 后台启动 UE 会占显卡和内存；用户开着这个工程的编辑器时，不要写工程。
- **只属于一首歌的修正**写进 `projects/<歌名>/project.toml` 的 `[style_overrides]` 或 `[[material_overrides]]`，不改 `mmdkit/` 和共用的 `styles/`。
- **不猜。** 角色、相机、骨骼、地面找不到或找到多个时，去查清楚或问用户，不要随便选一个。
- **如实报告。** 没跑过的就说没跑过；步骤失败就给出错误原文。
- 推送、发布、删除用户的文件，都要用户同意。

## 命令

在仓库根目录运行。Windows 终端里用 `py -X utf8` 可以避免中文乱码。

| 目的 | 命令 |
|---|---|
| 离线检查配置 | `py -X utf8 tools/check_project.py <project.toml>` |
| 后台跑一个步骤 | `py -X utf8 tools/ue_headless.py <project.toml> <步骤> [--dry-run] [--save]` |
| 只看命令不启动 | 加 `--print` |
| 同时跑几个只读步骤 | `--job "record --actor=A" --job "record --actor=B"` |
| 在编辑器里跑 | 输出日志（Cmd）：`py "<MMDKit>/scripts/ue_run.py" "<project.toml>" <步骤>` |
| 测试 | `py -X utf8 tests/run_tests.py` |

怎么算通过：`ue_headless.py` 退出码 0，输出里没有 `✘`。`⚠` 是警告，要读一遍并判断是否影响画面。
出错时先读输出里给出的日志文件，再改配置或代码。

## 改代码

- 只用 Python 标准库。不依赖 `unreal` 的计算放在 `mmdkit/`，操作 UE 的放在 `mmdkit/ue/`。
- 步骤分「计划」和「执行」：计划阶段只读，做完全部检查；有错误就一行都不写。
- 新建的对象登记到 `Ledger`，失败时自动清掉；旧对象在全部成功后才删。
- 只重建自己管理的对象，遇到别人的同类轨道就报错。
- 新行为补测试。改完跑测试，并按 `docs/ue_validation_checklist.md` 在 UE 里核对相关部分。
- UE 的行为以官方文档、引擎源码或实际日志为准；推测要写明是推测。
