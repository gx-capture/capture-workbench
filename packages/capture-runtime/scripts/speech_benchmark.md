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
