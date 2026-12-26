# 架构与边界

## 1. 三层（加一层覆盖）

```
┌────────────── Project Config（projects/<项目>/project.toml）──────────────┐
│ 路径、UE 资产、角色/相机/后期盒子的定位方式、骨骼名、帧率与范围、           │
│ 要用哪些 Style Profile、只属于这个模型/这首歌的材质修正                    │
└──────────────────────────────┬─────────────────────────────────────────────┘
                               │ load_project()：读 → 合并 Profile → 展开 ${...}
┌────────────── Style Profile（styles/<风格>.toml，可 extends 继承、可多个叠加）┐
│ PMX 数据采用开关、渐变、材质模型（master + features + params）、分类规则、    │
│ 风格层面的材质覆盖、灯光、后期、渲染                                          │
└──────────────────────────────┬─────────────────────────────────────────────┘
                               │
┌────────────── Core（mmdkit/，纯 Python，离线可测）────────────────────────────┐
│ pmx/reader 读 PMX → pmx/inventory 材质清单（+几何诊断）→ style/resolve 材质方案 │
│ config/loader+validate、ramps、image、vmd、anim_timing、cache、bloom_kernel、report │
└──────────────────────────────┬─────────────────────────────────────────────┘
                               │ 方案（纯数据，可 Dry Run / 写成 JSON 审阅）
┌────────────── UE 层（mmdkit/ue/，import unreal）───────────────────────────────┐
│ base（定位/写保护/资产）· matgraph · materials · camera · sequence · anim ·     │
│ lighting · focus · post · render（只排队）· preflight（只读、失败抛异常）          │
└────────────────────────────────────────────────────────────────────────────────┘
入口：scripts/ue_run.py（UE 内）、tools/check_project.py（离线）、tests/run_tests.py（离线）
```

**规则**
- Core 里没有任何审美数值。代码里出现的数值只有两类：(a) 母材质参数的「默认值」——每个实例都会被方案覆盖；(b) 工程常量（例如 Specular 0.5 ↔ F0 0.04 的换算、CSV 首行重复）。
- 模板不提供默认风格：项目配置不写 `[style] profiles` 会直接报错。
- 每个 Style Profile 都是完整、独立的描述；`extends` 只是为了少写重复内容，不存在「全局默认 Profile」。

## 2. 边界：什么放在哪里

| 内容 | Core | Project Config | Style Profile |
|---|---|---|---|
| 怎么读 PMX / VMD / 贴图 | ✔ | | |
| PMX、贴图、VMD、音频的路径 | | ✔ | |
| UE 资产路径、序列、骨骼网格体、动画 | | ✔ | |
| 角色 / 相机 / 后期盒子 / 地板怎么定位 | | ✔ | |
| 骨骼名（不同模型、不同导出方式不同） | | ✔ | |
| 帧率、帧范围、删除的切点、相机传感器 | | ✔ | |
| 某个 PMX 材质是什么部位、用哪个额外贴图、是否强制双面 | | ✔（模型专有） | ✔（通用关键字规则） |
| 用不用 PMX 的 Toon / Diffuse / Ambient / Sphere / Edge | | | ✔ |
| 材质模型（Toon / Slab / Unlit）及其特性开关与参数 | | | ✔ |
| 渐变（阴影颜色、层数、软硬） | | | ✔ |
| 灯光（单灯/多灯/只用场景灯、跟随镜头/世界空间、通道、镜头覆盖） | | | ✔ |
| 后期（曝光、泛光、色差、动态模糊、边缘光、遮罩、接地影、景深） | | | ✔ |
| 渲染（分辨率、格式、采样、预热、快门、AA、cvars） | | | ✔ |

项目配置可以用 `[style_overrides]` 对风格做「只对本项目」的局部修改（例如把 `classify.rules` 前面插几条模型专有规则：`"rules^" = [...]`）。

## 3. 材质方案的决定顺序（`mmdkit/style/resolve.py`）

1. `classify.rules` 按顺序匹配：第一条带 `model` 的命中规则决定材质模型；`continue = true` 的规则只加标签、继续往下；都没命中 → `classify.fallback`（没设就报错）。
2. 套用模型默认值：`group / master / features / params / toon / blend / two_sided / outline`。
3. PMX 数据按 `[shading]` 开关参与：`use_pmx_diffuse`（BaseTint）、`use_pmx_ambient`（AmbientAdd 权重）、`use_pmx_specular`、Sphere 模式（乘/加；贴图缺失时两者都为 0）、`edge`（pmx / profile / off）、`two_sided = "pmx"`（取 PMX 不剔除标记）、Toon 渐变名为 `"pmx"` 时用材质自己的 Toon 贴图采样成渐变。
4. Style 的 `material_overrides`。
5. Project 的 `material_overrides`（最高优先级）。

每一步都写进方案的 `trace`，Dry Run 时可以看到「这个值是谁设的」。

**母材质合并**：`group` 相同、master 相同、结构性 features（布尔/字符串）相同、Toon 渐变与设置相同、是否半透明相同 → 共用一个母材质（命名 `M_<prefix>_<group>`，半透明加 `_Translucent`）。数值型参数都是实例参数。

## 4. match 条件（分类规则与材质覆盖通用）

`index`（数字或列表）· `name` / `name_en`（完全相同）· `name_regex` · `texture`（文件名，不分大小写，可列表）· `texture_regex` · `sphere_regex` · `sphere_mode`（off/multiply/add/subtexture）· `toon`（文件名）· `flag`（PMX 绘制标记名：no_cull / ground_shadow / cast_shadow / receive_shadow / edge / vertex_color / point_draw / line_draw）· `tag`（已有标签之一）· `model`（当前模型名）· `memo_regex` · `any = [条件, ...]`（任一满足）。
多个条件同时写 = 全部满足。写错条件名会直接报错（不会静默不匹配）。

`set` 可以改：`model`（换模型时重新套用该模型默认值，之前的覆盖作废，PMX 颜色保留）、`params`、`textures`（normal / spec / strand，相对模型文件夹）、`blend`（opaque / masked / translucent / pmx_auto）、`two_sided`、`allow_coincident_two_sided`、`outline`、`tags`。

## 5. 材质模型的特性（features）

| master | 可用特性 | 说明 |
|---|---|---|
| `toon`（Substrate Toon BSDF + Toon Profile） | sphere, normal_map, world_normal_sphere, raytracing_simplify, material_rim, spec_map, strand_map, anisotropy | world_normal_sphere = 法线向「头部中心」球面混合（FaceSphere 参数，需要对焦脚本写 HeadCenter） |
| `slab`（Substrate Slab） | sphere, normal_map, spec_map, fuzz, metal_lerp, back_normal_keep, sss（"profile"）, raytracing_simplify, material_rim | spec_map = DIVA smap（RGB 强度，A 光泽）；back_normal_keep = 双面法线朝向镜头 |
| `unlit` | sphere | 无光照，颜色 + Sphere 直接输出 |

所有母材质都有 BaseTex、BaseTint、AmbientAdd；描边是独立的覆盖材质（背面外扩），由方案的 `outline` 决定挂不挂。

## 6. 可靠性设计

| 要求 | 做法 |
|---|---|
| 不按场景顺序选对象 | `ue/base.find_actor`：label / label_regex / tag / path / mesh，必须恰好 1 个 |
| 多角色、多相机 | 角色与相机都按配置定位；相机列表任意长度；镜头读 Camera Cuts（不再从关键帧推断） |
| 缓存签名完整 | `cache.py`：签名包含网格体、所有动画段（起止、偏移、播放速度、倒放、循环）、角色完整变换、骨骼、帧范围、帧率；失效时打印变化的字段 |
| 快速采样不静默出错 | `ue/anim.py`：每次抽帧与推进序列对比，误差超过阈值直接判错 |
| 严重错误让流程失败 | `Report.error` + `raise_if_errors`；体检失败抛 `FlowError`；`go` = 先体检后排队 |
| 修改资产可预览 | 所有入口支持 `--dry-run`；项目 `read_only = true` 时拒绝写入 |
| 不自动开始渲染 | `ue/render.py` 只排队，代码里没有启动渲染的调用 |
| 依赖 | 只用标准库（3.11 用 tomllib；离线 3.10 用 tomli）；UE 内无需安装任何包 |

## 7. 计划 → 执行，Dry Run 覆盖矩阵

每个修改 UE 的步骤都是 `plan()`（只读）→ 有错误就停 → `--dry-run` 到此为止 → `apply()`（写入）。
`tests/run_tests.py::TestPlanApplyStructure` 静态检查 camera / lighting / post / render 的 `run()` 顺序，并确认 `plan()` 里没有写调用。

| 步骤 | 计划阶段（Dry Run 也执行） | 仍然只能在执行阶段发现 |
|---|---|---|
| materials | 方案解析、贴图存在、Substrate 节点类存在、网格体存在、**槽名映射** | 材质图编译结果（需要在临时材质上预编译） |
| camera | VMD 读取/损坏检测、切点换算与合并、镜头区间检查、帧范围覆盖、角色定位与锚点、序列类型、动画轨/`ue.animation`、同名非相机对象冲突、音频文件与音频段范围、坐标轴校准（已有动画时） | 新建动画轨后的校准；音频时长（首次导入前未知） |
| lighting | 灯类型、同名非灯对象冲突、序列、**Camera Cuts 绑定解析与逐帧相机朝向**、MPC 存在 | — |
| focus | 眼睛骨骼、Camera Cuts、相机组件绑定、**骨骼采样抽帧验证** | — |
| post | 后期盒子、曝光/泛光/贴花所需枚举、`r.CustomDepth`、接地影的序列/脚踝骨骼/地面选择/**动画段播放速度/骨骼采样抽帧验证** | 后期材质图编译结果 |
| render | MRQ 插件、是否正在渲染、输出格式类、AA/快门/纹理流送枚举、额外通道材质、相机、序列完整路径 | 队列资产创建（5.8 无工厂类，`create_asset` 不传工厂，UE 实测可用） |

执行阶段的失败处理：本轮新建的 Actor/绑定/轨道/资产登记在 `mmdkit/ledger.py`，失败按反序删除；旧对象只在全部成功后清理；受管对象原地复用（`mmdkit/ue/lifecycle.py`）。不使用 Undo/Transaction 作为回滚。原地修改的已有对象属性不在回滚范围。

## 8. 角色导入检查

规则只有一份：`mmdkit/charcheck.py`（纯 Python）。数据来源两个：离线读 FBX（`mmdkit/fbxinfo.py`，`tools/check_fbx.py`），
或 UE 里读已导入资产（`mmdkit/ue/character.py`，只读步骤 `character`）。材质槽 ↔ PMX 的对应规则在 `mmdkit/naming.py`，
`materials` 步骤和离线检查共用，避免两边判断不一致。契约见 `docs/character_import.md`。
