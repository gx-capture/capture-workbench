# Requires Windows PowerShell 5.1 and the three installed zh-TW OneCore voices.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Manifest,
    [Parameter(Mandatory)][string]$OutputDirectory,
    [string[]]$ClipId
)

$ErrorActionPreference = 'Stop'
# `powershell -File` passes `-ClipId a,b` as the single string 'a,b'; split it here.
$ClipId = @($ClipId | ForEach-Object { $_ -split ',' } | ForEach-Object { $_.Trim() } | Where-Object { $_ })

function Write-MonoWave {
    param([System.IO.Stream]$Stream, [string]$Destination)

    $reader = [System.IO.BinaryReader]::new($Stream)
    try {
        $ascii = [System.Text.Encoding]::ASCII
        $riff = $ascii.GetString($reader.ReadBytes(4))
        $null = $reader.ReadUInt32()
        if ($riff -ne 'RIFF' -or $ascii.GetString($reader.ReadBytes(4)) -ne 'WAVE') {
            throw 'OneCore returned an invalid WAV container.'
        }

        $rate = 0
        $dataOffset = -1
        $dataSize = 0
        while ($Stream.Position + 8 -le $Stream.Length) {
            $tag = $ascii.GetString($reader.ReadBytes(4))
            $size = $reader.ReadUInt32()
            $start = $Stream.Position
            if ($start + $size -gt $Stream.Length) {
                throw 'OneCore returned a truncated WAV chunk.'
            }
            if ($tag -eq 'fmt ' -and $size -ge 16) {
                $format = $reader.ReadUInt16()
                $channels = $reader.ReadUInt16()
                $rate = $reader.ReadUInt32()
                $null = $reader.ReadUInt32()
                $null = $reader.ReadUInt16()
                $bits = $reader.ReadUInt16()
                if ($format -ne 1 -or $channels -ne 1 -or $bits -ne 16) {
                    throw 'OneCore must supply mono 16-bit PCM.'
                }
            }
            if ($tag -eq 'data') {
                $dataOffset = $start
                $dataSize = $size
            }
            $Stream.Position = $start + $size + ($size % 2)
        }

        $targetRate = 16000
        if ($dataOffset -lt 0 -or $dataSize -lt 2 -or $dataSize % 2 -ne 0 -or $rate -lt $targetRate) {
            throw 'OneCore returned unsupported PCM sample data.'
        }
        $Stream.Position = $dataOffset
        $inputCount = [int]($dataSize / 2)
        $samples = [int16[]]::new($inputCount)
        for ($index = 0; $index -lt $inputCount; $index++) {
            $samples[$index] = $reader.ReadInt16()
        }
    } finally {
        $reader.Dispose()
    }

    $outputCount = [int][Math]::Floor($inputCount * $targetRate / $rate)
    $writer = [System.IO.BinaryWriter]::new([System.IO.File]::Create($Destination))
    try {
        $writer.Write($ascii.GetBytes('RIFF'))
        $writer.Write([uint32](36 + 2 * $outputCount))
        $writer.Write($ascii.GetBytes('WAVEfmt '))
        $writer.Write([uint32]16)
        $writer.Write([uint16]1) # PCM
        $writer.Write([uint16]1) # mono
        $writer.Write([uint32]$targetRate)
        $writer.Write([uint32](2 * $targetRate))
        $writer.Write([uint16]2)
        $writer.Write([uint16]16)
        $writer.Write($ascii.GetBytes('data'))
        $writer.Write([uint32](2 * $outputCount))

        # Average each output sample's coverage of the source samples before decimation.
        $step = $rate / $targetRate
        for ($index = 0; $index -lt $outputCount; $index++) {
            $left = $index * $step
            $right = [Math]::Min(($index + 1) * $step, $inputCount)
            $sum = 0.0
            for ($sample = [int][Math]::Floor($left); $sample -lt $right; $sample++) {
                $weight = [Math]::Min($sample + 1, $right) - [Math]::Max($sample, $left)
                $sum += $samples[$sample] * $weight
            }
            $writer.Write([int16][Math]::Round($sum / ($right - $left)))
        }
    } finally {
        $writer.Dispose()
    }
}

$manifestPath = (Resolve-Path -LiteralPath $Manifest).ProviderPath
$manifestDigest = (Get-FileHash -LiteralPath $manifestPath -Algorithm SHA256).Hash.ToLowerInvariant()
$corpus = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
if ($ClipId) {
    foreach ($id in $ClipId) {
        if ($id -cnotin $corpus.clips.id) { throw 'Clip selection contains an unknown ID.' }
    }
}

Add-Type -AssemblyName System.Runtime.WindowsRuntime
$synthType = [Windows.Media.SpeechSynthesis.SpeechSynthesizer, Windows.Media.SpeechSynthesis, ContentType=WindowsRuntime]
$streamType = [Windows.Media.SpeechSynthesis.SpeechSynthesisStream, Windows.Media.SpeechSynthesis, ContentType=WindowsRuntime]
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
}
$awaitSynthesis = $asTask.MakeGenericMethod($streamType)
try {
    $availableVoices = @($synthType.GetProperty('AllVoices').GetValue($null))
} catch {
    $cause = $_.Exception.GetBaseException()
    throw ('WinRT voice enumeration failed (0x{0:X8}). {1}' -f $cause.HResult, $cause.Message)
}
$voices = foreach ($name in 'Microsoft Hanhan', 'Microsoft Yating', 'Microsoft Zhiwei') {
    $voice = $availableVoices | Where-Object {
        $_.Language -in @('zh-TW', 'zh-Hant-TW') -and $_.DisplayName -match ('^' + $name + '\b')
    } | Select-Object -First 1
    if ($null -eq $voice) {
        throw "Required offline zh-TW voice is unavailable: $name"
    }
    $voice
}

$directory = (New-Item -ItemType Directory -Path $OutputDirectory -Force).FullName
$synth = $synthType::new()
$entries = try {
    for ($index = 0; $index -lt $corpus.clips.Count; $index++) {
        $clip = $corpus.clips[$index]
        if ($ClipId -and $clip.id -cnotin $ClipId) { continue }
        if ($clip.id -cnotmatch '^[a-z0-9-]+$') { throw 'Manifest has an invalid clip ID.' }
        $synth.Voice = $voices[$index % $voices.Count]
        try {
            $operation = $synth.SynthesizeTextToStreamAsync([string]$clip.text)
            $speech = $awaitSynthesis.Invoke($null, @($operation)).GetAwaiter().GetResult()
            $buffer = [System.IO.MemoryStream]::new()
            try {
                $audioInput = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($speech.GetInputStreamAt(0))
                try { $audioInput.CopyTo($buffer) } finally { $audioInput.Dispose() }
                $buffer.Position = 0
                Write-MonoWave $buffer (Join-Path $directory ($clip.id + '.wav'))
            } finally {
                $buffer.Dispose()
                $speech.Dispose()
            }
        } catch {
            $_.ToString() | Set-Content -LiteralPath (Join-Path $directory 'synthesis-error.log') -Encoding UTF8
            throw "Synthesis failed for clip $($clip.id). See synthesis-error.log in the output directory."
        }
        @{ id = $clip.id; voice = $synth.Voice.DisplayName }
    }
} finally {
    $synth.Dispose()
}

@{ manifestSha256 = $manifestDigest; clips = @($entries) } | ConvertTo-Json -Depth 4 |
    Set-Content -LiteralPath (Join-Path $directory 'audio-index.json') -Encoding UTF8
