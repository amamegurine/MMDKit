# 新歌 / 新模型 / 新风格：要填或新增哪些文件

整支片子的先后顺序见 [workflow.md](workflow.md)；本文只讲配置怎么填。

## A. 新歌（同一个模型、同一种风格）

1. 复制 `projects/_template` → `projects/<歌名>/`。
2. 填 `project.toml`：
   - `[project] name`
   - `[paths]`：`camera_vmd`、`audio`、`output_dir`、`kit_dir`、`cache_dir`（放在**新项目自己的**文件夹里）
   - `[ue]`：`sequence`、`animation`（明确写出动画资产）、`map`
   - `[actors]`：`character`、`cameras`、`post_volume`
   - `[timing]`：`fps`、`frame_range`、`audio_offset_frames`
   - `[camera]`：`cuts_removed`、`axis` 或 `calibration`
   - `[style] profiles`：沿用之前的风格名
   - 用到才写：`[switch]`（按镜头换人换景）、`[physics]`（录制和烘焙头发裙子）、`[headless]`（后台启动）
3. 模型相关的项（`[paths] model_dir/pmx/texture_search`、`[bones]`、`[style_overrides.classify]`、`[[material_overrides]]`）可以直接从上一个用同一模型的项目复制。
4. 离线检查：`python tools/check_project.py projects/<歌名>/project.toml --alpha`
5. UE 里：`check` → 各步骤先 `--dry-run` → 去掉 `--dry-run` 执行 → `preflight` → `render`（只排队）→ 人工点渲染。

## B. 新模型

在 A 的基础上，还要：

0. 先按 `docs/character_import.md` §5 把角色和动作做成 UE 的骨骼网格体和动画（MMDKit 不负责这一步；项目专有的帧数、路径、导出选项记在项目自己的 README）。

1. `[paths] model_dir / pmx / texture_search`（额外贴图文件夹、MMD 的 Data 文件夹用于共享 toon）。
2. `[ue] content_root / material_dir / instance_dir / texture_dir / skeletal_mesh`。
3. `[bones]`：打开 PMX 或 UE 骨骼树核对名字（Blender 导出可能改成 `_L/_R`）。
4. 跑 `python tools/check_project.py <project.toml> --alpha --out <文件夹>`，打开输出的 `inventory.json` 和 `plan.json`：
   - 每个材质被分到哪个模型、`trace` 里是哪条规则决定的；
   - 分错的：在 `[style_overrides.classify] "rules^"` 里加模型专有规则（按名字 / 贴图 / index）；
   - 双面 + 重合反向面的错误：确认是否真要双面，确实要就在覆盖里写 `allow_coincident_two_sided = true`；
   - 贴图 alpha 统计（`--alpha`）：决定哪些材质 `blend = "masked"` / `"translucent"`；
   - Sphere / Toon 贴图缺失的警告。
5. 法线 / 高光 / 发丝贴图：在 `[[material_overrides]] set.textures` 里指定（相对 `model_dir`）。
6. UE 里：确认槽位名和 PMX 材质名一致（`materials --dry-run` 的日志）。
7. 导入前跑 `python tools/check_fbx.py <角色.fbx> <project.toml>`，导入后跑 `ue_run.py <project.toml> character`；契约见 `docs/character_import.md`。

## C. 新风格

1. 在 `styles/` 新建 `<风格名>.toml`（可以从三个示例之一复制：`mmd_classic_example`、`mmd_game_example`、`soft_pbr_example`；它们只是示例，没有哪个是默认）。
2. 需要写的表：
   - `[meta] description`（可选 `extends = "<另一个风格>"`）
   - `[shading]`：PMX 的 diffuse / ambient / specular / sphere / edge 用不用
   - `[ramps.*]`：渐变（points / step / bands / texture）
   - `[models.*]`：至少一个；每个写 `master`、`group`、`features`、`params`，toon 模型写 `toon`
   - `[classify]`：`fallback` 必填；通用 `rules`
   - `[lighting]`：`rig = "lights"`（脚本建灯）或 `"scene_only"`（不建灯，只设光照通道），以及 `[[lighting.lights]]`
   - `[post]`、`[post.*]`：用到的才写；`enabled = false` 或不写 = 不处理
   - `[render]`
3. 项目里改 `[style] profiles = ["<风格名>"]`；只想局部试验可以叠加：`profiles = ["基础风格", "试验差异"]`。
4. `python tools/check_project.py <project.toml>` 检查枚举和引用（渐变名、模型名、灯光字段）。

## D. 风格之外，项目临时想改一点

写在项目的 `[style_overrides]`，不要改风格文件：
```toml
[style_overrides.post.bloom]
intensity = 0.5

[style_overrides.classify]
"rules^" = [ { match = { name = "髪飾り" }, model = "metal" } ]   # 插到最前
```
合并规则：表逐层合并；键名后缀 `+` = 列表追加，`^` = 列表前插；值 `"__delete__"` = 删除这个键。
