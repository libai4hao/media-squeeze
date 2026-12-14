# 生成可再分发的小样片（不依赖任何版权素材）
# 用法：.\bench\make_samples.ps1 [-Ffmpeg <ffmpeg.exe 路径>]
# 产出写到 bench\samples\，文件名与 bench.py 的样例回退一致。
# 注意：合成画面只用于验证流程 / 回归，不能当成真实素材的画质结论。
param(
    [string]$Ffmpeg = 'ffmpeg'
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$out = Join-Path $root 'bench\samples'
New-Item -ItemType Directory -Force -Path $out | Out-Null

$ff = $Ffmpeg
if (-not (Get-Command $ff -ErrorAction SilentlyContinue)) {
    if (-not (Test-Path -LiteralPath $ff)) { throw "找不到 ffmpeg：$Ffmpeg（用 -Ffmpeg 指定完整路径）" }
}

function Invoke-FF([string[]]$argList) {
    & $ff @argList
    if ($LASTEXITCODE -ne 0) { throw "ffmpeg 失败（退出码 $LASTEXITCODE）" }
}

# 1) 近似真人素材：连续变化的细节 + 轻微噪点，代表"高熵"画面
Invoke-FF @(
    '-hide_banner', '-loglevel', 'error', '-y',
    '-f', 'lavfi', '-i', 'mandelbrot=size=640x360:rate=25:maxiter=2000',
    '-f', 'lavfi', '-i', 'sine=frequency=440:duration=6',
    '-t', '6',
    '-vf', 'noise=alls=6:allf=t,hue=h=12',
    '-c:v', 'libx265', '-preset', 'medium', '-crf', '27', '-tag:v', 'hvc1',
    '-x265-params', 'log-level=error',
    '-c:a', 'aac', '-b:a', '128k', '-shortest',
    (Join-Path $out 'sample_movie.mp4')
)

# 2) 近似动漫素材：大块平涂 + 缓慢位移，代表"低熵"画面
Invoke-FF @(
    '-hide_banner', '-loglevel', 'error', '-y',
    '-f', 'lavfi', '-i', 'testsrc2=size=640x360:rate=25:duration=6',
    '-f', 'lavfi', '-i', 'sine=frequency=330:duration=6',
    '-vf', 'hue=h=90:s=0.6,edgedetect=mode=colormix:high=0.9,eq=saturation=1.6',
    '-c:v', 'libx265', '-preset', 'medium', '-crf', '27', '-tag:v', 'hvc1',
    '-x265-params', 'log-level=error',
    '-c:a', 'aac', '-b:a', '128k', '-shortest',
    (Join-Path $out 'sample_anim.mp4')
)

# 3) 10-bit HDR10（PQ / BT.2020）素材，用来验证 HDR→SDR 的链路与色彩标记
Invoke-FF @(
    '-hide_banner', '-loglevel', 'error', '-y',
    '-f', 'lavfi', '-i', 'testsrc2=size=640x360:rate=25:duration=6',
    '-vf', 'format=yuv420p10le,setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc',
    '-c:v', 'libx265', '-preset', 'medium', '-crf', '20', '-tag:v', 'hvc1',
    '-x265-params', ('log-level=error:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:' +
                     'master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1):' +
                     'max-cll=1000,400'),
    '-pix_fmt', 'yuv420p10le', '-an',
    (Join-Path $out 'sample_hdr10.mp4')
)

# 4) 暗场渐变：几乎没有细节、只有极窄的亮度过渡，最容易被量化成色带（banding）
Invoke-FF @(
    '-hide_banner', '-loglevel', 'error', '-y',
    '-f', 'lavfi', '-i', 'gradients=size=640x360:rate=25:duration=6:c0=0x000000:c1=0x181818:type=linear',
    '-f', 'lavfi', '-i', 'sine=frequency=200:duration=6',
    # gradients 输出带 alpha 的 RGB，libx265 不吃，先落成 yuv420p
    '-vf', 'format=yuv420p',
    '-c:v', 'libx265', '-preset', 'medium', '-crf', '20', '-tag:v', 'hvc1',
    '-x265-params', 'log-level=error',
    '-c:a', 'aac', '-b:a', '128k', '-shortest',
    (Join-Path $out 'sample_darkgrad.mp4')
)

# 5) 胶片颗粒：整幅时间噪点，熵极高，专测码率会不会被打爆
# 源片自己只能给到 CRF 28：颗粒本来就是编码器的天敌，再往高质量走样片会涨到十几 MB，
# 进不了仓库。颗粒强度按 alls=16 保留，趋势足够看清。
Invoke-FF @(
    '-hide_banner', '-loglevel', 'error', '-y',
    '-f', 'lavfi', '-i', 'testsrc2=size=640x360:rate=25:duration=4',
    '-f', 'lavfi', '-i', 'sine=frequency=520:duration=4',
    '-vf', 'eq=brightness=-0.20:saturation=0.4,noise=alls=16:allf=t',
    '-c:v', 'libx265', '-preset', 'medium', '-crf', '28', '-tag:v', 'hvc1',
    '-x265-params', 'log-level=error',
    '-c:a', 'aac', '-b:a', '128k', '-shortest',
    (Join-Path $out 'sample_grain.mp4')
)

# 6) 快速横摇：整幅画面高速平移，运动补偿最难吃住，测的是瞬时码率峰值
Invoke-FF @(
    '-hide_banner', '-loglevel', 'error', '-y',
    '-f', 'lavfi', '-i', 'testsrc2=size=1920x720:rate=25:duration=6',
    '-f', 'lavfi', '-i', 'sine=frequency=660:duration=6',
    '-vf', "crop=640:360:x='min(t*320,1280)':y=0",
    '-c:v', 'libx265', '-preset', 'medium', '-crf', '20', '-tag:v', 'hvc1',
    '-x265-params', 'log-level=error',
    '-c:a', 'aac', '-b:a', '128k', '-shortest',
    (Join-Path $out 'sample_pan.mp4')
)

Get-ChildItem -LiteralPath $out -Filter '*.mp4' |
    ForEach-Object { Write-Host ("{0}  {1:N0} KB" -f $_.Name, ($_.Length / 1KB)) }
Write-Host ("样片已生成: " + $out)