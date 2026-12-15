# 轻压 MediaSqueeze

[![CI](https://github.com/libai4hao/media-squeeze/actions/workflows/ci.yml/badge.svg)](https://github.com/libai4hao/media-squeeze/actions/workflows/ci.yml) [![Release](https://img.shields.io/github/v/release/libai4hao/media-squeeze?label=release)](https://github.com/libai4hao/media-squeeze/releases/latest)

一个简洁的音视频 / 图片压缩 GUI：拖进来、选预设、点开始。底层是 ffmpeg，参数按实测结论调过（见 `docs/测试报告.md`）。

纯本地工具：不联网、不收集任何数据，压完的东西只留在你自己的磁盘上。

## 用法

1. 运行 `MediaSqueeze.exe`（单文件，免安装，从 [Releases](https://github.com/libai4hao/media-squeeze/releases/latest) 下载），或 `python app\app.py`。ffmpeg 不含在内，见下面「ffmpeg 从哪来」。
2. 把视频 / 音频 / 图片（或整个文件夹，只扫第一层）拖进窗口。
3. 选预设、拖画质滑块，点「开始压制」。
4. 输出默认落在源文件旁边，文件名加 `_min`；也可指定输出文件夹。

双击任务行：成功的直接播放成品，**失败的弹出 ffmpeg 最后的错误输出**。「打开输出目录」跳到成品位置。

![界面](docs/screenshot.png)

## 预设

| 预设 | 编码器 | 基准参数（`presets\` 备份） | App 默认（滑块 58） | 适合 |
|---|---|---|---|---|
| 电影 / 真人 | x265 | CRF 23 · medium · aq-mode 2 | CRF 23 | 实拍电影、剧集，收藏级 |
| 动漫 / 番剧 | x265 | CRF 23 · medium · tune animation · psy 调优 | CRF 23 | 线条、平涂、渐变天空 |
| 兼容模式 | x264 | CRF 20 · medium · High profile | CRF 23 | 老电视、老手机、剪辑软件 |
| 硬件极速 | AMD HEVC | QP 24 · balanced | QP 25 | 批量出片，速度约 9 倍 |
| 音频 | Opus / AAC / MP3 | — | 160 kbps | 提取、压轨 |
| 图片 | WebP / JPEG / JXL / PNG | — | 质量 78 | 截图、照片、封面 |

「基准参数」是 `presets\` 下 4 份 ShanaEncoder 备份里的值，`docs/测试报告.md` 的实测数据就是按它跑的；App 的实际参数由滑块算出来，默认滑块 58 时是三行标注的 CRF 23 / QP 25 / 质量 78，与基准那几行差一档属正常（照实测结论，CRF 23 是画质与体积的平衡点）。

画质滑块：视频对应 CRF 18~30（越小画质越高），硬件对应 QP 20~32，图片对应质量 55~95，音频对应 64~320 kbps。

其它开关：图片格式（webp / jpg / jxl / png）、音频格式（opus / aac / mp3）、限制分辨率（原始 / 1080p / 720p，仅对视频生效）、保留字幕（输出 MKV）、音轨码率（96 / 128 / 160 / 192 / 256 kbps，mp4 输出的 AAC 音轨）、同名成品直接覆盖、输出到（与源文件同目录 / 指定文件夹）。

「打开输出目录」优先跳到本次成品所在的文件夹；本次还没出过片时，如果选了「指定文件夹」就打开那个文件夹，两者都没有则不会有动作。

## 低负载模式

默认开启，针对「长时间挂机 + 整机高负载有断电风险」的机器：

- 进程优先级降到 Below Normal；
- x265 / x264 线程池限制 8 线程；
- 每个任务之间停 3 秒散热。

关掉后恢复满线程，速度快一些，但整机功耗和温度会上去。注意：硬件编码（AMD AMF）走驱动自身的并行，不受线程池限制。

## 行为口径（v1.3）

- **画质滑块即时生效**：拖动即写入配置并直接进 `-crf` / `-qp` / `-quality`，标签显示的就是实际参数。
- **音轨只在明确无音轨时才丢**：探测失败或没装 ffprobe 时不会 `-an`，宁可让 ffmpeg 自己判断，产出不会静默无声。
- **HDR 源默认转 SDR**：传输曲线是 PQ(smpte2084) / HLG 的片子，走 `zscale → tonemap → BT.709` 链路转成 8-bit SDR，输出打上 bt709 标记（SDR 屏不会发灰）。曲线可选 `hable`（默认，压得最狠）/ `mobius` / `reinhard` / `clip`（界面下拉，CLI `--tonemap-curve`）；源白点用 `--npl` 指定，默认 100 nit，`--npl auto` 会读 ffprobe 的 `max_content_light_level`。HDR 屏上看原片就取消勾选（CLI `--no-tonemap`），此时按 10-bit 原样压并带上 bt2020/PQ 标记。
- **10-bit 源按 10-bit 压**（x265 / AMF）：`yuv420p10le` 原样保留，AMF 走 Main10 profile；x264 兼容模式固定 8-bit。注意 HDR 源默认已转 SDR（8-bit），要保持 10-bit 得关掉上一条的映射。
- **PNG 是无损**，不吃画质滑块，标签会如实写出来；**Opus 上限 256 kbps**，滑块拉到 320 时标签显示 `320→256`。
- **关窗即收尾**：正在编码时关闭窗口，会先 kill ffmpeg、删半成品再退出，不留孤儿进程。
- **添加文件先入队、后台探测**：批量拖入不再卡界面；探测期间就能点开始，时长未知时进度条停在 0%。
- **视频音轨码率可调**：输出 mp4 时 AAC 音轨默认 160 kbps，界面「音轨码率」可选 96 / 128 / 160 / 192 / 256（CLI `--abitrate`，接受 32~512，越界直接报错退出）；音频预设的码率仍由画质滑块决定，勾了「保留字幕」输出 MKV 时音轨仍旧原样 copy、不受这个下拉影响。
- **「限制分辨率」对图片也生效**：选 1080p / 720p 时长边超过就等比缩，图片不会再原样吐出来（CLI `--resolution`）。
- **同名成品默认不覆盖**：自动落到 `xxx (1).mp4`、`xxx (2).mp4`；勾上「同名成品直接覆盖」（CLI `--overwrite`）才写回原路径。
- 低负载的任务间隔只加在任务之间，最后一个任务后不再等 3 秒。

## 命令行

```powershell
MediaSqueeze.exe --cli ".\in\movie.mkv" -p movie -q 58 -o ".\out\movie_min.mp4"
```

`-p` 可选 `movie` / `anim` / `compat` / `fast` / `audio` / `image`；`-q` 是 0~100 的滑块值（58 ≈ CRF 23）。默认低负载（8 线程 + 低优先级），加 `--full-load` 放开。返回 JSON（ok / 体积 / 耗时 / 完整命令），方便脚本批处理。

`--abitrate 160` 控制 mp4 里 AAC 音轨的码率（kbps，允许 32~512，越界直接报错退出）；`--resolution 1080p|720p|原始` 限制长边（视频和图片都吃）；不给 `-o` 时默认输出到源文件旁边并自动避让同名文件，`--overwrite` 才覆盖。显式给了 `-o` 就按给定路径写（同名即覆盖）。

`--no-tonemap` 关掉 HDR→SDR 映射：HDR 源会按 10-bit 原样压、带上 bt2020/PQ 标记，适合拿到 HDR 屏上播放的场合；默认是转成 SDR（见上节行为口径）。曲线与白点用 `--tonemap-curve hable|mobius|reinhard|clip`、`--npl <nit|auto>` 调。

`-p` 与文件类型冲突时按类型执行，并在 stderr 打一行提示、JSON 里回显 `preset_requested` / `preset_effective`（视频给 `-p audio` → 按 `movie` 压，音频给 `-p movie` → 按 `audio` 压）。

## ffmpeg 从哪来

按以下顺序查找，找到第一个就用：

1. 程序目录下 `tools\ffmpeg.exe`（推荐，和 exe 放一起）
2. 程序目录下 `ffmpeg.exe`
3. 环境变量 `FFMPEG_PATH` / `FFPROBE_PATH` 指向的完整路径
4. 系统 PATH

需要 `libx265`、`libx264`、`hevc_amf`、`libwebp`、`libjxl`、`libopus`、`libmp3lame`。gyan.dev 的 full build 全部具备（MP3 预设依赖 `libmp3lame`，缺了会直接失败）。

一个都没找到时，GUI 会弹窗列出这三种放法并给出去处（<https://www.gyan.dev/ffmpeg/builds/#release-builds>，取 `ffmpeg-release-full` 包），点「是」直接打开下载页；CLI 则把同一段说明和链接塞进 `error` 字段与退出码 2，方便脚本判读。

## 目录

```
app\app.py              GUI + CLI 单文件（Python 3.11+，CI 覆盖 3.11 / 3.13；tkinter / tkinterdnd2 可选）
app\build.ps1           PyInstaller 打包（读 MediaSqueeze.spec，5.1 与 7 通用）
app\MediaSqueeze.spec   打包配置，唯一一份
app\selftest_queue.py   走完整 GUI 队列的端到端自测（带断言与退出码）
tests\test_command.py   命令构造的离线单测（不需要 ffmpeg，不弹窗）
tests\test_no_local_paths.py  脱敏扫描脚本自身的口径测试（误报/漏报两个方向）
tests\test_gui.py        GUI 队列用例：拖放解析、增删去重、启停、关窗收尾、进度刷新、双击打开（不需要 ffmpeg，不显示窗口）
scripts\check_no_local_paths.py  脱敏扫描：源码按行、exe 按字节（含 UTF-16 字符串）
scripts\smoke_exe.py    对打好的 exe 做 --selftest + 真压样片冒烟，退出码判成败
bench\bench.py          压制基准矩阵，产出 bench\metrics\results.csv（用合成样片时写 results_samples.csv）
bench\stress.py         压力片段矩阵：暗场色带 / 胶片颗粒 / 快速横摇，产出 results_stress.csv
bench\validate.py       用交付工具复测同一组参数，与基准比对
bench\clips\            真实测试素材（不进库，见 .gitignore）
bench\samples\          6 个可再分发的合成小样片（进库，bench 缺素材时自动回退）
bench\make_samples.ps1  重新生成 bench\samples 的样片
presets\                4 个 ShanaEncoder 预设备份
docs\测试报告.md         VMAF / SSIM 实测数据与选型建议
docs\screenshot.png     界面截图（README 首图）
docs\hdr-curves.png     HDR 色调映射曲线对照图（测试报告引用）
```

## 打包

```powershell
cd app
.\build.ps1
```

脚本会按 `MediaSqueeze.spec` 建 `.venv`、装 pyinstaller 与 tkinterdnd2、打出单文件 exe 并复制到仓库根目录。`-Python` 可指定建 venv 用的解释器（默认 PATH 上的 `python`，须带 tkinter）。

打完先过两道闸，与流水线用同一条命令：

```powershell
python scripts\check_no_local_paths.py MediaSqueeze.exe   # 产物里不许有本机路径
python scripts\smoke_exe.py                              # --selftest + 真压一段样片
```

## 发版

发版不用在本机打包，走 `Build` 流水线（`.github\workflows\build.yml`，Actions 页手动 Run workflow）：

1. 勾选分支 `main`，`attach_tag` 留空 → 只产出单文件 exe 与 `.sha256` 校验文件，存成 artifact（保留 30 天），可先下载试用。
2. 确认没问题后，把 `app\app.py` 的 `VERSION` 对齐要发的版本、打 tag 并建 Release；再跑一次，`attach_tag` 填 `v1.3` 这样的 tag → 流水线校验 `VERSION` 与 tag 一致（预发布后缀不参与比较，`v1.3-beta` 只比 `1.3`）、打包、脱敏扫描、冒烟，最后把 `MediaSqueeze.exe` 和 `MediaSqueeze.exe.sha256` 一起挂到该 Release（`--clobber` 覆盖旧资产）。

步骤摘要里会打印 exe 大小与 SHA256，发版说明直接抄。`.sha256` 是 `sha256sum` 的标准两列格式（UTF-8 无 BOM、LF），Windows 上 `certutil -hashfile MediaSqueeze.exe SHA256` 对得上，Linux / macOS 上 `sha256sum -c MediaSqueeze.exe.sha256` 直接校验。本机手工打包仍然可用，命令同上。

## 自测

```powershell
python -m unittest discover -s tests -v            # 单测：92 条（命令构造 / 脱敏口径 / GUI 队列），离线、不弹窗
python app\selftest_queue.py <素材> [预设] [画质]   # 端到端：添加→探测→压制→完成，退出码 0 才算过
python app\app.py --selftest                       # 起窗后立即自检退出
```

`tests\test_gui.py` 用真控件跑队列逻辑（窗口 `withdraw` 不显示），不需要 ffmpeg，也不改仓库里的 `config.json`；建不出窗口的环境整个类自动 skip，CI 上（`windows-latest`）会真跑。

`bench\bench.py` 与 `bench\validate.py` 优先用 `bench\clips` 里的真实样片（10 秒 1080p，`movie_jellyfish_1080p.mp4` / `anim_sintel_1080p.mp4`，被 `.gitignore` 挡在库外）；没有就自动回退到仓库自带的 `bench\samples\`（ffmpeg 合成、640×360）。这种情况下 `bench\bench.py` 把结果写成 `results_samples.csv`，不覆盖真实素材的 `results.csv`；`bench\validate.py` 只打印对比、不写 CSV。引擎与评测器：

```powershell
$env:SHANA_FFMPEG = '...\ShanaEncoder\tools\x64\ShanaEncoder.sha'   # 基准引擎
$env:FFMPEG_EVAL  = '...\ffmpeg.exe'                                 # 带 libvmaf，算 VMAF/SSIM
$env:BENCH_THREADS = 8     # 可选：限制每任务线程数（满核跑 x265 有掉电风险时用）
$env:BENCH_PAUSE   = 5      # 可选：样本之间的空档秒数
python bench\bench.py
python bench\stress.py     # 压力片段：暗场色带 / 胶片颗粒 / 快速横摇
```

CI（`.github\workflows\ci.yml`）在 `windows-latest` 上跑 3.11 / 3.13：语法编译（排除 `.venv` / `build` / `dist`）+ 92 条单测（含 GUI 队列用例）+ 本机路径扫描 + 全部 `.ps1` 的语法解析；同一分支连推只保留最新一次运行。端到端压制与基准矩阵需要真 ffmpeg 和素材，留在本机跑；打包与发版走单独的 `build.yml`（手动触发）。

## 已知边界

- 仅 Windows：依赖 `CREATE_NO_WINDOW`、`BELOW_NORMAL_PRIORITY_CLASS`、`os.startfile`。
- HDR→SDR 曲线可换，但没做逐片自适应调参：`npl` 默认按 100 nit 白点算，`--npl auto` 只在源带 `max_content_light_level` 时才准；观感复核仍缺真 HDR 素材与 HDR 屏（本机 SDR 屏，只验证了链路、标记与曲线间的相对差异）。
- 合成样片（`bench\samples\`）只证明流程与横向趋势，不能替代真实影片结论；胶片颗粒样片的源片为了控制体积已压到 CRF 28，颗粒强度比真胶片弱。

## 许可

MIT，见 `LICENSE`。
