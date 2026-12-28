param(
    [string]$OutputPath = (Join-Path $PSScriptRoot "..\data\demo\demo.wav")
)

$ErrorActionPreference = "Stop"

$outFile = [System.IO.Path]::GetFullPath($OutputPath)
$outDir = Split-Path -Parent $outFile
New-Item -ItemType Directory -Force -Path $outDir | Out-Null

$voice = New-Object -ComObject SAPI.SpVoice
$tokens = $voice.GetVoices()
$chosen = $null
for ($i = 0; $i -lt $tokens.Count; $i++) {
    $token = $tokens.Item($i)
    $description = $token.GetDescription()
    if ($description -match "Huihui|Chinese|中文") {
        $chosen = $token
        break
    }
}
if (-not $chosen) {
    throw "没有找到中文语音合成引擎，无法生成示例音频。"
}
$voice.Voice = $chosen
$voice.Rate = 0
$voice.Volume = 100

$stream = New-Object -ComObject SAPI.SpFileStream
# 3 = SSFMCreateForWrite. The default stream format is a normal PCM WAV.
$stream.Open($outFile, 3, $false)
$voice.AudioOutputStream = $stream

$paragraphs = @(
    "这节课我们来理解梯度下降，以及学习率为什么重要。想象你站在山坡上，四周都是雾，目标是走到山谷的最低点，让损失函数尽可能小。",
    "你能感受到的信息是脚下的坡度。梯度指出上升最快的方向，所以参数应该沿着梯度的反方向移动。更新规则是：新的参数等于旧的参数，减去学习率乘以梯度。",
    "这里有两个关键：梯度决定方向，学习率决定每一步迈多大。学习率太小，收敛会很慢；学习率太大，可能一步跨过谷底，导致损失来回震荡，甚至不降反升。",
    "所以训练时，我们经常观察损失曲线：如果它稳定下降，步长就比较合适；如果损失震荡或者突然变大，就要调小学习率。还要记住，梯度下降在凸函数上才能保证找到全局最小值；在神经网络里，它可能停在局部最小值或者平坦区域。",
    "最后记住三个词：损失函数衡量当前位置有多差，梯度指出方向，学习率决定步长。三者一起，就是梯度下降的基本图景。"
)
$escaped = $paragraphs | ForEach-Object { [System.Security.SecurityElement]::Escape($_) }
$body = ($escaped -join "<break time='500ms'/>")
$ssml = "<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' xml:lang='zh-CN'>$body</speak>"

# 8 = SVSFIsXML
[void]$voice.Speak($ssml, 8)
$stream.Close()
[void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($stream)
[void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($voice)

Write-Output "Wrote $outFile"
