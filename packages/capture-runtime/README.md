# Capture Runtime v2

Capture Runtime is the authenticated, local Windows runtime for Capture
Workbench. It exposes only the v2 protocol; no compatibility routes or legacy
wire models are shipped. The host installs each engine as a requirement
(install unit) through `/v2/runtime/*`; OCR, speech recognition and speaker
diarization run as separately packaged worker processes.

## OCR

The `capture-engine-ocr` worker serves requirement `text-recognition`: PP-OCRv6
medium detection and recognition (Traditional Chinese multilingual dictionary)
on DirectML, or on the CPU when the compute plan selects it
(`src/capture_runtime/assets/ocr-profile.json`). The runtime orders the regions
of each page (`ocr_reading_order.py`), including furigana on horizontal pages
and boxed vertical passages. A page scanned on its side or upside down is put
upright first when the orientation classifier and the page's own lines agree
(`ocr_upright_page.py`); positions come back on the page as given.
Printed horizontal lines beside text with nothing written on them, such as the
blanks of an exam, are listed beside the text and never written into it
(`ocr_unwritten_lines.py`).

When upgrading from 0.10, install Text recognition once after starting
0.11. Startup removes the retired OCR installation under the app-data
lock. The download cache reuses verified model bytes by SHA-256. The runtime
reads historical capture records in place and exposes the current OCR
identities in its API.

The optional unit `vertical-japanese-reader` delivers the NDLOCR-Lite models
(no worker of its own; vendored layout code in
`src/capture_runtime/ocr/infrastructure/_vendor/ndlocr_lite/`). A vertical page whose text has
kana is read by it (`ocr_vertical_routing.py`, `ocr_vertical_reader.py`);
without the unit the page keeps the regular result and the capture names the
requirement ID in `suggestedRequirementIds`. See the
[decision record](../../.agents/DECISIONS/vertical-japanese-ocr.md).

Routing (`ocr_vertical_routing.py`): every page gets the regular first pass. A
page goes to the reader when the reading-order policy treats it as vertical, at
least three boxes are tall (height at least twice the width), at least 80% of
the recognized characters lie in tall boxes, and the page is Japanese (at least
5% kana; a first pass without kana and a character-weighted mean score of at
least 0.85 settles that it is not). A routed page takes the reader's lines,
order and scores as whole regions. Reader files that are altered, a reader
that fails in inference, or one whose recognizers are not proven to run on the
selected DirectML device, fail the page; a reader result with no text or under
half the first pass's characters keeps the first pass. Provenance (`model`,
`modelDigest`, `device`) still names the regular pipeline.

Known limits of the reading order and the reader:

- Pages that mix directions (vertical share under 80%) stay with the regular
  pipeline; no reader handles them well.
- Page structure of dense vertical periodical scans is not reliable: facing
  pages with a narrow gutter, page-tall rules, bands interrupted by a title or
  picture, detector boxes that span two bands, titles, authors and page numbers.
- About a fifth of furigana on textbook pages is not set aside; a reading over a
  line without ideographs stays in place, and furigana on the horizontal
  questions of a mixed page stays interleaved.
- Ruby on a routed page is whatever the reader returns, and its scores are not
  calibrated against the regular pipeline's.

`scripts/ocr_benchmark.py` (opt-in, uncached Nx `capture-runtime:ocr-benchmark`;
its tests are `capture-runtime:test-ocr-benchmark`) scores page layouts against
private local material; it is a research tool, not a release gate.

```powershell
pnpm nx run capture-runtime:build-ocr-worker
```

## Speech recognition

Speech recognition is requirement `speech-recognition`, which a release offers
as two packs (catalog contents). The `cuda` pack is the
`capture-engine-speech-recognition` worker on CUDA PyTorch with TEA-ASR 1.1 and
TEA-ASR 1.1 mini; TEA-ASR 1.1 runs on CUDA, and a classified CUDA failure retries
that same checkpoint once on CPU. The `cpu` pack is the
`capture-engine-speech-recognition-cpu` worker on CPU PyTorch with mini only; it
always runs on CPU. At install time `auto` takes `cuda` when
`%SystemRoot%\System32\nvcuda.dll` exists and `cpu` otherwise;
`CAPTURE_SPEECH_RECOGNITION_VARIANT=cuda` or `cpu` forces a pack. The installed
pack is recorded and not re-detected later. Qwen3 forced alignment follows on the
same device in both packs. Models and processors load only from digest-verified
local directories. Recognition uses 30-second quiet-point chunks and bounded
retries for generation loops; results warn when a chunk still reaches its token
limit.

`CAPTURE_SPEECH_RECOGNITION_MODEL` chooses the recognizer. `auto`, the default,
runs the installed pack's model: TEA-ASR-1.1 on the `cuda` pack, including the
CPU retry, and TEA-ASR-1.1-mini on the `cpu` pack. `tea-asr-1.1-mini` runs on
either pack. `tea-asr-1.1` runs on the `cuda` pack on either device; on the `cpu`
pack the capture fails with `requirement_unavailable` before a worker starts.
On the `cuda` pack, `CAPTURE_SPEECH_PREFER_GPU` defaults to `true` and controls
whether CUDA is tried. `CAPTURE_SPEECH_RECOGNITION_ALLOW_CPU_FALLBACK=false` turns the
retry off. Provenance names the model and device that produced the result.

A development test that transcribes real audio sets
`CAPTURE_SPEECH_RECOGNITION_MODEL=tea-asr-1.1-mini` and disables CPU fallback,
then checks `tea-asr-1.1-mini` / `cuda`; see
[the research note](../../.agents/RESEARCH/tea-asr-1.1-mini-gpu-2026-11-04.md).
Release smokes and the private fixture stay on TEA-ASR 1.1 / CUDA and force the
`cuda` pack.

The `speech-recognition` extra uses Transformers 5.20.2 and the Windows cu128
build of PyTorch 2.11.0; speaker diarization uses CPU PyTorch. A worker archive
above 1.9 GB is published as ordered parts (`<archive>.001`, ...), each under
GitHub's 2 GB asset limit, and the installer joins and verifies them. See the
[decision record](../../.agents/DECISIONS/speech-recognition-tea-asr.md) for required
re-approval, private-output remeasurement and package-size checks.

Speech recognition and speaker diarization engine provenance records the result device, total processing time in `elapsedMs` (including any failed CUDA attempt and CPU retry), and the successful attempt's stage times in `stageMs`.

`scripts/speech_benchmark.py` (opt-in, uncached Nx `capture-runtime:speech-benchmark`;
its tests are `capture-runtime:test-speech-benchmark`) measures how a list of
expected terms, given to the recognizer as its prompt, changes term recall,
insertions, the other text and recognition time on synthetic speech.
`--token-scores` also records greedy token probabilities and reports how well
they rank recognition errors, including the misheard invented terms. See
[`scripts/speech_benchmark.md`](scripts/speech_benchmark.md) and the research notes on
[expected terms](../../.agents/RESEARCH/speech-recognition-expected-terms-2026-12-09.md) and
[token confidence](../../.agents/RESEARCH/speech-recognition-token-confidence-2026-12-09.md).
It is a research tool, not a release gate.

`scripts/speech_dialogue_benchmark.py` (opt-in, uncached Nx
`capture-runtime:speech-dialogue-benchmark`, after
`capture-runtime:speech-dialogue-diarization`; its tests are
`capture-runtime:test-speech-dialogue-benchmark`) measures lost turns and
merged speaker rows on synthetic two-speaker dialogue; see
[`scripts/speech_benchmark.md`](scripts/speech_benchmark.md) and the research note on
[dialogue turns](../../.agents/RESEARCH/speech-recognition-dialogue-turns-2026-12-09.md).
`scripts/speech_level_benchmark.py` uses the same dialogues to compare level
adjustments for a quiet speaker; see the research note on
[level adjustment](../../.agents/RESEARCH/speech-recognition-level-adjustment-2026-12-13.md).
Both are research tools, not release gates.

## Public endpoints

All runtime endpoints require the configured Bearer token. `GET /v2/health/ready`
returns one readiness document whose `capabilities` list the capture kinds,
structuring modes, upload and chunk limits, event timing, and whether a finalized
recording is transcribed window by window, with partial results as each window
completes (`supportsProgressiveRecording`). Transcription starts after the upload
is finalized.
The capture lifecycle uses `/v2/ingestions` and `/v2/captures`; runtime
requirements, model options, and installations use `/v2/runtime/*`.

Provisioning owns the `RequirementInstaller` port. `SystemRequirementInstaller`
handles engine units and delegates structuring requirements through the
`StructuringRequirementInstaller` port to `OllamaRequirementInstaller`.
Structuring uses that same adapter for model-option installations.

`POST /v2/captures/{capture_id}/structure` runs the runtime structuring provider
for a capture that is awaiting structuring. When that provider is not
configured, or it reports that it is unavailable, the route answers `503` with
problem code `requirement_unavailable` and the fixed message "The structuring
provider is unavailable." The capture stays `awaiting_structuring`, so the same
request can succeed once the provider is available. When the provider's output
fails validation, including a structuring engine that does not match the
provider, the route answers `422` with problem code `structuring_invalid_output`
and the fixed message "Structuring output failed strict schema or provenance
validation." The capture returns to `awaiting_structuring`, so the caller can
send the request again. The capture is not failed. A capture the runtime
structures on its own has no caller to retry, and that flow still fails the
capture with the same code. When the capture is cancelled while the provider is
working, the capture ends `cancelled`. This route answers `409` with problem
code `invalid_capture_state` and the fixed message "The capture was cancelled."
Cancellation does not return the capture to `awaiting_structuring`. A request
that ends without a cancel request, because the client went away or the runtime
is stopping, does return it. Any other
provider error, including a timeout, also returns the capture to
`awaiting_structuring`; the response stays that failure's existing server
error. Host structuring (`/structure/session`, batch submit, `/structure/commit`,
and `/structure/failure`) does not call that provider and does not return these
problems.

### Ingestion size limits

Source ingestion (`POST /v2/ingestions`) enforces byte limits per declared source kind: recordings (`recording`) may reach the configured `CAPTURE_MAX_UPLOAD_BYTES` (default 50 MiB), while document sources (`pdf` and `image`) are capped at `min(CAPTURE_MAX_UPLOAD_BYTES, 50 MiB)`. A source declared `recording` and larger than 50 MiB must start with a recording signature: the chunk that shows otherwise is rejected with `chunk_rejected` and is not stored. Readiness (`GET /v2/health/ready`) reports the configured `CAPTURE_MAX_UPLOAD_BYTES` in `capabilities.maxUploadBytes`.

The immutable contract catalog is authenticated separately at
`GET /meta/v2/contracts`. The index points to a content-addressed bundle at
`/meta/v2/contracts/sha256/{sha256}`. Responses carry the bundle ETag, digest,
and `Cache-Control: public, max-age=31536000, immutable`. A mismatched digest
fails closed.

## Contract asset

`src/capture_runtime/assets/contract-set.json` is the canonical byte-stable
bundle. Its adjacent `contract-set.sha256` file contains the lowercase SHA-256
of those exact bytes. `scripts/generate_contracts.py --check` verifies the
asset and fails when model, operation, problem, or route metadata drifts.

## Local verification

```powershell
uv run --python 3.13 python scripts/generate_contracts.py --check
uv run --python 3.13 pytest -q
```

The packaged executable includes both contract asset files under
`capture_runtime/assets` and performs a startup route-inventory drift check.

## Runtime startup and app-data lock

`capture-runtime serve` (entry `capture_runtime.__main__:main`) resolves
`RuntimeSettings.from_env()` (`CAPTURE_APP_DATA_DIR`, defaulting to
`%LOCALAPPDATA%/CaptureWorkbench/runtime` on Windows) and acquires a non-blocking
exclusive OS lock on `<app_data_dir>/runtime.lock` (`msvcrt.locking` on Windows,
`fcntl.flock` on POSIX) before running startup sweeps or creating the FastAPI app.
The file handle stays open for the lifetime of the runtime process so the OS
releases the lock on normal exit or process death. If another Capture Runtime
still holds the lock after a 10-second wait (Windows releases a stopped
process's lock asynchronously, so a quick restart retries), startup leaves existing files untouched, prints
`capture-runtime: the app data directory is in use by another Capture Runtime.`
to stderr (without the directory path), and exits with code `10`
(`EXIT_APP_DATA_IN_USE`).

The sidecar writes UTF-8 diagnostics to
`<app_data_dir>/logs/runtime-diagnostics.log`. It rotates at 1 MiB and keeps up
to three backups alongside the active file. Lines carry a UTC timestamp and
allowlisted fields for runtime startup, terminal capture outcomes, and worker
failures. Elapsed milliseconds are measured from capture creation to the
failure or terminal transition. Tokens, IDs of individual captures and sources,
file names, paths, URLs, and source content are excluded.

A `worker-failure` line ends with the worker's own error when it was an
operating system error: `workerErrorType` is `OSError` or one of its built-in
subclasses, and `osErrorNumber` is the operating system's error number (on
Windows the Win32 error code when the error carries one, otherwise `errno`;
when the error carries neither, as an error raised by a Rust library such as
safetensors, the number in the `(os error N)` suffix of its message).
The worker writes them on stderr as `capture-worker-error:<type>[:<number>]`;
the runtime drops a value it cannot validate, and never records the error's
message. Both are `none` for other errors and for workers that predate the
marker.

## Speaker diarization worker

`capture-engine-diarization` is a separately packaged worker that answers "who
spoke when" for an audio or video file. It speaks the same JSON-lines worker
protocol as the OCR and TEA-ASR workers, with requirement id
`speaker-diarization`.

The optional install unit runs in its own process and supplies anonymous speaker
labels when a capture requests speaker identification.

- Model: NVIDIA `Nemotron-3-Diarization` under OpenMDW-1.1, using the native
  Transformers 5.20.2 implementation. The digest-verified local directory contains
  `config.json`, `processor_config.json` and `model.safetensors`. The worker loads
  with `local_files_only=True` and never reads a Hugging Face token.
  Regular turns retain overlapping activity above 0.5; exclusive turns select
  only the highest-scoring active speaker per 10 ms frame.
- `run` returns `turns` (may overlap when people talk at once), `exclusiveTurns`
  (never overlap), `durationMs`, `provenance` and `warnings`. Times are
  milliseconds; speakers are anonymous labels such as `SPEAKER_00`.
- Options: `maxDurationMs`, `preferGpu`, `allowCpuFallback`.
  A recognized CUDA failure retries the same model once on CPU.
- `capture_runtime.diarization.infrastructure.speaker_alignment.assign_speakers` gives timed transcript
  spans a speaker from those turns; a tie or an uncovered span stays unassigned.

```powershell
pnpm nx run capture-runtime:build-diarization-worker
```

The `diarization` dependency group installs CPU PyTorch. GPU diarization needs
a CUDA build of PyTorch in the worker environment.

The built-in `ollama` provider chooses a fresh ephemeral `127.0.0.1` port for
each bounded lease and verifies the listening PID against its direct `ollama serve`
child before using HTTP or CLI commands. Failed ownership/bind attempts stop the
child and retry up to five times. `CAPTURE_OLLAMA_HOST` is silently ignored;
the runtime overrides inherited `OLLAMA_HOST` for its child and install commands.
`external-ollama` continues to use `CAPTURE_OLLAMA_ENDPOINT` unchanged.
