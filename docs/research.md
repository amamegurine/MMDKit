# 资料研究：MMD 着色体系与 UE5 实现能力

> 目的：提炼「哪些东西应该做成可配置能力」，而不是总结一种统一的 MMD 标准。
> 只列出本次实际打开并读过的资料（2026-10-17）。读过但没有得到所需信息的也注明了。

---

## 1. PMX 2.0 / 2.1 材质字段

**来源**：felixjones「PMX (Polygon Model eXtended) 2.0, 2.1 File Format Specifications」<https://gist.github.com/felixjones/f8a06bd48f9da9a4539f>（社区整理的规格，部分字段标为未知，评论区有更正）

材质按顺序包含：名称（日/英）、Diffuse RGBA、Specular RGB、Specular 强度、Ambient RGB、绘制标记（1 字节）、Edge 颜色 RGBA、Edge 大小、贴图索引、环境（Sphere）索引、Sphere 模式（0 关 / 1 乘 / 2 加 / 3 用追加 UV 作为 Sub Texture）、Toon 引用方式（0 = 贴图索引 / 1 = 内置 toon01~10）、Toon 值、Memo、面数。

绘制标记：bit0 不剔除背面（双面）、bit1 地面影、bit2 投影到 Shadow Map、bit3 接收影、bit4 描边（Edge）、bit5 顶点色（2.1）、bit6 点绘制（2.1）、bit7 线绘制（2.1）。

**落实到模板**：`mmdkit/pmx/reader.py` 原样读取以上所有字段（含 Memo、2.1 标记），已用雪未来 2019 的两个 PMX 实测（39 材质、313 骨骼、全部表情名读通）。

**仍不确定的点**
- 内置 Toon 的编号：规格只说「1 字节选 10 个内置 toon 之一」，没写从 0 还是 1 开始。three.js 的 MMDLoader 按 `toonIndex + 1` 命名（见 §2），模板沿用这个约定。
- VMD 镜头插值的 24 字节：没有找到一手规格。模板按实际文件推断为「6 条曲线 × (x1, x2, y1, y2)」，只用于**判断是否线性**，不实现贝塞尔求值（见 `mmdkit/vmd.py`）。

## 2. MMD 本体的 Toon / Sphere / Edge / Ambient

没有找到 MMD 官方对着色公式的说明；以下来自两个公开的「MMD 兼容渲染」实现（读的是源代码），属于「别人如何复现 MMD」的证据，不等于 MMD 本体的权威定义：

- **three.js MMDLoader.js（r160）** <https://raw.githubusercontent.com/mrdoob/three.js/r160/examples/jsm/loaders/MMDLoader.js>
  - Sphere：模式 1 → 乘（MultiplyOperation），模式 2 → 加（AddOperation）；模式 3 标注为 TODO，未支持。
  - Toon：共享 Toon 时文件名 = `toon{index+1:02}.bmp`（index = -1 → toon00）；Toon 贴图读入后旋转 90°——**MMD 的 Toon 渐变沿竖直方向**。
  - Edge：PMX 需要 `flag & 0x10` 且 `edgeSize > 0` 才描边；粗细 = edgeSize / 300（three.js 单位），颜色 = edgeColor。
  - Ambient 被当作自发光近似（有贴图时 ×0.2），注释写明「MMDToonMaterial 没有 ambient 属性」。
- **three.js MMDToonShader.js（r160）** <https://raw.githubusercontent.com/mrdoob/three.js/r160/examples/jsm/shaders/MMDToonShader.js>：Sphere 的 UV 用视空间法线 `dot(x,n), dot(y,n)` ×0.495+0.5；高光与漫反射一样经过 Toon 渐变量化。N·L 到渐变坐标的换算不在此文件里。
- **babylon-mmd mmdStandardMaterial.pure.ts** <https://raw.githubusercontent.com/noname0310/babylon-mmd/main/src/Loader/mmdStandardMaterial.pure.ts>：注释说明「Babylon 里环境色不受光源影响，而 MMD 里受影响」，默认把 Ambient 加到 Diffuse；没有 Toon 贴图时按「白色 Toon」处理（风格化渲染推荐）。
- **CodeZine（ビームマンP，2011）** <https://codezine.jp/article/detail/6035>：MME 入门文章，只确认「Toon 着色被 MMD 标准描画采用」，没有给出公式。

**结论（可配置能力）**
- Toon 贴图的方向需要开关（`ramps.*.axis`）：实测把 Toon-S.png / toonDT.png 按「竖向、上端 = 受光」采样，得到的曲线与旧工程手工导出的 CL_MMD_ToonSkin / ToonCloth 一致。
- Ambient 的用法在各实现里都不同 → 做成权重 `shading.use_pmx_ambient`，默认由 Profile 决定。
- Sphere 模式 3、PMX 2.1 的点/线绘制：模板读取但不实现（清单里会警告）。

## 3. Ray-MMD（MME 上的 PBR 渲染器）

- 仓库 README <https://github.com/ray-cast/ray-mmd>：PBR 材质（albedo / metalness / smoothness / specular / emissive）、Clear Coat、Cloth、各向异性、近似 SSS、GGX + Burley；多种灯（点、聚、太阳、矩形、圆盘、球、管、IES）、IBL 天空盒；PCF/VSM/PSSM 阴影；SSR、SSAO、SSSS、景深、泛光、色调映射（ACES 类等）。
- 材质模板 <https://raw.githubusercontent.com/ray-cast/ray-mmd/master/Materials/material_2.0.fx>：每个属性都有 `*_MAP_FROM / *_MAP_FILE / *_APPLY_SCALE / 常量` 一组宏。
- 日文非官方文档「マテリアル パラメータ」<https://github.com/gaj-cg/ray-mmd-docs-ja/wiki/8_2_%E3%83%9E%E3%83%86%E3%83%AA%E3%82%A2%E3%83%AB_%E3%83%91%E3%83%A9%E3%83%A1%E3%83%BC%E3%82%BF>：
  - `*_MAP_FROM`：0 常量、1 图片文件、2 动图、**3 PMX 贴图、4 PMX Sphere、5 PMX Toon**、6 视频/屏幕、**7 PMX Ambient、8 PMX Specular、9 PMX Specular Power（只用于光滑度）**。
  - `CUSTOM_ENABLE`（着色模型）：1 预积分皮肤、3 各向异性、4 玻璃、5 布料、6 清漆、7 次表面、**8 赛璐璐（阈值 + 阴影色）、9 Toon（边界硬度 + 阴影色）**。
- 同站「アウトライン」<https://github.com/gaj-cg/ray-mmd-docs-ja/wiki/13_1_%E3%82%A2%E3%82%A6%E3%83%88%E3%83%A9%E3%82%A4%E3%83%B3>：背面外扩法，粗细/颜色由 Ray 自己的参数决定；页面没有说读取 PMX 的 Edge 标记。
- Scrapbox「Ray-MMD」<https://scrapbox.io/motoso/Ray-MMD>：定位为「整合型渲染器」而非单一效果。

**对模板的启发**：Ray-MMD 的「每个通道指定来源（常量 / 文件 / PMX 字段）」正是「保留 PMX 原始数据、由风格决定用不用」的做法 → 模板的 `shading.use_pmx_*`、`sphere = "pmx"|"off"`、`toon.diffuse_ramp = "pmx"|<渐变名>` 都按这个思路设计。

**Ray-MMD Reforge**：搜索 GitHub 未找到可确认的一手资料，本次没有引用。

## 4. sdPBR

- 介绍页（3D-Arts）<https://3d-arts.misanyan.jp/articles/7656>：作者サンドマン；MMD 模型/配件的 PBR 着色，增加光源、体积雾、比标准 MMD 更好的阴影、色调映射、调色等。
- GitHub <https://github.com/pennennennennennenem/sdPBR>：说明书在发布包内，页面本身没有参数说明。
- 作者 MME 一览 <https://pennennennennennenem.github.io/MME/>：HDR 渲染，配套 sdToneMapper / sdSSR / sdSSGI / sdSSSSS 等后期，注明 sdToneMapper 要放在 SDR 后期之前。
- 材质一览 <https://pennennennennennenem.github.io/MME/sdPBR/index.html>：材质分 bg / body / cloth / controllable；body 里有 toonskin（两段阴影）、skinLatMiku（关闭明暗，只用底色和主光颜色）等——**同一渲染器里，Toon、半写实、无明暗可以按材质混用**。
- 作者博客 <http://karen.saiin.net/~hayase/hitori/index.html>：sdPBR 从 full.fx（舞力介入P）改起；阴影贴图需要大量手调。

**启发**：按部位选择不同材质模型（而不是全身一种）是常见做法 → 模板的 classify 规则 + 多个 `[models.*]`。

## 5. PowerShader

- 入门博客 <https://angelia-sakuraryuusui.blogspot.com/2021/01/PowerShader.html>：作者角砂糖；擅长逆光画面；自带 AutoLuminousP / DiffusionP、控制器 PMX 和预设；高光/发光部件用 NoShadow 版本去掉自影。
- 使用记录 <https://tall87.hatenablog.com/entry/2025/03/30/173231>：「灯弱 + 影强」是调法要点；需按舞台与模型调整（白色系角色需要更强的影）。

**启发**：同一种 Shader 在不同模型/舞台上参数差异很大 → 参数必须能「按项目覆盖」，不能写死在代码里；「某些材质不接收自影」需要按材质覆盖。

## 6. UE5 中可用的实现手段与限制

- **Substrate**（概述）<https://dev.epicgames.com/documentation/unreal-engine/overview-of-substrate-materials-in-unreal-engine>：Slab BSDF（Diffuse Albedo、F0/F90、Roughness、Anisotropy、SSS MFP、Fuzz、Glint），Vertical Layer / Horizontal Blend / Coverage Weight / Select；次表面类型 Wrap / Two-Sided Wrap / Diffusion（配 Subsurface Profile）/ Simple Volume；多 BSDF 光照成本成倍增加；Blendable GBuffer 每像素 1 个闭包；**半透明不支持屏幕空间 SSS**；项目关掉 Substrate 时 Substrate 材质渲染为黑。
- **5.8 发布说明** <https://dev.epicgames.com/documentation/unreal-engine/unreal-engine-5-8-release-notes>：新增 Substrate Toon BSDF + Toon Profile 资产（基于 Blendable GBuffer，**Experimental**）；MegaLights 进入 Production Ready 并支持光照通道；Movie Render Graph Production Ready。
- **ToonProfile（Python）** <https://dev.epicgames.com/documentation/en-us/unreal-engine/python-api/class/ToonProfile>：只文档化了 `settings`，并注明「每材质」「运行时不要改」；`ToonProfileStruct` 字段页面没有说明（模板使用的字段名来自旧工程里实际可用的脚本）。
- **论坛：5.8 Toon BSDF 投影发虚** <https://forums.unrealengine.com/t/5-8-preview-toon-bsdf-shadows-cast-on-surface-are-blurry/2736077>：Epic 回复原因（PCF 过度模糊修正 + VSM 为次表面放大光源）；临时办法 `r.Shadow.Virtual.SubsurfaceShadowMinSourceAngle 0`；修复不进 5.8 补丁。→ 写进 UE 验证清单。
- **UE5 Substrate 卡通着色探索（日文博客）** <https://unrealengine.hatenablog.com/entry/2025/12/22/000157>：5.8 之前用 Slab + Two-Sided Wrap 近似 Toon；内置 Toon 的阶数当时为硬编码。
- **光照通道** <https://dev.epicgames.com/documentation/en-us/unreal-engine/using-lighting-channels-in-unreal-engine>：最多 3 个；只影响**不透明材质的直接光**（半透明、遮罩不受影响）；需要 Stationary/Movable。→ 风格若依赖通道隔离角色，半透明/遮罩部位会「漏」，必须在验证清单里目视检查。
- **电影渲染画质设置** <https://dev.epicgames.com/documentation/en-us/unreal-engine/cinematic-rendering-image-quality-settings-in-unreal-engine>：时间采样比空间采样划算；采样 ≥ 8 时建议 AA = None（或提高 r.TemporalAASamples）；Render Warm Up 建立时间历史；控制台变量在渲染结束后恢复；快门时机 Open/Center/Close。
- **MoviePipelineAntiAliasingSetting（Python）** <https://dev.epicgames.com/documentation/en-us/unreal-engine/python-api/class/MoviePipelineAntiAliasingSetting>：engine/render warm up、render_warm_up_frames（GPU 粒子需要开）、use_camera_cut_for_warm_up（基于 Camera Cut 超出播放范围的部分）。
- **渲染通道** <https://dev.epicgames.com/documentation/unreal-engine/cinematic-render-passes-in-unreal-engine>：额外后期材质通道**文档要求输出 EXR**（16/32 bit）；旧工程实测 PNG 也能输出 8bit 遮罩——模板保留两种，配置检查会提示。

## 7. 研究结论

### 7.1 不同 MMD Shader 的差异（要做成开关的地方）
| 方面 | 原生 MMD | Ray-MMD | sdPBR | PowerShader 类 |
|---|---|---|---|---|
| 明暗 | Toon 贴图量化 | 连续 PBR；可选 Cel/Toon 模型 | PBR，按材质可选两段影/无明暗 | Toon 为主，强调逆光 |
| PMX 颜色 | Diffuse/Ambient/Specular 直接用 | 按通道选择来源（含 PMX 字段） | 不明（说明书在包内） | 不明 |
| Sphere | 乘/加 | 可作为任意通道来源 | 不明 | 不明 |
| 描边 | PMX Edge | 自己的参数（背面外扩） | — | — |
| 自影 | MMD 自影 | 自带阴影系统 | 自带阴影 | 部分材质关闭自影 |
| 后期 | 无 | 全套 | 全套（顺序有讲究） | 自带发光/柔光 |

### 7.2 适合放进通用配置的参数
PMX 数据的「采用开关」（Diffuse/Ambient/Specular/Sphere/Toon/Edge/双面）、材质模型选择规则、每个模型的特性开关（SSS/Fuzz/法线/高光图/各向异性/背面法线/球面法线）、渐变定义、灯光列表（类型、跟随方式、通道）、后期各项、渲染采样与格式。

### 7.3 必须由 Style Profile 决定的行为
是否用作者 Toon、阴影颜色/层数/软硬、Sphere 强度、描边来源与粗细、主光是否跟随镜头、边缘光方式（材质 / 屏幕空间 / 不用）、曝光与泛光风格、景深策略、快门角度。

### 7.4 所有风格都要处理的 UE 限制
- Substrate 必须开启；Toon BSDF 在 5.8 是 Experimental，Toon Profile 只能挂在母材质上（旧工程实测实例覆盖无效），投影发虚问题见 §6。
- 光照通道只隔离不透明材质的直接光；Lumen GI 不认通道（旧工程实测）→ 角色专用灯要把间接光强度设 0。
- 重合反向面 + 双面 = z-fighting（模板离线检测并阻止）。
- 半透明材质不支持屏幕空间 SSS；光追（Lumen 命中光照）里与视线相关的项（Sphere、边缘光、球面法线）会算错 → `raytracing_simplify` 特性。
- 从 Python 启动 MRQ 渲染会崩溃、渲染中改队列会崩溃（旧工程实测）→ 只排队。
- 大量粒子组件时 VSM 缓存失效处理可能导致 GPU 超时（旧工程两次）→ 作为渲染 cvar 选项保留，由 Profile 决定。
