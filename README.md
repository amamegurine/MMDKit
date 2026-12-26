# MMDKit · UE_MMD_Template

在 Unreal Engine 5.8 里做 MMD 视频的 Python 工具包：读 PMX 和 VMD，按配置生成材质、镜头、灯光和后期，录制并烘焙头发裙子的物理，检查后排好渲染队列。

![UE](https://img.shields.io/badge/Unreal%20Engine-5.8-0E1128?logo=unrealengine)
![Python](https://img.shields.io/badge/Python-3.11%20%7C%203.10%2Btomli-3776AB?logo=python&logoColor=white)
![Dependencies](https://img.shields.io/badge/dependencies-stdlib%20only-2ea44f)

状态：0.x，接口随时会改。只在 Windows + UE 5.8 上用过。

## 功能

- 材质、灯光、后期、渲染参数都写在 TOML 里，换一个风格文件就换一种画面。
- 写入前先算计划，`--dry-run` 只看计划；重复运行不会重复创建。
- 头发、裙子的物理可以录下来，检查抖动和穿手臂，再写成固定动画；随时切回实时物理。
- 某个镜头的物理出问题时，只重录这个镜头，在镜头切换处接上。
- 按镜头换角色、换场景、换主光方向。
- 后台启动 UE，逐帧播放整首歌，录制或出检查小图。
- 只用 Python 标准库。

不包含模型、动作、镜头、音乐，也不包含物理插件。

## 环境

| 需要 | 说明 |
|---|---|
| Unreal Engine 5.8 | 启用 Python Editor Script Plugin、Editor Scripting Utilities、Sequencer Scripting、Movie Render Queue |
| Python 3.11+ | 离线工具用；3.10 需要 `pip install tomli` |
| ffmpeg | 可选，合成视频用 |

## 快速开始

1. 复制 `projects/_template` 为 `projects/<歌名>`，填 `project.toml`。
2. 离线检查：

   ```bash
   python tools/check_project.py projects/<歌名>/project.toml
   ```

3. 在 UE 的输出日志（Cmd）里运行各步骤，先加 `--dry-run`：

   ```text
   py "<MMDKit>/scripts/ue_run.py" "<project.toml>" materials --dry-run
   py "<MMDKit>/scripts/ue_run.py" "<project.toml>" materials
   ```

4. 用到 UE 物理时，录制、检查、烘焙：

   ```bash
   python tools/ue_headless.py <project.toml> record
   python tools/check_takes.py <project.toml>
   python tools/ue_headless.py <project.toml> bake --save
   ```

5. 运行 `go`，再到「影片渲染队列」里点「渲染（本地）」。
6. 渲染完：

   ```bash
   python tools/finish_frames.py <project.toml>
   ```

完整顺序和每一步的检查点见 [制作流程](docs/workflow.md)。

## 交给 agent 做

仓库自带 `AGENTS.md` 和一个 skill（`.claude/skills/mmd-video`）。在仓库文件夹里打开 Claude Code，然后说：

```text
用 mmd-video 做一支视频。UE 工程在 <路径>，模型、动作、镜头、音频在 <路径>。
```

别的 agent 会读 `AGENTS.md`，里面指向同一份流程。
它会在几个关键处停下来给你看结果，做到排好渲染队列为止，不会自己启动正式渲染。

## 步骤

`ue_run.py <project.toml> <步骤>`：

| 步骤 | 作用 | 写入 |
|---|---|---|
| `check` | 检查配置、PMX 材质清单和材质方案 | 否 |
| `character` | 核对导入的角色：骨骼、材质槽、Morph、动画长度 | 否 |
| `materials` | 渐变、母材质、实例、描边 | 是 |
| `camera` | VMD 镜头、Camera Cuts、音频、动画轨 | 是 |
| `lighting` | 角色灯、光照通道、按镜头变化 | 是 |
| `focus` | 逐帧对焦 | 是 |
| `post` | 后期盒子、边缘光、遮罩、接地影 | 是 |
| `shots` | 按镜头换角色、换场景 | 是 |
| `record` | 逐帧播放并录下骨骼（后台） | 只写缓存 |
| `bake` | 把录制写成动画并切到固定动画 | 是 |
| `physics` | 查看或切换固定动画 / 实时物理 | 切换时写 |
| `stills` | 按顺序播放并出检查小图（后台） | 只写图片 |
| `preflight` | 出片前体检 | 否 |
| `render` | 排渲染队列 | 队列 |
| `go` | 体检、排队、检查队列 | 队列 |

`shots`、`bake`、`physics` 加 `--save` 才保存序列和关卡；`bake` 新建的动画总会存盘。
任何步骤都不会启动正式渲染。

## 离线工具

| 工具 | 作用 |
|---|---|
| `tools/check_project.py` | 检查配置，输出材质方案 |
| `tools/check_fbx.py` | 导入前检查角色 FBX |
| `tools/ue_headless.py` | 后台启动 UE 跑步骤，可以同时跑几个 |
| `tools/check_takes.py` | 找录制里的跳动和穿手臂，对比几条录制 |
| `tools/plan_key_light.py` | 按脸和镜头的朝向给每个镜头排主光 |
| `tools/contact_sheet.py` | 把小图排成网页，标出偏暗的脸 |
| `tools/finish_frames.py` | 检查渲染图片，打印 ffmpeg 命令 |
| `tools/classify_ue_log.py` | 给 UE 日志里的着色器信息分类 |
| `tools/ue_mcp_scan.py` | 通过 UE 自带的 MCP 服务查询编辑器功能（只读） |

## 配置分三层

| 层 | 位置 | 内容 |
|---|---|---|
| 核心 | `mmdkit/` | 读文件、计算、操作 UE |
| 风格 | `styles/*.toml` | 渐变、材质模型、分类规则、灯光、后期、渲染参数 |
| 项目 | `projects/<歌名>/project.toml` | 路径、UE 资产、骨骼名、帧率、选用的风格、这个模型的修正 |

合并规则见 [架构说明](docs/architecture.md)。

## 文档

- [制作流程](docs/workflow.md)
- [新歌、新模型、新风格要填什么](docs/new_project_checklist.md)
- [角色导入要求](docs/character_import.md)
- [架构说明](docs/architecture.md)
- [UE 5.8 扩展：排线、清漆、灯光图案、调色](docs/ue58_extensions.md)
- [UE 5.8 功能清单](docs/ue58_features.md)
- [UE 验证清单](docs/ue_validation_checklist.md)

## 测试

```bash
python tests/run_tests.py
```

不需要 UE。`mmdkit/ue/` 里的部分要按[验证清单](docs/ue_validation_checklist.md)在 UE 里检查。

## 已知限制

- 只支持整数帧率。
- 录制和烘焙要求动作的采样帧率等于 `timing.fps`。
- 物理插件要挂在网格体的 Post Process 动画蓝图上；目前只用一种插件实测过。
- 小图来自场景捕捉，和最终渲染有细微差别。
- 没有 VMD 镜头时，硬切帧要写在 `camera.cuts`；自动推断会漏掉机位变化很小的切换。

## 素材

模型、动作、镜头、音乐的权利归各自作者。使用前读各自的条款，投稿时写上署名。
不要把这些文件提交到仓库。

## 许可证

[MIT](LICENSE)。只适用于本仓库的代码和文档，不包括你自己放进项目的素材。
