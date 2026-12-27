---
name: mmd-video
description: 用 MMDKit 在 Unreal Engine 5.8 里做一支 MMD 视频，从建项目配置到排好渲染队列。用户说要做 MMD 视频、给一首歌配画面、录制或烘焙头发裙子物理、检查穿模和黑脸、排渲染时使用。
---

# 做一支 MMD 视频

先读仓库根目录的 `AGENTS.md`（规则和命令）。每个阶段的原理见 `docs/workflow.md`，配置怎么填见 `docs/new_project_checklist.md`。

下面 `HL` 表示 `py -X utf8 tools/ue_headless.py <project.toml>`。

**停**：标了「停」的地方，把结果给用户看，等回答再继续。

## 0. 问清楚

开工前确认，缺的一次问完：

- UE 工程（`.uproject`）在哪，关卡和序列叫什么；能不能直接写这个工程，还是先复制一份。
- PMX、动作、镜头 VMD、音频的位置；各自的使用条款有没有限制。
- 角色是否已经导入 UE。没有就按 `docs/character_import.md` 说明要求，由用户导入。
- 帧率、总帧数、分辨率、想要的画面风格。
- 头发裙子：已经烘焙在动作里，还是用 UE 的物理插件实时算。

检查 UE 工程启用了 Python Editor Script Plugin、Editor Scripting Utilities、Sequencer Scripting、Movie Render Queue。没启用就告诉用户，同意后再改 `.uproject`，改之前备份。

## 1. 配置

1. 复制 `projects/_template` 为 `projects/<歌名>`，填 `project.toml`。缓存和输出放在仓库外面。
2. 后台运行要填 `[headless] map`；要让 agent 排队，再写：

   ```toml
   [style_overrides.render]
   save_queue_asset = true
   ```

3. `py -X utf8 tools/check_project.py <project.toml> --alpha`，修到错误 0。看一遍每个材质被分到哪个模型，分错的在 `[style_overrides.classify]` 里加规则。
4. `HL character`，修到错误 0。骨骼名以它打印的为准。

**停**：给用户看材质分类、帧范围、角色检查结果。

## 2. 画面

按顺序，每步先 `--dry-run`，错误 0 再正式跑：

```text
HL materials
HL camera
HL lighting
HL focus
HL post
```

- 没有镜头 VMD 时跳过 `camera`，相机由用户在序列里做好，并把硬切帧写进 `camera.cuts`。
- 需要按镜头换人换景时填 `[switch]`，跑 `HL shots`，确认后 `HL shots --save`。
- 需要粒子时填 `[[particles]]`，跑 `HL particles --dry-run`，确认后 `HL particles --save`。起止放在镜头硬切上，不要从脸上的骨骼散。

**停**：`HL stills --every=300 --alone` 出十几张小图，再跑 `py -X utf8 tools/contact_sheet.py <小图文件夹>`，请用户看风格和构图。

## 3. 物理（用了 UE 物理插件才做）

1. 填 `[physics]`。`bones` 写受物理影响的骨骼名前缀。
2. `HL record` 录整首歌。几个角色时用 `--job` 分开同时录。
3. `py -X utf8 tools/check_takes.py <project.toml>`。
   - 退出码 0：继续。
   - 输出「没有检查」：补 `strands` 或 `[physics.limbs]` 后重跑。不能当作通过。
   - 有问题：对那个镜头换几个起始帧重录，例如 `HL record --take=fix1 --range=<镜头前 3 秒>-<镜头末尾>`，再把几条录制一起交给 `check_takes.py` 对比，把它给出的 `takes = [...]` 写进配置。换几次起点都不行，再用 `--setup=<脚本.py>` 试物理参数。
4. `HL bake --save`，再用 `HL physics` 确认是「固定动画」。

以后改了动作、物理、风或碰撞，重做这一阶段。

## 4. 灯光细调

1. 有录制时：`py -X utf8 tools/plan_key_light.py <project.toml> --out light.toml`，把内容合并进项目配置，重跑 `HL lighting`。
2. 没有录制就跳过，由用户指定每个镜头的角度。

## 5. 全片检查

```text
HL stills --every=60 --alone
py -X utf8 tools/contact_sheet.py <小图文件夹> --project <project.toml>
```

- 自己看完每一张，不要只看工具标红的：黑脸、过曝、穿模、场景穿帮、换景位置不对。
- 从第 0 帧看到最后一帧。用户指出的某一帧只是例子，同类问题要全片找一遍。
- 改完只重出受影响的帧，最后再全片出一遍。

**停**：给用户看全片小图和还没解决的问题。

## 6. 排队

1. 要出 60 帧：写 `output_fps = 60`，跑 `HL cuts --dry-run`，确认后 `HL cuts --save`。
   `HL preflight`，修到错误 0。
2. `HL go`。队列存成 `<content_root>/MRQ_<项目名>`。
3. 告诉用户：打开编辑器 → 影片渲染队列 → 载入这个队列 → 点「渲染（本地）」。先渲几秒，量出每帧时间和图片大小，再决定渲全片。

**到此为止。** 不要自己启动正式渲染，除非用户在对话里明确要求。

## 7. 渲染之后

`py -X utf8 tools/finish_frames.py <project.toml>` 检查缺帧和坏帧，把打印的 ffmpeg 命令交给用户。要叠歌词或 PV 素材就先填 `[overlay]`（`docs/workflow.md` §8）。
合成后跑 `py -X utf8 tools/check_video.py <project.toml> <视频.mp4>`，退出码 0 才算完成。
用户开始渲染后想有人盯着，就在后台跑 `py -X utf8 tools/watch_render.py <project.toml>`。
提醒用户在投稿说明里写上模型、动作、镜头、音乐的署名。
