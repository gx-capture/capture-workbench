# Expected-terms speech benchmark

From the worktree root in Windows PowerShell 5.1, generate the corpus with the installed zh-TW OneCore voices.

```powershell
./packages/capture-runtime/scripts/synthesize_speech_benchmark.ps1 `
  -Manifest packages/capture-runtime/scripts/speech_benchmark_expected_terms.json `
  -OutputDirectory tmp/speech-benchmark-audio
```

The voice of a clip follows its position in the manifest, so a subset gets the same voices as the full corpus. `-ClipId p01,n02` selects clips; it works both in a PowerShell session and through `powershell -File`.

The run target uses the existing `.venv-speech-recognition` environment. Its arguments resolve from `packages/capture-runtime`.

```powershell
pnpm nx run capture-runtime:speech-benchmark -- `
  --manifest scripts/speech_benchmark_expected_terms.json `
  --audio-dir ../../tmp/speech-benchmark-audio `
  --model-dir "<installed speech-recognition model directory>" `
  --model tea-asr-1.1 --device cuda --output-dir ../../tmp/speech-benchmark-cuda
```

`--device cuda` needs a `cuda` pack (both checkpoints and the aligner); `--device cpu` runs as the `cpu` content and needs only the mini checkpoint and the aligner. The benchmark never falls back to another device. Each run needs a new output directory: the benchmark refuses one that already holds a report. `--prompt-lead-in "<text>"` puts a fixed text before the term list in every prompted condition. To exercise the pipeline on a subset, select IDs with `-ClipId` and pass `--allow-subset` to the benchmark. Run the scoring tests with `pnpm nx run capture-runtime:test-speech-benchmark`.

`--token-scores` asks the recognizer's `generate` for its scores and records the probability of each token chosen by greedy decoding, for the generations whose text the adapter keeps (a chunk retried after the generation limit and the untimed first recognition are dropped). It writes, for every prompt condition, whether those probabilities rank recognition errors; condition 0 is the run with no prompt. Without the flag the model is not wrapped and the recognizer, the transcripts and the term scores are unchanged; with it the recognition times include the score bookkeeping, so compare times only between runs without the flag. Each character of a kept transcription receives the probability of the token that produced it, or the lowest one when the character spans several tokens (byte tokens of one character included); the language prefix is skipped, and the normalized transcriptions must equal the normalized hypothesis, or the clip is marked `mappingFailed` and left out of the curves. Labels come from the same character alignment as the term scores: a wrong character is a substitution or an insertion, and deletions, which have no character, are counted on their own. Character ROC AUC uses 1 minus the probability to predict a wrong character. Two narrower AUCs concern the reference terms: wrong characters inside a term against correct characters outside every term, and wrong against correct characters inside the terms. Clip ROC AUC uses the negative mean log-probability and 1 minus the minimum probability against whether the clip has any error. Precision and recall are given for probabilities below 0.5, 0.7 and 0.9, with how many characters each would flag per minute of mapped audio, and quantiles summarize the probabilities of correct and wrong characters. ROC AUC is null when a class is absent. The terms are invented names, so their wrong characters are mostly unknown words written as known near-homophones; this does not measure fluent mis-hearings of ordinary words.

The JSON and Markdown reports compare identical clips with 0, 12, 50 and 200 terms; the prompt joins the terms with `、` and becomes the system message. Recall caps each term's matched occurrences at its reference count. Insertions count every exact occurrence of a corpus term absent from that clip's reference, including distractors. Extra repeats count occurrences of a clip's own term beyond its reference count. The outside-term CER aligns the whole normalized texts character by character and counts only the edits outside the reference terms; whatever the recognizer wrote in place of a term, including insertions next to it, is charged to the term, so recall does not move this number. It is reported separately for positive clips and for negative clips, which have no terms. The term-span CER is the rest of the same alignment: the edits charged to the terms over the reference term characters. Warnings count clips whose recognition hit the generation limit or a repetition loop. Matching uses normalized substrings and gives the longest term precedence at a shared start. The times measure the adapter's transcription stage per clip, excluding model loading and alignment; one untimed recognition runs before the first measured one, and the order of the conditions rotates from clip to clip. Timing applies to these short synthetic clips.

## Two-speaker dialogue

`speech_dialogue_manifest.json` is invented meeting speech: two speakers, long turns mixed with short replies and quick questions and answers, and a planned gap before each utterance. The same synthesis script keeps the clip manifest unchanged. For a dialogue manifest it speaks each utterance with that speaker's voice (Zhiwei for A, Yating for B), trims the silence, and mixes one 16 kHz recording per dialogue with `speech_dialogue_mix.py`, which also writes each utterance's measured start and end. `-ClipId d06-dates` selects dialogues here and still selects clips for the expected-terms manifest.

```powershell
./packages/capture-runtime/scripts/synthesize_speech_benchmark.ps1 `
  -Manifest packages/capture-runtime/scripts/speech_dialogue_manifest.json `
  -OutputDirectory tmp/speech-dialogue-audio
```

Diarization runs first, in the diarization environment, as a capture runs it in its own worker: the target calls the worker's run function with a capture's options (prefer the GPU, fall back to the CPU), so the device is the one that environment gives a capture.

```powershell
pnpm nx run capture-runtime:speech-dialogue-diarization -- `
  --audio-dir ../../tmp/speech-dialogue-audio `
  --model-dir "<installed speaker-diarization model directory>" `
  --output ../../tmp/speech-dialogue-diarization.json
```

The benchmark target uses `.venv-speech-recognition`. Its arguments resolve from `packages/capture-runtime`. Device and model rules match the expected-terms benchmark. Condition A reads the diarization file and checks it with the runtime's diarization result parser.

```powershell
pnpm nx run capture-runtime:speech-dialogue-benchmark -- `
  --manifest scripts/speech_dialogue_manifest.json `
  --audio-dir ../../tmp/speech-dialogue-audio `
  --model-dir "<installed speech-recognition model directory>" `
  --diarization ../../tmp/speech-dialogue-diarization.json `
  --model tea-asr-1.1 --device cuda `
  --output-dir ../../tmp/speech-dialogue-cuda
```

`--conditions` defaults to `A,B,C,D`. A transcribes the whole mix with word timestamps (`TeaAsrAdapter.transcribe`) and builds the speaker rows with the capture's own function for a transcript and diarization turns. B runs `PyAVFileDecoder.windows` through `ProgressiveAudioSession` and `SpeechRecognitionWindowTranscriber` (120 s windows, 30 s overlap, joined as in a capture); its rows have no speakers. C transcribes each trimmed utterance alone. D builds rows from A's words with the same function, using the reference turns in place of the diarizer; where two reference utterances overlap, the speaker who started earlier keeps that stretch, so a reply that exists only inside that overlap can still share the earlier speaker's row. For a dialogue shorter than one window, A and B recognize the same 30 s chunks, so their text is the same and only the rows differ.

Recall is per utterance within one character alignment of the whole dialogue: the reference utterances in time order against the rows in time order, so a one-character reply is not credited for the same character written elsewhere. A missing turn has recall below 0.2. Rows are grouped by measured length and by the planned gap. A row with words is merged when its words belong to two reference speakers; a row without words (B) is merged when it covers 400 ms, or half, of exclusive reference spans of two speakers. A short or mid turn is absorbed when its text is present (it is not missing) and every row that covers at least half of it is merged. Word speaker accuracy counts every word with one reference speaker after the best mapping of the diarizer's labels; a word whose start equals its end belongs to the utterance its moment lies in and counts as wrong when the capture gave it no speaker, and the report counts those words and the rows they form. For a missing turn, the report gives the distance to the nearest quiet-point chunk cut (A and D; the cuts chosen before a generation limit halves a chunk) or to the nearest chunk cut, window edge or overlap midpoint (B). Each cut also gets the share of the reference characters timed in the 5 s after it that were lost (each character placed at its share of its utterance's time), and counts as a drop at 40% or more, separately for cuts inside a turn and between turns. The report also gives the median cut distance of missing short turns more than 2 s from every cut against kept short turns, the characters lost, the row counts (rows without a speaker, rows of zero-length words, rows of at most two characters) and the number of recognized sentences; the JSON keeps the words of A and D with their assigned speakers. For A and D each short and mid turn also records how much of it the exclusive turns give to its speaker, how many of its words were assigned to that speaker, and whether one recognized sentence holds its words together with another speaker's. `d11-window-edge` and `d12-window-overlap` are longer than 120 s so that window edges fall inside them. The other dialogues are about one to one and a half minutes.

`--exact-silence` keeps long digital pauses and `--original-level` keeps quiet speech as it is; without them the benchmark runs the runtime as it is. The report records both. Each run needs a new output directory. `--dialogue` with `--allow-subset` scores a selection. Run the scoring tests with `pnpm nx run capture-runtime:test-speech-dialogue-benchmark`. This benchmark is a research tool, not a release gate.

## Speech level

`speech_level_benchmark.py` measures whether levelling the audio before recognition recovers a quiet speaker. The runtime's own treatment is `speechnorm`; the benchmark calls the same function, and each treatment takes the place of the runtime's own step. It takes the dialogue audio from above, sets speaker B 0 to 35 dB below A, adds room noise to the whole recording and compares the treatments with the untreated audio. `planned` keeps the gaps of the manifest; `long` puts 20 s of noise between the turns, so invented text can be counted. Run it from `packages/capture-runtime` with the speech environment:

```powershell
$env:PYTHONPATH = 'src'
.venv-speech-recognition/Scripts/python.exe scripts/speech_level_benchmark.py `
  --audio-dir ../../tmp/speech-dialogue-audio --output-dir ../../tmp/speech-level `
  --dialogue d05-short-runs,d06-dates --levels 0 -20 -35 --recordings planned `
  --model-dir "<installed speech-recognition model directory>" --model tea-asr-1.1-mini
```

Without `--model-dir` it reports only levels, delay and run time. `--diarization-model-dir`, with `--diarization-python` for the diarization environment, adds the speaker separation. `--room` gives B the echo of a room and `--noise-db` sets the noise against A. `--untreated-cuts` cuts the 30 s chunks where the untreated audio is quiet, as the runtime does; without it the treatment also moves the cuts. Five treatments of one 90 s dialogue at one level take about 80 s on an RTX 4060 Laptop GPU. The results are in the [research note](../../../.agents/RESEARCH/speech-recognition-level-adjustment-2026-12-13.md).

## Completeness of long recordings

`speech_completeness.py` measures recognized text without speaker assignment, using both 120 s windows and whole-file recognition. The windowed measurement reads the session's rows before publication. The report shows the kept character share, missing turns (recall below 0.2), and extra and repeated characters. The [verification guide](../../../.agents/GUIDES/verification-evidence.md#verification) defines the comparison with the last release.

The repetition score (`repeatedCharacters`) examines eight-character sequences after folding width and case and removing punctuation and whitespace. It counts an occurrence beyond its total count in the reference when a non-overlapping copy starts within the previous 80 characters of the recognized text. Each output character covered by those excess occurrences counts once.

`mix` makes a recording from a folder with `dialogue.txt` (a line `speaker|words` for each turn) and the spoken parts `part-01-A.wav`, `part-02-B.wav`, all 16 kHz mono. It writes the words beside the WAV file, where `measure` looks for them. Run it from `packages/capture-runtime`:

```powershell
$env:PYTHONPATH = 'src'
$python = '.venv-speech-recognition/Scripts/python.exe'
& $python scripts/speech_completeness.py mix --audio-dir ../../tmp/parts --recording ../../tmp/long.wav --seed 11
& $python scripts/speech_completeness.py measure --recording ../../tmp/long.wav `
  --model-dir "<installed speech-recognition model directory>" `
  --high-accuracy-model-dir "<installed speech-recognition-high-accuracy model directory>" `
  --output ../../tmp/long-today.json
```

From 0.15.0 TEA-ASR-1.1 is the optional unit `speech-recognition-high-accuracy` (#274), so `tea-asr-1.1` needs `--high-accuracy-model-dir`. To measure an earlier release, put its `src` (for example from `git archive v0.14.1 packages/capture-runtime/src`) in `PYTHONPATH` and run the same command without that option, with a `--model-dir` that holds TEA-ASR-1.1 beside mini and the aligner, as the speech recognition folder did before 0.15.0. Both the JSON output path and its Markdown sibling must be new. The JSON holds each window’s recognized sentences and the session’s rows before publication, so a missing passage can be traced through the join. It therefore holds the transcript: keep the output of a private recording on the machine. A recording of 14 minutes takes about four minutes on an RTX 4060 Laptop GPU.
