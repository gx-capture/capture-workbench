# Decision: TEA-ASR speech recognition under `speech-recognition`

## Decision

The product is Taiwan-first; more selectable models may follow. Speech recognition runs
`JacobLinCool/TEA-ASR-1.1` (Qwen3-ASR-1.7B fine-tune, Traditional Chinese with Taiwan
vocabulary) and its smaller `JacobLinCool/TEA-ASR-1.1-mini`. They ship as two packs, the
`cuda` and `cpu` contents of `speech-recognition` (see "Two packs per machine" below). A
machine with the NVIDIA driver installs the `cuda` pack, whose default is TEA-ASR-1.1 on
CUDA; a classified CUDA failure retries that same checkpoint once on CPU, and the pack also
holds mini for explicit selection and development tests. A machine without the driver
installs the `cpu` pack, which runs mini on CPU. Word times come from
`Qwen/Qwen3-ForcedAligner-0.6B-hf` in both packs. faster-whisper and CTranslate2 are removed.

The public requirement id `whisper-primary` is renamed to `speech-recognition` (breaking under
the 0.x policy; the user chose a generic id over keeping the old one). Engine provenance is
`speech-recognition` with model `tea-asr-1.1` or `tea-asr-1.1-mini`.

Inference uses Transformers 5.20.2's native Qwen3-ASR, ported from Transcript Workbench, whose
verification record compares it with the official `qwen-asr` package (identical transcript on
the reference clip):

- TEA checkpoints keep the original Qwen3-ASR layout; they load with the matching `-hf`
  architecture directory's configuration and processor plus a four-rule `key_mapping`.
- The tokenizer is `PreTrainedTokenizerFast` from the TEA directory; `AutoTokenizer` drops the
  tokenizer.json decoder step that deletes private-use marker characters.
- TEA loops on long input (stable at 60 s, loops at 90 s): audio is cut into ~30 s chunks at
  the quietest 100 ms, and a chunk that reaches the generation limit is retried as halves while
  they last at least 5 s. Retained pieces that reach the limit or still loop are counted in a
  warning, once per cause and recording range when two windows overlap. Their positions stay
  inside the speech worker (#568).
- The recognizer does not hear the recording as it is. Long digital silence is shortened
  ([#570](../RESEARCH/speech-recognition-dialogue-turns-2026-12-09.md#does-digital-silence-between-turns-cost-turns)),
  and quiet speech is raised
  ([#529](../RESEARCH/speech-recognition-level-adjustment-2026-12-13.md)). Both were judged on
  TEA-ASR-1.1 only (owner, 2026-12-14). They run for mini too, which makes more errors with
  raised speech; there is no condition on the model.
- Chinese (`language="zh"`) is the default, as the model card recommends for Taiwan speech;
  it also keeps dense Chinese-English code-switching from being translated. A host may name
  the spoken language of a recording (`spokenLanguage`, 0.8.0); Japanese transcripts are then
  written in Japanese kanji forms (`capture_runtime/speech/infrastructure/japanese_kanji`).
- For Chinese recordings, the runtime composes a system prompt from optional
  `expectedTerms`. See the [synthetic expected terms benchmark](../RESEARCH/speech-recognition-expected-terms-2026-12-09.md#conclusion)
  for the measured effect and its limits.

Only the `cuda` speech pack uses CUDA PyTorch (the CUDA 12.8 index on Windows); it is about
12.5x faster than CPU for transcription. The `cpu` speech pack and diarization use CPU PyTorch;
diarization takes about a minute per 40-minute recording on CPU against about 10 s on GPU, for a
far smaller worker. The CUDA speech extra is declared conflicting with the CPU extras in uv, and
each worker builds in its own environment.

A worker archive above 1.9 GB is published as ordered parts `<archive>.001`, `.002`, ... because
GitHub release assets must stay under 2 GB (the CUDA speech worker archive is about 2.95 GB). The
catalog keeps the whole archive's size and digest and lists each part with its own digest and URL;
the installer downloads every part into its place in the archive, checks each part and the whole
archive, then extracts as before. Worker extraction is bounded at 8 GiB.

## Renames

Requirement id, engine provenance and constant (`SPEECH_RECOGNITION_REQUIREMENT_ID`); extra
`whisper` → `speech-recognition`; worker `workers/speech_recognition_main.py`, spec, build
script, worker directory, executable and archive/manifest stem `capture-engine-speech-recognition`;
nx targets `build-speech-recognition-worker`, `verify-speech-recognition-worker`,
`generate-speech-recognition-preflight-catalog`, `verify-speech-recognition-preflight`; catalog,
boundary and preflight flags `--speech-recognition-*`; stages `speech-*`. Internal module names
`speech_session.py` and `progressive_speech.py` keep the binary protocol.
`whisper_download.py` is removed: installation uses the pinned direct-file lock pipeline, like
`speaker-diarization`.

## Consequences

- The release model-source lock pins the TEA-ASR and aligner files (about 7.5 GB).
  Install-time bounds were raised to admit them (4 GiB per file, 8 GiB per unit, 10 GiB
  across the lock).
- The `speech-recognition-private-reference` fixture is the owner's 40-minute Taiwanese Mandarin interview
  (M4A, 39,199,307 bytes), which replaced the earlier MP3 when that file could not be found. Two
  identical runs of the published 0.7.1 worker on CUDA froze its expected normalized output
  (`tea-asr-1.1`, 106 segments) on 2026-10-25. The file stays private and is never committed.
- Size budgets cover only the runtime executable and the NSIS installer, which hold no worker,
  so they are unchanged. Worker archives are bounded by the catalog: under 2 GB per part and
  8 GiB per archive and extracted tree.
- Consumers that install `whisper-primary` (for example law-prep's AI service) change the id
  when they move to the release that contains this decision.

## Optional Taiwan speech pack (2026-11-01)

Speech recognition and speaker identification are an optional pack the user downloads by
choice; documents never wait for them. The runtime reports `speech-recognition` with
`optional: true`, like `speaker-diarization`. Capture Workbench lists both units in a
"Taiwan speech pack (optional)" panel, each with its own download button, and still asks for a
unit when a recording arrives without it.

Before downloading, the user sees what each model is: a guide per unit (what it does, which
languages it suits, the hardware it runs on, what the download contains and the license), kept in
`capture-workbench-ui` as `CAPTURE_UNIT_GUIDES` and shown by both the desktop app and the Web
Component setup list. The guide's facts come from the pinned model cards and the published
worker archives; change them together with the model-source lock. Download size is not one of
those facts: both hosts format the runtime requirement's `downloadBytes`. The speech guide is
shown before the runtime picks a pack, so it describes both packs and keeps its title.

## Choosing the model (2026-11-04)

The runtime setting `CAPTURE_SPEECH_RECOGNITION_MODEL` picks the recognizer:

- `auto` (the default) runs the installed pack's model: `tea-asr-1.1` on the `cuda` pack
  (the CPU retry after a classified CUDA failure keeps that same checkpoint), and
  `tea-asr-1.1-mini` on the `cpu` pack.
- `tea-asr-1.1-mini` runs on either pack. `tea-asr-1.1` runs on the `cuda` pack, on either
  device: a CPU retry keeps the chosen model, so it is slow but stays the model the host asked
  for. The `cpu` pack does not hold it, so the capture fails with `requirement_unavailable`
  (stage `extraction`, not retryable) before a worker starts, and the requirement stays `ready`
  with that sentence in `detail`.
- On the `cuda` pack, when the GPU is tried and when it falls back are unchanged. The `cpu`
  pack always runs on CPU. Provenance reports the model and device that produced the result.

Why: development transcriptions run mini on CUDA (the user's choice on 2026-11-04,
for speed), while release smokes and the private fixture stay on TEA-ASR 1.1 / CUDA.
It is a runtime setting, not a capture option, so the contract set is unchanged. The runtime sends the choice to the worker only when it is not `auto`: run option
`model` for one-shot captures, `CAPTURE_SESSION_SPEECH_MODEL` for a streaming session worker,
whose warm-worker key includes it. It replaces `CAPTURE_WHISPER_PRIMARY_MODEL` and
`CAPTURE_WHISPER_FALLBACK_MODEL`, which were validated but never reached the worker.

The `cuda` pack holds both models. The `cpu` pack holds only mini and the aligner, in a worker
built without the CUDA libraries (issues #274 and #154). The desktop app does not expose the
model setting or the pack choice yet: it launches the runtime with a fixed environment, so
either would need a field in `speech-gpu-settings.json` and a line in `launch_policy.rs`.

## Device follows the machine (2026-11-04)

The `cuda` pack uses the GPU when one is present and the CPU when it is not. Its default
checkpoint is TEA-ASR 1.1 on both devices, and an explicit model choice stays the same across
a CPU retry: a run never switches to mini because the device is CPU. Mini on CPU is what the
`cpu` pack installs on a machine without the NVIDIA driver; that is a per-machine choice made
at install time, not a per-run fallback.

OCR already selects DirectML when a GPU is usable and the CPU otherwise.
Diarization's adapter uses CUDA when that process can see one. Its shipped worker
is CPU PyTorch, so that process has no GPU and stays on CPU.

A development test that transcribes real audio sets
`CAPTURE_SPEECH_RECOGNITION_MODEL=tea-asr-1.1-mini` and
`CAPTURE_SPEECH_RECOGNITION_ALLOW_CPU_FALLBACK=false`, then checks provenance
`tea-asr-1.1-mini` with device `cuda`, as
[the research note](../RESEARCH/tea-asr-1.1-mini-gpu-2026-11-04.md) specifies.
Release smokes and `speech-recognition-private-reference` stay on `tea-asr-1.1` / `cuda`, and
those smokes force the `cuda` pack.

## Two packs per machine (2026-11-11)

Issue #154. A release catalog offers `speech-recognition` as two contents. `cuda` is the
CUDA worker with the lock's full speech files (about 10.5 GB to download). `cpu` is a CPU
PyTorch worker of about 302 MiB with mini, its architecture directory and the aligner (about
3.72 GB). The requirement id, the contracts and the model-source lock do not change. The
runtime chooses at install time: `auto` takes `cuda` when `System32\nvcuda.dll` exists under
`SystemRoot`, otherwise `cpu`; `CAPTURE_SPEECH_RECOGNITION_VARIANT=cuda` or `cpu` forces one.
The choice is written into the install record and never re-detected; switching packs is
uninstall, then install.

The product owner decided on 2026-11-11, on issue #154:

1. End-to-end evidence for `auto` is a run on the development machine with
   `CAPTURE_SPEECH_RECOGNITION_VARIANT=cpu`, plus the unit tests of the driver check. No
   machine without a driver is required.
2. The `cpu` pack's release evidence is one manual TEA-ASR-1.1-mini transcription on CPU,
   recorded in the release runbook. The model-source lock and the frozen private fixture stay
   `tea-asr-1.1` / `cuda`. The candidate verifier also installs the candidate's own `cpu` pack
   and transcribes the same private audio, checking provenance, a non-empty transcript and
   ordered segments against no frozen transcript.
3. A release carries both packs. A model-enabled release whose `speech-recognition` has a
   single delivery or only one content fails the release tools: `build-release-artifacts`
   (`release.py`), the candidate verifier and the local release consumer smoke.
4. The unit guide shown before the download describes both packs; its title stays
   "台灣語音轉文字（TEA-ASR 1.1）".

## Per-capture GPU execution (2026-12-12)

Issues #554 and #553. A recording start may set `requireSpeechRecognitionGpu`.
Omission and explicit `false` are the same request: that capture keeps the
runtime's `CAPTURE_SPEECH_PREFER_GPU` and
`CAPTURE_SPEECH_RECOGNITION_ALLOW_CPU_FALLBACK`. `true` applies only to speech
recognition for that capture. The effective settings are computed locally and
do not rewrite shared configuration or the process environment:

```text
preferGpu        = requireSpeechRecognitionGpu OR runtime speech_prefer_gpu
allowCpuFallback = runtime speech_recognition_allow_cpu_fallback
                   AND NOT requireSpeechRecognitionGpu
```

The warm-worker key includes those effective values, so a worker that was
allowed to fall back to CPU is not reused for a capture that requires a GPU.

Scope is speech recognition on both recording paths: the windowed session and
the whole-recording worker, including when `identifySpeakers` is true. The
in-process recognizer uses the same effective settings. Speaker diarization,
OCR and structuring are outside it. The packaged diarization worker stays on
CPU PyTorch and always allows CPU fallback; its device provenance stays its own.

On the `cpu` pack the capture fails with `speech_recognition_gpu_unavailable`
(stage `extraction`, not retryable) as soon as the installed content id is
known, before a worker starts. The pack is not re-detected and is not
replaced. On the `cuda` pack, no usable GPU, a hidden GPU, or a classified GPU
failure during load or inference ends the capture with the same code, before
any CPU inference and without a CPU retry or a model substitution. On the `cpu`
pack the GPU check comes before the installed-model check, so an explicit
`tea-asr-1.1` there also ends with `speech_recognition_gpu_unavailable`. A
missing speech recognition installation keeps the existing
`requirement_unavailable`. A non-recording source that sets
the field fails the operation with `invalid_speech_recognition_gpu_requirement`,
the same stage, not retryable. A structurally valid start is still HTTP 202.

Successful recognition reports the existing `extractionEngine.device` of
`cuda`. There is no new provenance field. The Workbench sends no such field.
