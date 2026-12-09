# Requires Windows PowerShell 5.1 and the three installed zh-TW OneCore voices.
# A manifest with dialogues mixes one recording per dialogue. Clip manifests are unchanged.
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

function Get-DialogueVoice {
    param([string]$Label)

    $requested = [string]$corpus.voices.$Label
    if (-not $requested) {
        throw "Manifest is missing the voice for speaker $Label."
    }
    $matched = @($voices | Where-Object {
        $_.DisplayName -match ('^' + [regex]::Escape($requested) + '\b')
    })
    if ($matched.Count -ne 1) {
        throw "Required offline zh-TW voice is unavailable: $requested"
    }
    return $matched[0]
}

function Get-MixerCommand {
    # The mixer needs numpy: the speech environment, then the default one, then uv.
    $project = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).ProviderPath
    foreach ($environment in '.venv-speech-recognition', '.venv') {
        $candidate = Join-Path $project "$environment\Scripts\python.exe"
        if (Test-Path -LiteralPath $candidate) { return @($candidate) }
    }
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        return @('uv', 'run', '--project', $project, '--python', '3.13', 'python')
    }
    throw "No Python with numpy for mixing: create $project\.venv (uv sync) or install uv."
}

function Write-DialogueAudio {
    if ($null -eq $corpus.voices) { throw 'Manifest is missing speaker voices.' }
    $mixerCommand = @(Get-MixerCommand)
    $voiceForA = Get-DialogueVoice 'A'
    $voiceForB = Get-DialogueVoice 'B'
    if ($voiceForA.DisplayName -eq $voiceForB.DisplayName) {
        throw 'The two speakers must use different voices.'
    }
    $voiceFor = @{ A = $voiceForA; B = $voiceForB }
    if ($ClipId) {
        foreach ($id in $ClipId) {
            if ($id -cnotin $corpus.dialogues.id) { throw 'Clip selection contains an unknown ID.' }
        }
    }
    foreach ($dialogue in @($corpus.dialogues)) {
        if ($ClipId -and $dialogue.id -cnotin $ClipId) { continue }
        if ([string]$dialogue.id -cnotmatch '^[a-z0-9-]+$') { throw 'Manifest has an invalid dialogue ID.' }
        if ($null -eq $dialogue.utterances) {
            throw "Dialogue $($dialogue.id) has an invalid utterance count."
        }
        $utterances = @($dialogue.utterances)
        if ($utterances.Count -lt 1 -or $utterances.Count -gt 100) {
            throw "Dialogue $($dialogue.id) has an invalid utterance count."
        }
        for ($index = 0; $index -lt $utterances.Count; $index++) {
            $utterance = $utterances[$index]
            $speaker = [string]$utterance.speaker
            if ($speaker -cnotin @('A', 'B')) { throw "Dialogue $($dialogue.id) has an invalid speaker." }
            if ([string]$utterance.designLength -cnotin @('short', 'mid', 'long')) {
                throw "Dialogue $($dialogue.id) has an invalid design length."
            }
            if ($null -eq $utterance.gapBeforeMs) { throw "Dialogue $($dialogue.id) is missing a gap." }
            if ($index -eq 0 -and [int]$utterance.gapBeforeMs -ne 0) {
                throw "Dialogue $($dialogue.id) must start at zero."
            }
            if (-not [string]$utterance.text) { throw "Dialogue $($dialogue.id) has an empty utterance." }
            $synth.Voice = $voiceFor[$speaker]
            $destination = Join-Path $directory ('{0}-u{1:d2}.wav' -f $dialogue.id, $index)
            try {
                $operation = $synth.SynthesizeTextToStreamAsync([string]$utterance.text)
                $speech = $awaitSynthesis.Invoke($null, @($operation)).GetAwaiter().GetResult()
                $buffer = [System.IO.MemoryStream]::new()
                try {
                    $audioInput = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($speech.GetInputStreamAt(0))
                    try { $audioInput.CopyTo($buffer) } finally { $audioInput.Dispose() }
                    $buffer.Position = 0
                    Write-MonoWave $buffer $destination
                } finally {
                    $buffer.Dispose()
                    $speech.Dispose()
                }
            } catch {
                $_.ToString() | Set-Content -LiteralPath (Join-Path $directory 'synthesis-error.log') -Encoding UTF8
                throw "Synthesis failed for dialogue $($dialogue.id). See synthesis-error.log in the output directory."
            }
        }
    }

    $mixer = Join-Path $PSScriptRoot 'speech_dialogue_mix.py'
    $arguments = @($mixerCommand | Select-Object -Skip 1) + @(
        $mixer, '--manifest', $manifestPath, '--utterance-dir', $directory, '--output-dir', $directory
    )
    if ($ClipId) { $arguments += @('--dialogue', ($ClipId -join ',')) }
    $mixed = & $mixerCommand[0] @arguments 2>&1
    if ($LASTEXITCODE -ne 0) {
        $mixed | Out-String | Set-Content -LiteralPath (Join-Path $directory 'synthesis-error.log') -Encoding UTF8
        throw 'Dialogue mixing failed. See synthesis-error.log in the output directory.'
    }
}

$manifestPath = (Resolve-Path -LiteralPath $Manifest).ProviderPath
$manifestDigest = (Get-FileHash -LiteralPath $manifestPath -Algorithm SHA256).Hash.ToLowerInvariant()
$corpus = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
$isDialogue = $null -ne $corpus.dialogues
if ($ClipId -and -not $isDialogue) {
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
if ($isDialogue) {
    try {
        Write-DialogueAudio
    } finally {
        $synth.Dispose()
    }
    return
}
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
