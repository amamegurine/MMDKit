# UE 5.8 扩展：怎么写

全部默认关闭。风格里没写这些键时，材质方案和构图签名与以前完全相同，旧项目不会重建材质。
名字、默认值和检查在 `mmdkit/ue58.py`；材质部分在 `mmdkit/ue/matplus.py`，后期部分在 `mmdkit/ue/postplus.py`。

## 卡通（`master = "toon"` 的模型）

```toml
[models.face.toon]
shadow_extinction = 40                                              # 薄处透光；影子有了深浅，排线才有层次
hatch = { pattern = "lines", lines = 4, size = 22, strength = 1.0 } # lines / cross / dots
edge_noise = { strength = 0.10, size = 5, seed = 1 }                # 明暗交界的手绘感
pattern_uv = "mesh"                                                 # mesh = 贴着模型，screen = 贴着画面（默认）
```

- 排线只画在**投影**里（引擎的做法），不画在普通明暗面上。
- 引擎的高光边缘扰动在 5.8 里取错了贴图尺寸（`ToonProfileCommon.ush` 的 `EvaluateToonProfileSpecularDither`，读源码所见，没有实测），所以没有开放。

## 灯光（`[[lighting.lights]]` 的每盏灯）

```toml
shots = [ { start = 0, color = [1, 0.9, 0.8], intensity = 3.0 },
          { start = 1241, blend = 8, color = [0.4, 0.6, 1.0], intensity = 2.4 } ]
pulse = { start = 3.54, period = 14.98, amount = 0.5, decay = 6, every = 1 }   # 单位都是帧，可以是小数
light_function = { pattern = "gear", tile = 1.0, angle = 10, spin = 20, strength = 1.0 }
megalights_shadow = "raytracing"                                    # raytracing / vsm / default
diffuse_scale = 0.1
volumetric_scattering = 0.5
```

- 图案：`window`、`blinds`、`gear`、`leaves`、`rays`。平行光用 `size` 写一个图案覆盖多少厘米。矩形光源不支持图案。
- `spin` 用的是游戏时间，不跟时间轴走，倒放或跳帧时角度不会对上。

## 后期（`[post]`）

```toml
[post.rim]
enabled = true
top = 0.6                                                           # 头顶也要边缘光
shots = [ { start = 0, left = [0.2, 0.5, 1.0], right = [0.9, 0.95, 1.0], strength = 1.3 } ]
pulse = { start = 3.54, period = 14.98, amount = 0.6, decay = 7 }

[post.grade]                                                        # 数字 = 整体；[r,g,b] = 分色
contrast = 1.12
shadows = { gain = [0.75, 0.82, 1.2] }
lut = "D:/…/look.png"
shots = [ { start = 0 }, { start = 1800, contrast = 1.2 } ]

[post.lens]
flare_intensity = 1.2
vignette = 0.8
vignette_color = [0.1, 0.0, 0.12]
grain = 0.25

[post.local_exposure]
highlight = 0.6
shadow = 0.6
```

关掉 `grade` / `lens` / `local_exposure` 里的某一项，不会把后期盒子上已经写过的值改回去（和 `fringe`、`bloom` 的老规矩一样）。

## 粒子（`particles` 步骤，写在 `project.toml` 里）

```toml
[[particles]]
name = "HairSparks"
kind = "shed"                         # shed 从骨骼洒落 / glint 物体表面闪光 / release 开头喷一下再散落
actor = "Miku"                        # 关卡里角色的标签（shed、release）
bones = ["^Tail_1[0-9]_", "^Skirt_5_"] # 骨骼名的正则；不写 = 全部骨骼
ranges = [ [240, 360] ]               # 出现的帧段（止不含），两头放在镜头硬切上
rate = 210.0                          # 每秒多少颗
start = 110.0                         # 每段开头一次洒多少颗，切镜一开始就有
gravity = 16.0                        # 厘米/秒²；正数往上飘

[[particles]]
name = "ShoeGlint"
kind = "glint"
mesh = "/Game/Props/SM_Shoe"
location = [-690.0, 80.0, 75.0]       # 物体在世界里的位置、旋转（滚、俯、偏）、缩放
rotation = [0.0, 0.0, 112.0]
scale = [2.1, 2.1, 2.1]
ranges = [ [120, 180] ]
size = [16.0, 40.0]                   # 厘米
```

- 其余参数和默认值见 `mmdkit/particles.py`。不写 `[[particles]]` 时什么都不做。
- 粒子放在序列里，关卡不改。每次运行都会整套重建，只动自己建的东西。
- 搭建时需要引擎插件 NiagaraToolsets；`tools/ue_headless.py` 会自动加载，渲染时不需要。
- 不要取样脸上的骨骼，光点会挡脸。
- 近景里看不到裙摆，想在近景里也有光点就把头发整条写进 `bones`。

## 织纹和皮革颗粒（`toon` 和 `slab` 都能用，不需要 Adaptive）

```toml
features = { …, normal_map = true, detail = "weave" }               # weave 布料 / leather 皮革
params = { …, DetailScale = 150, DetailNormal = 0.2, DetailRough = 0.12 }
```

叠在模型自己的法线贴图上。`DetailScale` 乘在模型 UV 上：近看像华夫饼就调大，看不见就调小。

## 质感（`master = "slab"` 的模型）

```toml
[models.gloss]
features = { …, coat = true, second_lobe = true, glint = true, thin_film = true }
params = { …, CoatRoughness = 0.06, HazeRoughness = 0.55, HazeWeight = 0.35, GlintDensity = 0.35, GlintScale = 60, FilmThickness = 0.045, FilmIOR = 1.5 }
```

**`glint` 目前是坏的**（实测整块变黑），先不要用。

`coat`、`second_lobe`、`glint` 需要 Substrate 的 **Adaptive** GBuffer；工程是 Blendable 时 `materials` 会在写入之前报错。
