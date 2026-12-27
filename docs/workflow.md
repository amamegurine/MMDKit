# 制作流程

一支 MMD 视频从素材到成片的完整顺序。每一步写清做什么、用什么命令、怎么算做完。
逐项填配置见 [new_project_checklist.md](new_project_checklist.md)，角色导入要求见 [character_import.md](character_import.md)。

命令里的写法：

- `ue <步骤>` = 在 UE 的输出日志（Cmd）里运行 `py "<MMDKit>/scripts/ue_run.py" "<project.toml>" <步骤>`
- `后台 <步骤>` = 在普通终端里运行 `python tools/ue_headless.py <project.toml> <步骤>`

## 总览

| 阶段 | 做什么 | 命令 | 做完的标志 |
|---|---|---|---|
| 1 准备 | 核对素材许可，建项目配置 | `tools/check_project.py` | 错误 0 |
| 2 角色 | 导入角色和动作 | `tools/check_fbx.py`、`ue character` | 错误 0 |
| 3 画面 | 材质、镜头、灯光、对焦、后期 | `ue materials` → `camera` → `lighting` → `focus` → `post` | 每步错误 0，重跑写调用 0 |
| 4 场景 | 摆场景，按镜头换人换景，加粒子 | `ue shots`、`ue particles` | 切换和粒子的起止都在镜头硬切处 |
| 5 物理 | 录头发和裙子，检查，烘焙 | `后台 record` → `tools/check_takes.py` → `ue bake` | 检查退出码 0 |
| 6 检查 | 整首歌抽帧看画面 | `后台 stills` → `tools/contact_sheet.py` | 没有黑脸、穿模、穿帮 |
| 7 出片 | 体检、排队、手动渲染 | `ue go`，再点「渲染（本地）」 | 队列体检错误 0 |
| 8 合成 | 核对图片，合成视频 | `tools/finish_frames.py` | 不缺帧、没有坏帧 |

## 1. 准备

1. 读模型、动作、镜头、音乐各自的使用条款，记下：能不能改、要写谁的名字、能不能商用。
2. 复制 `projects/_template`，填 `project.toml`。
3. 歌曲的缓存、渲染结果放在仓库外面自己的文件夹。模型、动作、镜头、音频**不要放进仓库**。

## 2. 角色

按 [character_import.md](character_import.md) 做。动作按 `timing.fps` 导入，后面的录制和烘焙要求两者相同。

头发和裙子有两种做法：

- 在 MMD 或 Blender 里烘焙好再导入。跳过第 5 步。
- 用 UE 里的物理插件实时算。插件放在网格体的 **Post Process 动画蓝图**里，再走第 5 步。

## 3. 画面

每一步先加 `--dry-run` 看计划，错误 0 再正式执行。

灯光要点：

- 每个镜头里脸都要受光。先录一遍动作（第 5 步），再用 `python tools/plan_key_light.py <project.toml> --out light.toml` 按脸和镜头的朝向给每个镜头排主光角度，结果贴进项目配置。
- 补光用中性颜色。彩色补光会把皮肤和衣服染偏。

## 4. 场景

- 建筑按近景、中景、远景摆，正面和背面镜头都要有东西看。
- 每套场景放在一个根物体下面，在 `[switch]` 里写哪几帧出现。
- 换人、换景都放在镜头硬切的那一帧。
- 没出场的角色只是隐藏，动作和物理照常推进，切回来时头发不会从静止开始。

## 5. 物理

实时物理的结果随帧率和起播位置变化，编辑器里看到的和渲染出来的可能不一样。所以先录下来，检查没问题，再写成固定动画。

```text
后台 record                                      整首歌录一遍（主录制）
python tools/check_takes.py <project.toml>       找一帧内跳动的头发、穿过手臂的发束
```

两个以上角色可以同时录：

```text
python tools/ue_headless.py <project.toml> --job "record --actor=A" --job "record --actor=B"
```

**某个镜头有问题**：不用改全片的参数，只重录这个镜头。

1. 从镜头前几秒开始录，换个名字：`后台 record --take=fix1 --range=1250-1400`。起始帧不同，结果就不同；可以多录几条。
2. 要临时改物理参数，写一个 Python 脚本，用 `--setup=<脚本.py>` 传进去。只改内存，不保存。
3. 对比：`python tools/check_takes.py <project.toml> fix1 fix2`，会给出可以直接粘贴的 `takes = [...]`。
4. 换段的起止放在镜头硬切处，看不出接缝。

检查通过后写成动画：

```text
ue bake --save                    写成动画并切到固定动画
ue physics                        看现在是固定动画还是实时物理
ue physics --mode=live            切回实时物理
ue physics --mode=baked           切到固定动画
```

原来的动画不会改。之后只要改了动作、物理参数、风或碰撞，就要重新录制和烘焙；改灯光、材质、场景不用。

## 6. 检查

```text
后台 stills --every=60 --alone
python tools/contact_sheet.py <小图文件夹>
```

- 看整首歌，不要只看出过问题的那几帧。最后十秒也要看。
- `--alone` 会多出两张对照图，用来量脸的亮度；偏暗的镜头会标红。
- 小图来自场景捕捉，和最终渲染有细微差别。颗粒、动态模糊以试渲为准。

## 7. 出片

1. 先渲几小段（近景、全景、最亮和最暗的场景各一段），量出每帧时间和图片大小，算好总时长和磁盘空间。
   物理已经烘焙时，在 `[style_overrides.render]` 写 `camera_cut_warmup = false`；否则每个小段都会从第 0 帧开始预热，很慢。
2. `ue go`：体检 → 排队 → 检查队列。脚本不会启动渲染。
3. 在「影片渲染队列」里点「渲染（本地）」。

想要比动作更高的帧率：在 `[style_overrides.render]` 写 `output_fps = 60`。序列不变，只在帧与帧之间多取画面，动作和镜头是插值出来的。要用整数倍。

## 8. 合成

```text
python tools/finish_frames.py <project.toml>
```

它检查图片有没有缺、有没有坏，再打印一条 ffmpeg 命令。它自己不运行 ffmpeg。

投稿说明里写上第 1 步记下的署名。

## 常见问题

| 现象 | 原因 | 处理 |
|---|---|---|
| 头发一抖一抖，换个帧率就不抖 | 物理插件用固定步长，和播放帧率对不上 | 插件改成可变步长；出片前烘焙 |
| 头发从手臂中间穿过去 | 手臂一帧移动得比碰撞体还远 | 加大手臂碰撞半径，或只重录这个镜头 |
| 预览越播音乐越对不上 | 编辑器卡顿后引擎误判不同步，重放了音乐 | 按 `preflight` 的提示改 `DefaultEngine.ini`；不影响出片 |
| 某些镜头脸是黑的 | 主光方向固定，角色转身就背光 | `tools/plan_key_light.py` |
| 高帧率出片时，每次切镜前有一张糊掉或光不对的画面 | 单相机的序列里工具不知道哪里是硬切，对焦和灯光在切换处插值 | 写全 `camera.cuts`，重跑 `focus` 和 `lighting` |
| 物体表面的闪光一颗都没有 | CPU 粒子读不了没开「允许 CPU 访问」的网格，只在日志里提示 | 用 `particles` 步骤建，它会复制一份可读的网格 |
| 粒子聚在脸上 | 脸上的骨骼又多又密，取样全部骨骼时占了大半 | 在 `bones` 里只写头发、裙子、袖子 |
| 换景时闪一下 | 切换帧不在镜头硬切上 | 对照 `ue shots` 的警告改起始帧 |
| 头发根部对、发梢穿衣服 | 碰撞体没盖住衣服外轮廓 | 用只对头发生效的碰撞体，不要动衣服自己的 |
