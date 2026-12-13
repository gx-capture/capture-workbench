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

`--conditions` defaults to `A,B,C,D`. A transcribes the whole mix with word timestamps (`TeaAsrAdapter.transcribe`) and builds the speaker rows with the capture's own function for a transcript and diarization turns. B runs `PyAVFileDecoder.windows` through `ProgressiveAudioSession` and `SpeechRecognitionWindowTranscriber` (120 s windows, 30 s overlap, midpoint stitch); its rows have no speakers. C transcribes each trimmed utterance alone. D builds rows from A's words with the same function, using the reference turns in place of the diarizer; where two reference utterances overlap, the speaker who started earlier keeps that stretch, so a reply that exists only inside that overlap can still share the earlier speaker's row. For a dialogue shorter than one window, A and B recognize the same 30 s chunks, so their text is the same and only the rows differ.

Recall is per utterance within one character alignment of the whole dialogue: the reference utterances in time order against the rows in time order, so a one-character reply is not credited for the same character written elsewhere. A missing turn has recall below 0.2. Rows are grouped by measured length and by the planned gap. A row with words is merged when its words belong to two reference speakers; a row without words (B) is merged when it covers 400 ms, or half, of exclusive reference spans of two speakers. A short or mid turn is absorbed when its text is present (it is not missing) and every row that covers at least half of it is merged. Word speaker accuracy counts every word with one reference speaker after the best mapping of the diarizer's labels; a word whose start equals its end belongs to the utterance its moment lies in and counts as wrong when the capture gave it no speaker, and the report counts those words and the rows they form. For a missing turn, the report gives the distance to the nearest quiet-point chunk cut (A and D; the cuts chosen before a generation limit halves a chunk) or to the nearest chunk cut, window edge or overlap midpoint (B). Each cut also gets the share of the reference characters timed in the 5 s after it that were lost (each character placed at its share of its utterance's time), and counts as a drop at 40% or more, separately for cuts inside a turn and between turns. The report also gives the median cut distance of missing short turns more than 2 s from every cut against kept short turns, the characters lost, the row counts (rows without a speaker, rows of zero-length words, rows of at most two characters) and the number of recognized sentences; the JSON keeps the words of A and D with their assigned speakers. For A and D each short and mid turn also records how much of it the exclusive turns give to its speaker, how many of its words were assigned to that speaker, and whether one recognized sentence holds its words together with another speaker's. `d11-window-edge` and `d12-window-overlap` are longer than 120 s so that window edges fall inside them. The other dialogues are about one to one and a half minutes.

Each run needs a new output directory. `--dialogue` with `--allow-subset` scores a selection. Run the scoring tests with `pnpm nx run capture-runtime:test-speech-dialogue-benchmark`. This benchmark is a research tool, not a release gate.

## Stretches without a recognized word

`speech_unrecognized_stretches.py` asks whether lost speech can be found afterwards, from a saved dialogue report and its audio. It is offline and needs Python 3.13 and NumPy; the speech environment has both. Run the commands from the worktree root.

```powershell
./packages/capture-runtime/.venv-speech-recognition/Scripts/python.exe `
  packages/capture-runtime/scripts/speech_unrecognized_stretches.py `
  --report tmp/speech-dialogue-cuda/speech-dialogue.json `
  --audio-dir tmp/speech-dialogue-audio `
  --variant-diarization tmp/speech-variant-diarization.json `
  --output-dir tmp/speech-unrecognized-stretches
```

Two detectors look for a stretch of at least N seconds (1, 1.5, 2, 3 and 5) that no word touches; each word, or each row in B, blocks its span plus 100 ms on both sides, even when it is a single point.

- **Energy**: at least 50% or 70% of the stretch's 20 ms frames are loud. A frame is loud above 1.5 times the recording's 10th percentile level, bounded to 10% to 80% of its 90th percentile.
- **Turns**: the stretch lies in the union of all speakers' turns. No level is involved. A uses the diarization worker's turns, D the reference turns. B has no turns.

A lost part is a run of reference characters that the dialogue alignment did not keep. Substitutions count as lost. Character times are estimates spread evenly over each utterance. Touching or overlapping lost parts form one loss before the 1 s minimum applies. The report counts shorter losses and missing replies shorter than N separately.

An alarm is true if it overlaps a loss of at least 1 s or comes within 2 s of one. The report also scores a 5 s tolerance. Precision is the share of true alarms. Recall is the share of eligible losses with an alarm within tolerance. Strict scoring requires lost speech to cover at least half the alarm.

For each N, chance is the share of possible start times where an N-second alarm would score as true, including the inserted-sound rule below. Each recording contributes the time from zero to its duration minus N. For a loss from a to b and tolerance T, starts from a − T − N through b + T qualify. Overlapping ranges count once.

Every mix is also measured with changed audio (seed 557). Variants include 20 dB less gain, white noise at 20 and 10 dB SNR, and a hum, clicks or a tone in gaps between utterances. Other variants insert a 5 s pause after every third utterance. Overlapping turns delay the cut until speech ends. Each distinct cut gets one pause with 4 s of a 60 Hz hum, clicks, an 880 Hz tone, breathing-like noise bursts, laughter-like voiced bursts or babble (eight excerpts of the recording mixed together). Clicks use the mix's RMS level over the whole gap or sound, including the time between clicks.

Words, rows and estimated losses come from the clean run. Spans crossing a cut split around the pause. The longest piece keeps the text. This cannot show words that recognition might add over a sound. An alarm that spends at least half its duration on inserted sounds is false even beside a loss. The report counts the sounds that any alarm touches.

The turns of changed audio need a diarization run of their own. `--write-variants` writes the changed mixes (about five hours of audio, 600 MB) with the index that the diarization target reads. Without `--variant-diarization` the turn detector is measured on clean audio only.

```powershell
./packages/capture-runtime/.venv-speech-recognition/Scripts/python.exe `
  packages/capture-runtime/scripts/speech_unrecognized_stretches.py `
  --report tmp/speech-dialogue-cuda/speech-dialogue.json `
  --audio-dir tmp/speech-dialogue-audio `
  --write-variants tmp/speech-variant-audio
pnpm nx run capture-runtime:speech-dialogue-diarization -- `
  --audio-dir ../../tmp/speech-variant-audio `
  --model-dir "<installed speaker-diarization model directory>" `
  --output ../../tmp/speech-variant-diarization.json
```

The changed audio depends only on the mixes and the manifest, so one diarization serves the reports of both models. The Markdown tables give chance for every N at both tolerances. For changed audio they show energy at 50% and the turn detector where available. The JSON keeps every setting and lists each alarm's dialogue and times for listening. Each run needs a new or empty output directory.
