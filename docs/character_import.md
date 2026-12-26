# 角色导入契约（通用）

本文只写「角色（骨骼网格体 + 动作）要满足什么，MMDKit 才能接着用」，**与 FBX 是怎么做出来的无关**（MMD 导出、Blender、别的软件都行）。
任何一个具体项目的数值、材质名、脚本参数都不写在这里；那些属于项目自己的 `project.toml` 或参考资料。

## 1. 契约

| # | 要求 | 不满足会怎样 | 谁检查 |
|---|---|---|---|
| 1 | FBX 是**二进制** FBX 7.x（不支持 ASCII） | 离线检查直接报错 | `tools/check_fbx.py` |
| 2 | 有骨架（LimbNode）且网格有蒙皮 | 无骨骼/无蒙皮 → 错误 | 离线 + UE |
| 3 | `[bones]` 里每个角色（头/眼/足…）至少有一组候选骨骼名完整存在 | 错误 | 离线 + UE |
| 4 | **物理最后都要变成骨骼关键帧**：导入前烘焙好，或者在 UE 里录制再 `bake`（见 workflow.md §5）；不依赖 UE Physics Asset | 动画里没有曲线 → 错误；有 Physics Asset 只提示 | 离线 + UE |
| 5 | Morph Target 只有 FBX 带 Shape Key 才有；没有就只能靠骨骼表情 | 默认只提示；项目靠 Morph 时设 `require_morphs = true` 变成错误 | 离线 + UE |
| 6 | 材质名能按 `mmdkit/naming.py` 的规则对上 PMX 材质名（去 `.001`、忽略符号和大小写，重名按顺序） | 对不上 → 错误；确认顺序无误可设 `ue.slot_order_fallback = true` | 离线 + UE |
| 7 | 动画长度 ≥ 序列长度 | 动画较短：默认警告，camera 步骤定格最后一帧（`camera.hold_last_frame`）；`short_animation = "error"` 可升级为错误 | 离线 + UE |
| 8 | FBX 帧率 = `timing.fps` | 不同则警告（UE 按时间重采样） | 离线 |
| 9 | 动画和网格体用同一个骨架 | 不同 → 错误 | UE |

观察（不是 UE 保证）：UE 5.8 导入 Blender 导出的 `足.L` 时骨骼名成为 `足_L`。离线检查两种写法都接受并给出提示；以 UE 里 `character` 步骤读到的真实名字为准。

## 2. 离线检查（导入 UE 之前）

```
python tools/check_fbx.py <角色.fbx> [<project.toml>] [--json 概要.json]
```

只读 FBX 文件结构，不转换、不依赖第三方库。只给 FBX 时只看文件本身；再给 `project.toml` 就按项目的 `[bones]`、`[timing]`、PMX 材质名、`[character_import]` 核对（读配置需要 Python 3.11+ 或 `pip install tomli`）。FBX 路径也可只写在配置的 `[character_import] fbx` 里。有错误退出码为 1。
报告内容：导出者、版本、坐标轴与单位、帧率、骨骼/网格/材质数量、Shape Key 数量、动画秒数、曲线数量。

## 3. UE 里的只读检查（导入之后）

```
py "<模板>/scripts/ue_run.py" "<project.toml>" character
```

只读，不写资产、不保存、不改关卡。核对骨骼名、材质槽 ↔ PMX、Morph Target、Physics Asset、动画骨架与长度，
并把骨骼网格体和动画的 `asset_import_data` 里能读到的导入设置逐项打印出来——**导入时选了什么，以资产里的记录为准，不靠记忆**。
没读到的项会警告「无法读取」，不会当作通过。

## 4. 项目配置

```toml
[character_import]
fbx = ''                     # 角色 FBX 路径（供 check_fbx.py --config 使用，可空）
require_morphs = false       # true：没有 Shape Key 就报错
short_animation = "warn"     # 动画比序列短：warn / error
```

## 5. 制作流程参考（上游步骤，MMDKit 不负责）

契约只规定结果。把「角色 + 动作」做成满足契约的 FBX，常见的一条路径是 **MMD → MMDBridge 导出 VMD → Blender（mmd_tools）→ FBX → UE 旧版 FBX 导入器**。下面只写与具体项目无关的要点；帧数、路径、软件版本、导出面板选项、动作的署名要求，都写进**各项目自己的 README**，不进本仓库。

1. **先烘焙再导出。** MMD 运行时才会算的东西（付与亲、骨骼 Morph、物理）在 UE 里没人替你算。导出动作时选「把这些结果录成骨骼关键帧」的方式（MMDBridge 的 `vmd_mode2` 脚本按其脚本注释是这样做的；`mode1` 则留给运行时再算，二者区别请以脚本注释为准）。**物理是否真的已是关键帧，不要假设**：导出 FBX 后用 `tools/check_fbx.py` 看曲线，再在 UE 里播放看头发、裙子有没有动。
2. **只载入一份动作。** 动作 VMD 和口型 VMD 若有重叠的表情帧，叠加会出问题；用哪份由项目决定，别两份同时叠。
3. **导出帧范围用动作自己的帧率**，不是 UE 序列的帧率。物理要从第 0 帧顺序播放才对。
4. **Blender 导入后看导入日志**：`not found bone` / `not found shape key` 的数量应接近 0；很多说明骨骼名或 Morph 对不上。
5. **导出 FBX 后先离线检查**（§2），**导入 UE 后再跑 `character` 步骤**（§3）；导入选项以资产里记录的为准。
6. **脸是否会动是关键假设**：骨骼 Morph 被烘进骨骼后表情靠骨骼动画；UE 的 Morph Target 只认顶点 Morph（Shape Key）。先在 UE 里播放确认，再做材质和灯光。
7. 回到 MMDKit：填 `[ue] skeletal_mesh / animation / sequence` 和 `[actors] character`，走 `check` → 各步骤 `--dry-run`。

## 6. 范围与未验证

- 本契约不规定导出软件的参数；导出软件的面板选项请由使用者记录在**自己项目**的 README 里。
- `character` 步骤只在 UE 5.8、一个 FBX 角色上实测过；别的导入方式可能有读不到的项目，会明确警告。
- 离线 FBX 读取已在 Blender 导出的文件上核对过结构；其他导出软件未核对。
