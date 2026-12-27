# 需要在 UE 里验证的项目

改动后要在 UE 里逐项确认。全部在工程副本里做：同一个关卡里的灯、相机、后期盒子是共享的。
`read_only = true` 的项目只能跑 `check` / `preflight` / `--dry-run`。

运行方式（UE 输出日志 → Cmd）：
```
py "<MMDKit>/scripts/ue_run.py" "<project.toml>" <步骤> --dry-run
```

## 1. 入口与基础设施

| # | 检查 | 怎么判断通过 | 相关代码 |
|---|---|---|---|
| 1.1 | `py "<脚本>" 参数...` 是否把参数传进 `sys.argv` | `check` 步骤能打印项目名；不行就用 `MMDKIT_ARGS` 环境变量 | `scripts/ue_run.py` |
| 1.2 | UE 内 `tomllib` 可用（Python 3.11） | `check` 不报 ImportError | `config/loader.py` |
| 1.3 | 重复运行时 mmdkit 模块会被重新加载（改了代码不用重启编辑器） | 改一行日志文字再跑，输出变化 | `scripts/ue_run.py` |
| 1.4 | `read_only = true` 时所有写操作被拒绝 | 对一个 `read_only = true` 的项目跑 `materials`（不加 --dry-run）→ 立即报错，没有任何资产变脏 | `ue/base.ensure_writable` |
| 1.5 | `--dry-run` 不改动任何资产 | 跑完后内容浏览器没有新的星号（未保存）资产 | `report.action` |
| 1.6 | 世界分区加载 | `find_actor` 能找到未加载区域里的 Actor（只加载受管对象） | `ue/base.load_managed_world_partition_actors` |
| 1.7 | `actors.character = { mesh = ... }` 只匹配 1 个；关卡里放第二个同网格体角色时报错 | 两种情况分别跑 `check` | `ue/base.find_actor` |

## 2. 材质

| # | 检查 | 怎么判断通过 |
|---|---|---|
| 2.1 | **编译检查**：`MaterialEditingLibrary.get_statistics(m).num_pixel_shader_instructions == 0` 是否真的代表编译失败 | 故意把一个节点连错（例如把 float3 接到只接 float 的引脚）→ 应报错；正常材质指令数 > 0。若不可靠，换其他判断方法 |
| 2.2 | Substrate Toon BSDF 的引脚名（`MaterialExpressionSubstrateToonBSDF` 的输入） | 母材质打开后节点全部连上，没有断线；`matgraph.pins()` 打印的名字和连接用的名字一致 |
| 2.3 | Toon Profile 曲线：CSV 导入后渐变方向对不对（0 = 背光 / 1 = 受光） | 导入后的曲线和风格里的渐变逐点比较；脸部阴影出现在背光侧 |
| 2.4 | `type = "texture"` 渐变的采样轴（`v_top_lit`） | 用 classic 示例风格，PMX toon 采样结果和 MMD 里同一材质的阴影颜色一致 |
| 2.5 | Toon Profile 只挂在母材质上生效（5.8 实例覆盖无效的经验） | 改 Profile 后实例跟着变 |
| 2.6 | 参数「设置后读回」 | 日志里没有「参数读回不一致」；随机抽几个实例在编辑器里核对 |
| 2.7 | 槽位按名字匹配 | 日志列出全部槽按名字匹配；若骨骼网格体导入时槽名被改，按提示决定是否打开 `ue.slot_order_fallback` |
| 2.8 | `world_normal_sphere` 需要 MPC 的 `HeadCenter`：没跑 focus 步骤前脸部法线是否异常 | 先 materials 后 focus，再看脸 |
| 2.9 | 描边覆盖材质（背面外扩）宽度单位是否符合预期 | 和参考截图对比 |
| 2.10 | **指甲是否发黑** | Sphere 贴图缺失的材质（例如指甲）：缺失时 → 乘/加都 0，应和底色一致 |
| 2.11 | 双面 + 重合反向面：#3 百褶裙是否闪烁 | 动态镜头里放大检查 |
| 2.12 | `-nomaterialtranslationddc` 启动参数仍然需要（UE-388460） | 不带参数启动，看 Toon 着色是否丢失 |

## 3. 动画采样与缓存

| # | 检查 | 怎么判断通过 |
|---|---|---|
| 3.1 | `AnimPoseExtensions.get_anim_pose_at_time` + `get_bone_pose(..., WORLD)` 返回的是组件空间还是世界空间，是否需要乘角色变换 | 验证帧误差 < 1 cm（日志「骨骼采样验证」） |
| 3.2 | 段时间换算：播放速度 ≠ 1、倒放、`start/end_frame_offset`、循环 | 在复制的序列里改这些属性，验证帧误差仍 < 1 cm |
| 3.3 | 段重叠时取哪一段（代码假设「后加入的段优先」） | 两段重叠时验证误差 |
| 3.4 | 定格最后一帧的第二段动画 | 第二段内抽帧验证 |
| 3.5 | 缓存失效：改角色缩放 / 播放速度后日志打印「缓存失效：变化的字段 …」 | |
| 3.6 | 误差超过阈值时步骤失败（不是警告后继续） | 把 `tol_cm` 临时改成 0.0001 → 应报错 |

## 4. 镜头

| # | 检查 | 怎么判断通过 |
|---|---|---|
| 4.1 | VMD 坐标换算：用 `camera.calibration` 自动选轴，头骨平均误差应在几 cm 以内 | 日志「坐标轴校准」 |
| 4.2 | 只重建本模块的相机、Camera Cuts、音频；其他轨道（灯光、MPC、特效）原样保留 | 在复制的序列里先记下轨道列表，跑完对比 |
| 4.3 | Camera Cuts 段里的相机绑定 ID 能匹配到 `actors.cameras`（`sequence.shots`） | preflight 打印的镜头数 = VMD 切点数 − `cuts_removed` |
| 4.4 | `child_bindings` 用显示名比较父绑定是否可靠 | 相机组件的焦距/对焦轨能找到 |
| 4.5 | 非线性插值的 VMD：按 MMD Bezier 精确采样（已实测：逐帧位置/旋转一致） | 换一个非线性 VMD 再对照一次 |
| 4.6 | `MovieSceneTimeWarpVariant(fixed_play_rate=1.0)` 在 5.8 能设置 play_rate | 动画段播放速度显示 1.0 |

## 5. 灯光

| # | 检查 | 怎么判断通过 |
|---|---|---|
| 5.1 | `follow = "camera"`：切镜帧常量插值，主光方向随镜头跳变 | Sequencer 里逐帧看 |
| 5.2 | 光照通道对**遮罩/半透明**材质是否生效（文档：只影响不透明材质的直接光） | 眼睫毛、镜片在角色灯下的表现；不行就在风格里注明 |
| 5.3 | 间接光强度 0 → 角色灯不照亮舞台（Lumen 不认光照通道） | |
| 5.4 | MegaLights 打开时 `megalights = false` 的灯是否被排除 | 若项目开 MegaLights |
| 5.5 | Toon 阴影模糊：`r.Shadow.Virtual.SubsurfaceShadowMinSourceAngle 0` 的规避是否需要 | 对比脸部阴影边缘 |
| 5.6 | 场景里其他灯照到角色通道时警告 | 临时把一盏舞台灯加上通道 1 |
| 5.7 | `shot_overrides` 按镜头起始帧生效 | 写一个覆盖再看 |

## 6. 后期与对焦

| # | 检查 | 怎么判断通过 |
|---|---|---|
| 6.1 | 卷积泛光核 EXR 导入（HDR、不生成 Mip、不流送） | 泛光形状和 `[post.bloom.kernel]` 的设置相符 |
| 6.2 | 边缘光后期材质（深度落差）位置 `before_dof` | 和参考画面对比 |
| 6.3 | 对焦烘焙：焦距 → 光圈规则、眼前 2 cm | 焦点落在眼睛上；Sequencer 里对焦距离曲线连续 |
| 6.4 | 对焦步骤写 MPC 的 HeadCenter / HeadFront | 脸部球面法线跟随头部 |
| 6.5 | 接地影烘焙：帧率读 `timing.fps`、处理播放速度 | 换 60fps 测试序列看是否对齐 |
| 6.6 | 遮罩通道（matte）用 PNG 输出时的精度（文档建议额外通道用 EXR） | 看遮罩边缘有没有量化台阶 |

## 7. 渲染排队与体检

| # | 检查 | 怎么判断通过 |
|---|---|---|
| 7.1 | 枚举名：`AntiAliasingMethod.AAM_*`、`MoviePipelineShutterTiming.FRAME_*`、输出类 `MoviePipelineImageSequenceOutput_*` | 排队后在「影片渲染队列」里打开配置逐项核对 |
| 7.2 | `texture_streaming = "disabled"` 对应的枚举类名/值（代码用 `MoviePipelineTextureStreamingMethod`，找不到就跳过） | 配置里纹理流送显示「禁用」；找不到枚举时日志有警告 |
| 7.3 | 快门角度写进每台相机的动态模糊量（90° = 0.25） | |
| 7.4 | 渲染步骤**只排队**：跑完后没有开始渲染 | |
| 7.5 | 同名任务原地复用、其他任务取消勾选（渲染窗口开着时不要跑） | |
| 7.6 | `go` = 排队前体检 → 排队 → 队列体检；排队前体检失败时不排队 | 把后期盒子标签改成不存在的值跑 `go`：停在排队前体检，队列不变 |
| 7.7 | preflight 默认不保存；`--save` 只保存本项目路径下的资产 + 当前关卡 | 另改一个项目外的资产不保存，跑 `preflight --save`：它仍未保存，日志列出它 |
| 7.8 | 与参考成片做单帧对比（需要渲染） | 在副本里渲 3–5 个关键帧，同帧比较 |

## 8. 录制、烘焙、换人换景、后台启动

| # | 步骤 | 通过标准 |
|---|---|---|
| 8.1 | `ue_headless.py … physics` | 十几秒后自动退出，列出每个角色现在是固定动画还是实时物理 |
| 8.2 | `ue_headless.py … record --range=<短区间>` | 帧数 = 区间长度，没有错误 |
| 8.3 | 完整 `record`，再跑 `check_takes.py` | 能读到主录制；已知有问题的帧会列出来 |
| 8.4 | `bake`（先不加 `--save`） | 对齐偏移 0，读回最大差 < 0.01 |
| 8.5 | 有换段时，看接缝前后各一帧 | 接缝帧起是补录的动作，前一帧还是主录制 |
| 8.6 | `physics --mode=live` 再 `--mode=baked` | 状态正确，段数恢复 |
| 8.7 | `shots` 连跑两次 | 第二次不增加绑定和轨道；换段帧和前一帧显示正确 |
| 8.8 | `stills --frames=…` | 镜头和序列一致，画面里没有编辑器自带的物体 |
| 8.10 | 单相机工程写 `camera.cuts` 后跑 `focus`、`lighting` | 每个硬切前一帧的对焦和灯光关键帧是「保持」；`shot_overrides` 按镜头生效 |
| 8.11 | 填 `[[particles]]` 后跑 `particles --save`，再渲几帧 | 光点只在写的帧段里出现；从写的骨骼散出，原点附近没有一小团；`glint` 在物体表面，亮起后熄灭 |
| 8.12 | 写 `camera.cuts` 和 `output_fps = 60` 后跑 `preflight --stage=pre`，再跑 `cuts` 两次 | 体检会提醒切镜处的关键帧；`cuts` 第二次报「不用改」 |
| 8.9 | `[style_overrides.render] output_fps = 60` 后 `render` | 队列里「使用自定义帧率」打开，值是 60 |

在 UE 5.8 上实测过 8.1～8.9（两个角色、4892 帧、30 fps 序列）。8.9 渲过 4 段各 1 秒：每段 60 张，帧号连续。
8.12 实测过提醒和修改（94 个切镜），修改后立即复查没有遗漏。加 `--save` 存盘后重新启动 UE 再跑一次，报「不用改」。`camera --dry-run` 对隔 2 帧的切镜和逐帧烘焙的镜头都给出了提醒。
后台保存关卡已实测。`bake --save` 和 `shots --save` 用的是同一个保存函数，没有单独实测。
