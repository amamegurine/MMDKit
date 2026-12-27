[English](README.md) | 简体中文 | [日本語](README.ja.md)

# MMDKit

在虚幻引擎 5.8 里做 MMD 视频的 Python 工具包。

它读 PMX 模型和 VMD 镜头，按配置文件生成材质、灯光、镜头和后期，录制并烘焙头发裙子的物理，检查结果，最后排好渲染队列。

> [!NOTE]
> 还在开发中，配置格式可能随版本变化。日志、注释和 `docs/` 里的文档目前只有中文。

## 支持的版本

| | 版本 | 说明 |
|---|---|---|
| 系统 | Windows x64 | 在 Windows 11 上测过 |
| 虚幻引擎 | 5.8 | 在 5.8.3 和 5.8.4 上测过，不支持其他版本 |
| Python | 3.11 或更高 | 在 3.11 和 3.12 上测过。3.10 要先 `pip install tomli`。在引擎里运行时用引擎自带的 Python |
| 模型 | PMX 2.0 / 2.1 | 用来读材质信息；模型本身要以二进制 FBX 7.x 导入引擎 |
| 镜头 | VMD | 30 帧，自动换算到序列的帧率 |
| 头发裙子物理 | 挂在 Post Process 动画蓝图上的插件 | 只用 [Miyura](https://github.com/amamegurine/Miyura) 测过。动作里已经烘焙好就不需要 |
| ffmpeg | 较新的版本即可 | 可选，用来把图片合成视频 |

引擎里要启用的插件：Python Editor Script Plugin、Editor Scripting Utilities、Sequencer Scripting、Movie Render Queue。

- [功能](#功能)
- [快速开始](#快速开始)
- [交给 agent 做](#交给-agent-做)
- [步骤](#步骤)
- [离线工具](#离线工具)
- [配置](#配置)
- [已知问题](#已知问题)
- [测试](#测试)
- [相关项目](#相关项目)
- [许可证](#许可证)

## 功能

- 材质、灯光、后期、渲染参数都写在 TOML 里，换一个风格文件就换一种画面
- 加 `--dry-run` 可以先看这一步会改什么；重复运行不会重复创建
- 把实时物理算出的头发裙子录下来，检查有没有突然跳动、有没有穿过手臂，再写成普通动画；随时可以切回实时物理
- 某个镜头的物理出问题，只重录这个镜头，在镜头切换处接上
- 按镜头换角色、换场景、换主光方向
- 可以在后台运行引擎，播放整首歌来录制，或者出检查用的小图
- 只用 Python 标准库

不包含模型、动作、镜头、音乐和物理插件。

## 快速开始

1. 把 `projects/_template` 复制成 `projects/<歌名>`，填好 `project.toml`。
2. 检查配置：

   ```bash
   python tools/check_project.py projects/<歌名>/project.toml
   ```

3. 在引擎的输出日志里（输入框选 Cmd）运行各步骤，先看计划：

   ```text
   py "<MMDKit>/scripts/ue_run.py" "<project.toml>" materials --dry-run
   py "<MMDKit>/scripts/ue_run.py" "<project.toml>" materials
   ```

   `camera`、`lighting`、`focus`、`post` 也照这样跑。

4. 用引擎里的物理时，录制、检查、烘焙。烘焙前先关掉编辑器：

   ```bash
   python tools/ue_headless.py <project.toml> record
   python tools/check_takes.py <project.toml>
   python tools/ue_headless.py <project.toml> bake --save
   ```

5. 运行 `go`，再打开影片渲染队列，点「渲染（本地）」。
6. 检查渲染出的图片，拿到 ffmpeg 命令：

   ```bash
   python tools/finish_frames.py <project.toml>
   ```

完整顺序和每一步要检查什么，见[制作流程](docs/workflow.md)。

## 交给 agent 做

仓库自带 `AGENTS.md` 和一个 skill（`.claude/skills/mmd-video`）。用 Claude Code 打开这个文件夹，然后说：

```text
用 mmd-video 做一支视频。UE 工程在 <路径>，模型、动作、镜头、音乐在 <路径>。
```

别的 agent 可以读 `AGENTS.md`，里面指向同一份流程。

它中间会停几次给你看结果，做到排好渲染队列为止，不会自己开始正式渲染。

## 步骤

在编辑器里用 `ue_run.py <project.toml> <步骤>`，在后台用 `ue_headless.py <project.toml> <步骤>`：

| 步骤 | 作用 | 写入 |
|---|---|---|
| `check` | 检查配置、PMX 材质和材质方案 | 否 |
| `character` | 检查导入的角色：骨骼、材质槽、Morph、动画长度 | 否 |
| `materials` | 渐变、母材质、实例、描边 | 是 |
| `camera` | VMD 镜头、镜头切换、音频、动画轨 | 是 |
| `lighting` | 角色灯、光照通道、按镜头变化 | 是 |
| `focus` | 逐帧对焦 | 是 |
| `post` | 后期盒子、边缘光、遮罩、接地影 | 是 |
| `shots` | 按镜头显示或隐藏角色和场景 | 是 |
| `particles` | Niagara 粒子：从头发和裙子洒落、物体上的闪光、散落消失 | 是 |
| `cuts` | 出高帧率之前，修好切镜处会糊一张的关键帧 | 是 |
| `record` | 逐帧播放并录下骨骼（只能后台） | 只写缓存 |
| `bake` | 把录制写成动画并切换过去 | 是 |
| `physics` | 查看或切换固定动画和实时物理 | 切换时写 |
| `stills` | 播放整首歌并出检查小图（只能后台） | 只写图片 |
| `preflight` | 渲染前的检查 | 否 |
| `render` | 排渲染队列 | 队列 |
| `go` | 先检查，再排队，最后检查队列 | 队列 |

`shots`、`bake`、`physics` 加 `--save` 才会保存序列和关卡；`bake` 生成的动画总会存盘。
`cuts` 只改关键帧的插值方式，加 `--save` 才会保存序列。
`particles` 加 `--save` 才会保存序列，粒子资产总会存盘。搭建时要用引擎自带的 NiagaraToolsets 插件，后台运行会自动加载；渲染时不需要。
任何步骤都不会启动正式渲染。

## 离线工具

| 工具 | 作用 |
|---|---|
| `tools/check_project.py` | 检查配置，列出材质方案，提醒镜头里可疑的切镜 |
| `tools/check_fbx.py` | 导入前检查角色 FBX |
| `tools/ue_headless.py` | 在后台运行引擎里的步骤，只读的可以同时跑几个 |
| `tools/check_takes.py` | 找录制里的跳动和穿手臂，对比几条录制 |
| `tools/plan_key_light.py` | 按脸和镜头的朝向，给每个镜头挑主光方向 |
| `tools/contact_sheet.py` | 把检查小图排成一页，标出偏暗的脸 |
| `tools/watch_render.py` | 盯着渲染：报进度和剩余时间，卡住、出坏图、磁盘快满时提醒 |
| `tools/finish_frames.py` | 找缺失或损坏的图片，打印 ffmpeg 命令；可以把字幕叠到人物前面和后面 |
| `tools/check_video.py` | 拿合成好的视频和渲染图片对比：错位、重复的画面、黑帧、音画不同步 |
| `tools/classify_ue_log.py` | 给引擎日志里的着色器信息分类 |
| `tools/ue_mcp_scan.py` | 通过引擎的 MCP 服务查询编辑器功能（只读） |

## 配置

| 层 | 位置 | 内容 |
|---|---|---|
| 核心 | `mmdkit/` | 读文件、计算、操作引擎 |
| 风格 | `styles/*.toml` | 渐变、材质模型、分类规则、灯光、后期、渲染参数 |
| 项目 | `projects/<歌名>/project.toml` | 路径、引擎资产、骨骼名、帧率、选用的风格、这个模型的修正 |

更多文档：

- [制作流程](docs/workflow.md)
- [新歌、新模型、新风格要填什么](docs/new_project_checklist.md)
- [角色导入](docs/character_import.md)
- [架构说明](docs/architecture.md)
- [虚幻引擎 5.8 扩展](docs/ue58_extensions.md)
- [虚幻引擎 5.8 功能清单](docs/ue58_features.md)
- [引擎内测试清单](docs/ue_validation_checklist.md)

## 已知问题

- 只支持整数帧率，不支持 23.976、29.97
- 录制和烘焙时，动作的采样帧率要和 `timing.fps` 相同
- 检查小图来自场景捕捉，和最终渲染有细微差别
- 没有 VMD 镜头时，要把切换帧写进 `camera.cuts`；自动识别会漏掉机位几乎不变的切换
- VMD 镜头里，两个关键帧相差 1 帧才算切镜。隔 2～3 帧的切镜和逐帧烘焙的镜头只会提醒，要自己改镜头文件
- agent 用的 skill 还没有完整做过一支片子

## 测试

```bash
python tests/run_tests.py
```

不需要引擎。`mmdkit/ue/` 里的代码要按[测试清单](docs/ue_validation_checklist.md)在编辑器里检查。

## 相关项目

- [Miyura](https://github.com/amamegurine/Miyura)：头发和裙子的物理，带虚幻引擎插件。录制和烘焙就是用它测的。[左右拖动看有没有物理的区别](https://utautai.org/miyura/)
- [mmd-kinematics](https://github.com/amamegurine/mmd-kinematics)：纯 Python 读 PMX 和 VMD，算出每根骨骼的姿势（包括 IK），不用打开 Blender 或虚幻引擎。MMDKit 不依赖它
- [utautai.org](https://utautai.org/)：作者的网站，有用 MMDKit 做的视频

## 许可证

[MIT](LICENSE)，适用于本仓库的代码和文档。

模型、动作、镜头、音乐的权利归各自作者。使用前先读条款，发布时写上署名，不要把这些文件提交到本仓库。
