# Changelog

## Unreleased

### Compatibility policy

Capture Workbench follows an explicit 0.x compatibility policy:

- While the runtime is `0.x`, a minor-version change may be breaking.
- Capture Workbench clients therefore require the same runtime major and minor
  version during the readiness handshake; patch updates remain compatible.
- The in-scope consumers are the published Web Component package, Cert
  Prep's Angular, Python, and desktop hosts, and LAW's web app and Python AI
  service. They must be deployed on the same minor before a runtime release
  is enabled.
- `compatibleRuntimeMinor` is a temporary, explicit break-glass setting for a
  coordinated rollback or split-minor migration. Remove the override after the
  consumer and runtime are aligned; reverting the consumer package is the
  rollback path if an undiscovered incompatibility is found.

The consumer consistency check is a permanent CI gate for the declared
runtime, package lock, Python host, desktop host, and browser host versions.

## 0.16.0

A minor release that changes the contract: the runtime reports the printed lines
of a page that have nothing written on them (#678), pages scanned on their side
or upside down are put upright before recognition (#669), two columns are read
one after the other when one of them holds a table (#665), and the audio engines
no longer contain the published contract, so a later release that changes only
the contract keeps them (#681). The runtime and every host upgrade together.

The contract set moves from
`f4ce668ec67c594fd1bf8575d06344f1fbca34ca95e6f60b9fec8d1eafe0b536` to
`773b197a171e40c76e04d087b6edbad4ec2dc45b514bbdcc70d619f5e42bb028`. The capture
document schema stays
`8018a3f168269b233116fd3d754245e1f616ae77fe3e982d61404e84e32204e3`,
`schemaVersion` stays `"2"` and `runtimeApiVersion` stays `"2.0"`.

The text recognition sources are pinned to the snapshot for
`capture-runtime-model-sources-v0.16.0` (OCR profile `ocr-24d99d5eac046099`).
The speech models, the speaker models and the private speech fixture's frozen
transcript are unchanged.

### Breaking for clients and hosts: moving from 0.15.0

- The pages of the OCR projection have the new list `unwrittenLines`. Hosts that
  compare the contract set or list the fields of a page exhaustively add it; a
  host that uses the text only changes nothing else.
- The runtime minor is 16. The Web Component and both 0.16.0 clients require the
  same runtime major and minor at the readiness handshake (see "Compatibility
  policy"), so they refuse a 0.15.x runtime, and 0.15.x clients refuse this one.
- An update from 0.15.0 downloads the text recognition, speech recognition and
  speaker diarization workers again. Speech and speaker models that are still in
  the shared download cache are not downloaded again.

### Text recognition

- The recognizers of the optional vertical Japanese reader now need the same
  DirectML execution evidence as the regular pipeline (#248). Each session is
  proven when it is created: ONNX Runtime's CPU fallback is disabled, at least
  one node is assigned to DirectML, and the selected adapter is still the one the
  compute plan chose. A page whose recognizers ran on the CPU while the result
  said `directml` now fails instead; there is no CPU retry. The recognized text
  and the contract do not change.
- When a page fails on a pipeline the OCR worker kept from an earlier run, or on
  the CPU, the worker reports that failure. Before, it tried to end profiles that
  were already closed or never opened, and reported a failed cleanup instead.
- When the selected adapter changes while the OCR pipeline is being built, when
  another check of the new pipeline fails, or when its DirectML evidence is
  rejected, the execution profiles are ended once and deleted, and the worker
  reports that failure instead of a failed cleanup.
- Pages scanned on their side or upside down are put upright before recognition
  (#669). An orientation classifier proposes the turn and the page's own text
  lines have to confirm it; in doubt the page stays as it is, and pages that are
  not turned give the same result as before. Text positions and the page size
  come back in the coordinates of the page as given, so the contract and the
  hosts do not change. A host that sorts lines by their position itself breaks
  the reading order of a turned page. A turned page takes about twice as long,
  on the CPU two to three times; the other pages take about 0.06 seconds more.
  The classifier runs on the CPU for every device choice.
- PaddleOCR and PaddleX move from 3.7.0 and 3.7.1 to 3.8.0 (#656). The models
  stay the same, and so do the recognized text, positions, confidence and reading
  order.
- The OCR worker archive changes, so an update from 0.15.0 downloads it again.
  Text recognition gains the orientation classifier (6.8 MB, Apache-2.0), and
  the OCR profile becomes `ocr-24d99d5eac046099`. The detector, the recognizer
  and the vertical reader's files stay the same.
- The two columns of a page are read one after the other when one of them holds
  a table (#665). Before, their lines could alternate. On 12 synthetic pages the
  character error rate falls from 47.7 % to 1.6 %, on the CPU and on a dedicated
  GPU. The reading order of 189 real pages with tables or exam questions stays
  the same.

### Printed lines without writing

- **Contract:** the pages of the OCR projection have a new list,
  `unwrittenLines` (#678): the printed horizontal lines beside text with nothing
  written on them. An application gets the two ends of each line on the page as
  given and, in `textPosition`, the text box and the character it stands before,
  or null when no text is on its row. The recognized text, the boxes, their order
  and the confidence are the same as without the list.
- The runtime does not say what a line is for. A blank to fill in, the line of a
  form field, the rule above a footnote and some rules of tables and charts look
  alike. An application decides from its own content which of them it uses, and
  one that uses none sees no difference. An empty list does not say that a page
  has no lines: vertical text, light text on a dark ground, letters under 12
  pixels, and dotted and dashed lines are not judged.
- New types: `OcrUnwrittenLine` and `OcrTextPosition` in both clients. `offset`
  counts Unicode code points; a JavaScript string counts UTF-16 units.
- The contract-set digest changes, and the capture document schema stays
  `8018a3f168269b233116fd3d754245e1f616ae77fe3e982d61404e84e32204e3`. A 0.15
  client refuses the new contract set, as with every minor release, so the runtime
  and every application move together. Projections stored without the list still
  read.
- A page takes about 0.02 seconds more, a scan of 35 million pixels up to 0.2.
  The OCR profile and the models do not change with it. The OCR worker archive,
  which contains the contract types, does.

### Audio engines

- The speech recognition and speaker diarization engines no longer contain the
  published contract (#681). A release that changes only the contract leaves
  their content the same, so an installed engine is kept instead of downloaded
  again. The transcripts, the provenance, the warnings and the failure codes do
  not change. An update from 0.15.0 downloads both worker archives once more,
  because this change is in them.

### Python client

- One `CaptureRuntimeClient` can be shared by several threads (#653). Threads
  that need the contract discovery at the same time wait for one discovery and
  share its result or its failure. Before, one call failed with "contract
  discovery re-entered", or sent its request before the contract was checked.
  A custom transport that calls a `/v2/` method of the client from inside a
  discovery request now gets the `re-entered` error too.
- The client supports Python 3.15 (#658): the package accepts Python 3.12 up to
  3.15, and its tests also run on 3.15. The runtime itself stays on 3.13.

### Release resolver action

- The shared action `resolve-capture-release` sets up Node.js 26.15.1 instead of
  24 (#660), also for the later steps of the job that uses it. The npm packages
  state no Node.js range, before and after.

## 0.15.0

A minor release that changes the contract: an application update reuses
installed engines whose content did not change instead of downloading them
again (#579), TEA-ASR 1.1 becomes the optional unit
`speech-recognition-high-accuracy` so a GPU computer can transcribe with the
smaller `speech-recognition` pack alone (#274), and a speech recognition worker
that runs out of memory now fails with its own retryable failure code (#515).
The runtime and every host upgrade together.

The contract set moves from
`a60c281c787818dd392c828b14f056c32f29b16a9ebd976a0771a79fd55e8237` to
`f4ce668ec67c594fd1bf8575d06344f1fbca34ca95e6f60b9fec8d1eafe0b536`. The capture
document schema moves from
`2af7b836b8f55415188e58618454492919ffb9c54bef4c263210b05dde49cb55` to
`8018a3f168269b233116fd3d754245e1f616ae77fe3e982d61404e84e32204e3`.
`schemaVersion` stays `"2"` and `runtimeApiVersion` stays `"2.0"`.

The text recognition sources are pinned to the snapshot for
`capture-runtime-model-sources-v0.15.0` (OCR profile `ocr-b9d0d036f63a6582`).
The profile and the provenance record no longer carry the release version, so
from this snapshot on a version bump leaves the OCR model files unchanged and
needs no new snapshot. The external model pins and the private speech
fixture's frozen transcript (`tea-asr-1.1` / `cuda`, now through
`speech-recognition-high-accuracy`) are unchanged.

### Breaking for clients and hosts: moving from 0.14.1

- New requirement id `speech-recognition-high-accuracy` in
  `CaptureRequirementId` and `InstallableRequirementId`, `installKind`
  (`"install" | "update" | "reuse"`) on requirements and installations, and the
  failure code `speech_recognition_memory_exhausted`. Hosts that list
  requirement ids or failure codes exhaustively add them.
- The `cuda` `speech-recognition` pack no longer contains TEA-ASR 1.1. A host
  that sets `CAPTURE_SPEECH_RECOGNITION_MODEL=tea-asr-1.1` installs
  `speech-recognition-high-accuracy` first, or its captures fail with
  `requirement_unavailable`.
- The runtime minor is 15. The Web Component and both 0.15.0 clients require
  the same runtime major and minor at the readiness handshake (see
  "Compatibility policy"), so they refuse a 0.14.x runtime, and a 0.14.x Web
  Component or Python client refuses a 0.15.0 runtime. The Python client no
  longer requires the exact release version: a later 0.15 patch runtime is
  accepted.
- The contract-set and capture-document digests move as above.

### Added

- Optional `speech-recognition-high-accuracy` unit (TEA-ASR 1.1, about 4.09 GB,
  GPU / `cuda` content only; `unavailable` on `cpu` content). Computers with an
  earlier `cuda` `speech-recognition` installation that already holds TEA-ASR 1.1
  adopt the model files into `speech-recognition-high-accuracy` at startup (or
  before a `speech-recognition` update) via a `reuse` installation without
  re-downloading.
- `RuntimeInstallKind` (`"install" | "update" | "reuse"`) on
  `RuntimeRequirement.installKind` and `RuntimeInstallation.installKind`, and
  automatic reuse of identical installed engines after an application update
  (#579): when a requirement's content identity (`contentSha256`) matches the
  installed delivery, the runtime re-hashes installed files in the background at
  startup without re-downloading, and marks it ready once verified. A reuse
  never downloads: if a file differs it fails and the requirement becomes an
  `update` with its download size, so a `reuse` never carries `downloadBytes`.
  Reusing installed engines requires 0.15.0 clients (hosts must be on the same
  minor).
- The Workbench shows these kinds on the Engines settings page, the engine cards
  and the text and speech recognition pages (#579). An `update` reads 有新版本 /
  Update available, with 有新版本，需下載約 {size} / A new version is available;
  about {size} to download, and the button 更新 / Update. A `reuse` check reads
  正在確認引擎 / Checking the engine with its progress, offers no install or
  cancel, and is not shown as an error; if it fails, the engine is offered as an
  `update`. The first-use install card lists only engines that were never
  installed. An `install` keeps the earlier wording.
- The Workbench offers `speech-recognition-high-accuracy` on the speech page
  once speech recognition is installed, like speaker identification: its
  purpose and 安裝高準確度語音辨識（約 {size}） / Install high-accuracy speech
  recognition (~{size}), then its progress; a `reuse` reads 正在確認引擎 with
  progress and no button, an `update` offers 更新高準確度語音辨識 / Update
  high-accuracy speech recognition with its download (#274). Recordings never
  wait for it, and it is not offered where the runtime lists it `unavailable`
  (`cpu` content). The Engines settings page lists it after speech-to-text and
  says why it is unavailable on the `cpu` content, or why an earlier copy there
  is installed but not used (it stays removable). Guides and messages no longer
  name TEA-ASR 1.1 as the speech pack's model.

### Fixed

- The runtime diagnostic log now records `osErrorNumber` for an operating
  system error raised by a Rust library, such as safetensors failing to open a
  model file. Such an error has neither `winerror` nor `errno`; the number
  now comes from the `(os error N)` suffix of its message, and nothing else of
  the message is read.
- Both clients now check the runtime version in the handshake and in OCR
  results by the compatibility policy (same major, and same minor while 0.x),
  where the Python client required the exact release version and the TypeScript
  client did not check it in the handshake.
- The speech recognition worker for recordings with speaker identification
  now holds one model at a time: it releases the recognizer before it loads
  the aligner. On Windows the GPU memory a worker holds also counts against
  its commit charge, so its peak drops from about 9.5 to 7.8 GiB with
  `tea-asr-1.1` on CUDA, and a commit limit that stopped the aligner's load
  with Windows error 1455 is no longer reached. Text, segment and word times
  are unchanged; on the `cpu` content the peak drops from about 10.2 to
  6.9 GiB. Recordings without speaker identification keep both models
  for the next window, as before.
- The speech recognition worker for recordings without speaker
  identification still keeps both models for the next window, but releases
  the other model before a load when the system's free commit (commit limit
  less commit total) is below what that model needs: 2.5 GiB for the aligner,
  4.5 GiB for the recognizer.
  With ample memory, residency and timing do not change. The free commit is
  read on Windows only, where a worker's GPU memory counts against its commit.

### Changed

- **Contract:** breaking change — new requirement id
  `speech-recognition-high-accuracy` in `CaptureRequirementId` and
  `InstallableRequirementId` (contract set
  `f4ce668ec67c594fd1bf8575d06344f1fbca34ca95e6f60b9fec8d1eafe0b536`,
  CaptureDocument schema
  `8018a3f168269b233116fd3d754245e1f616ae77fe3e982d61404e84e32204e3`).
- The `cuda` `speech-recognition` pack now ships the worker,
  `tea-asr-1.1-mini`, and the aligner (about 6.4 GB download instead of
  10.5 GB; with `speech-recognition-high-accuracy` the total is unchanged).
  `CAPTURE_SPEECH_RECOGNITION_MODEL=auto` now runs `tea-asr-1.1-mini` unless
  `speech-recognition-high-accuracy` is installed; explicit `tea-asr-1.1`
  without the unit fails the capture with `requirement_unavailable`.
- **Contract:** a capture whose speech recognition worker ran out of memory
  now fails with the new failure code `speech_recognition_memory_exhausted`
  (`retryable: true`), with or without speaker identification, instead of
  `speech_recognition_worker_failed` (not retryable) or `session_failed`
  (retryable). It covers Windows errors 1455 (commit limit reached), 8 and 14,
  also when only a Rust library's `(os error N)` message carries the number,
  `ENOMEM`, `MemoryError`, and a GPU out of memory when the CPU fallback is
  turned off; a required GPU still reports `speech_recognition_gpu_unavailable`.
  Other worker failures keep their codes. The Workbench advises closing other
  programs and starting again.
- Engine worker code no longer contains the release version, so the speech
  and diarization worker archives keep the same SHA-256 in the next release
  when they did not change (step 2 of reusing installed engines after an
  update, #579; step 1, the real download size, shipped in 0.14.1). The
  runtime now sends its version to the OCR worker, and the OCR profile's
  `releaseVersion` is no longer compared with the runtime version. The
  model-source snapshot of this release drops that field, so from the next
  release on the OCR worker archive and model files also stay the same when
  they did not change.

## 0.14.1

A patch release: recordings without speaker identification no longer lose or
repeat text where two recognition windows meet, text recognition no longer
fills an 8 GB GPU on large pages and keeps the native cause of a GPU failure,
and the size shown before an engine is installed is what will really be
downloaded.

The contract set (`a60c281c…`) and capture document schema (`2af7b836…`) are
unchanged from 0.14.0. The text recognition sources are pinned to the snapshot
for `capture-runtime-model-sources-v0.14.1` (OCR profile `ocr-5a69a44d2938296c`,
since the profile carries the release version). The external model pins and
the private speech fixture are unchanged.

### Consumers

- Pin the runtime, the Web Component (`@gx-capture/capture-workbench-ui`),
  `@gx-capture/capture-runtime-client`, Python's `capture-runtime-client` and
  `capture-sidecar-launcher` to 0.14.1 wherever used. The Web Component
  defaults to matching the runtime's major and minor, and its required minor
  stays 14. The Python SDK checks the exact runtime version. No decoder,
  request or digest of the contract set changes.
- `downloadBytes` of an engine that is not installed can now be absent when
  the shared download cache on the computer already holds every file (see
  below); the contract has always allowed it to be absent.

### Speech recognition

- For recordings transcribed without speaker identification, 120-second windows
  now join at matching words; the later window may time a word up to 35
  seconds earlier or 5 seconds later than the earlier window. They fall back to
  a word-level midpoint cut when both windows hear speech without a match
  (#575). This reduces omissions and repetition when the windows group the same
  speech into different sentences. When only one window recognizes text in the
  overlap, the join keeps that text. A join can still omit words heard only by
  the window whose text was cut. Re-transcribing a recording longer than two
  minutes can produce different text. Recordings with speaker identification
  are recognized as a whole and are unchanged.

### Text recognition

- The text detector's input limit follows the selected device (#592): 2560 px
  on the CPU and on dedicated GPUs with at least 7 GiB of dedicated memory,
  2048 px on every other DirectML adapter, integrated ones and those whose
  memory is unknown included. The library default of 4000 px filled an 8 GB GPU
  and could remove the device (`887A0006`). On 90 synthetic screenshots whose
  long side exceeds 2560 px, the page character error rate moved from 0.3616
  to 0.3619 and detection F1 from 0.771 to 0.755; the text of real screenshots
  is unchanged.
- An OCR worker releases the pipeline it kept from an earlier run before it
  builds another, so two pipelines no longer hold GPU memory at once. On an
  8 GB GPU a large page could come back with no text and no error (#592).
- When ONNX Runtime's failure message cannot be decoded on a system with a
  non-UTF-8 code page, the failure keeps the native error text (for example
  `887A0006`) instead of only the decode failure (#592).

### Engine installation

- The size shown before an engine is installed counts only what will be
  downloaded. Files the shared download cache on this computer already holds
  are left out, and when it holds all of them `downloadBytes` is absent (#587).
  During an installation, bytes restored from the cache never count as
  downloaded. Without byte counts the Workbench says 正在安裝 / Installing with
  the overall percentage, and an installable engine without a size says
  已在這台電腦上，不需下載 / Already on this computer, no download needed. What
  makes an engine count as installed does not change.

### For maintainers

- `pnpm run release-blockers:check -- --issue <n>` stops a release on an open
  blocker of the tracking issue and on issues of one shared core left outside
  its epic (#586).
- The model source lock's approval names the role `release-owner`, and the
  validator refuses anything else (#591).
- Two manual package checks are retired (`runtime-web-component-e2e` and the
  local and online package PDF OCR end-to-end checks); their unique checks
  moved to `smoke-real-media` (page coverage of a multi-page PDF), an
  integration test of a download after a `416` answer and
  `local-release-consumer-smoke` (the packaged runtime's contract digest)
  (#588, #602).
- A pre-commit hook runs, on staged files only, the lint checks CI enforces.
  Workflow tests assert the parsed workflow instead of its text, and
  `pnpm run text-only-tests:report` lists tests that match repository text
  (#603).
- `scripts/speech_completeness.py` measures both speech recognition paths on
  long recordings for the comparison with the last release (#575).

## 0.14.0

A minor release that changes the contract: captures no longer carry located
recognition issues. Speech recognition misses fewer turns in recordings with
long digital silence and less of a person far from the microphone, and audio is
decoded with a PyAV release that is not withdrawn. The runtime and every host
upgrade together.

The contract set moves from
`54733819653c89963b9e4041ba7cb7b8fb9f08b930af8303a95a963808aa5fe6` to
`a60c281c787818dd392c828b14f056c32f29b16a9ebd976a0771a79fd55e8237`. The capture
document schema moves from
`86ce56148ed6d1461595c8fbea7b5d131d1a2037f75579e4d874ee5bad3279b2` to
`2af7b836b8f55415188e58618454492919ffb9c54bef4c263210b05dde49cb55`.
`schemaVersion` stays `"2"` and `runtimeApiVersion` stays `"2.0"`.

The text recognition sources are pinned to the snapshot for
`capture-runtime-model-sources-v0.14.0` (OCR profile `ocr-a27ff01a56aa9a5b`,
since the profile carries the release version). The external model pins are
unchanged. The expected transcript hash of the private speech fixture is
renewed, because quiet speech is raised before recognition.

### Breaking for clients and hosts: moving from 0.13.0

- `recognitionIssues` is gone from `RawCapture` and `CaptureDocument`, and
  `RecognitionIssue` and `RecognitionIssueCode` from both SDKs. Hosts that
  submit structured documents no longer copy the list. The text and the number
  of the `warnings` summary stay as they were. The Workbench still opens
  recordings saved with the field (#568).
- The runtime minor is 14. The Web Component requires the same runtime major
  and minor at the readiness handshake, and the Python client requires a
  runtime of exactly its own version, so a 0.13.x client refuses a 0.14.0
  runtime and the 0.14.0 clients refuse a 0.13.x runtime.
- The contract-set and capture-document digests move as above.

### Speech recognition

Transcribing an earlier recording again can give different text. There is no
new option and no new warning. Both steps were judged on `tea-asr-1.1`, the
model a machine with a suitable NVIDIA GPU uses, and apply to both models.

- Digital pauses longer than half a second are shortened to half a second for
  recognition (#570). Timestamps and progress refer to the original recording.
  Pauses with room noise stay unchanged. A recording that is digital silence
  throughout completes without loading a model.
- Quiet speech is raised before recognition (#529). In eight synthetic
  two-speaker dialogues whose second voice is 20 dB quieter, the character
  error rate of `tea-asr-1.1` falls from 11.25 % to 4.96 %.
- Both steps together, `tea-asr-1.1`: 13 synthetic dialogues with pauses of 2 s
  keep 97.4 % of their characters instead of 92.4 % and miss none of 149 turns
  instead of 7. In two published listening exams 3 of 466 script lines are
  missing instead of 8; the mean recall of the lines stays about the same
  (0.866 and 0.873).
- What got worse: `tea-asr-1.1-mini` makes more errors when both voices are
  equally loud (character error rate 7.50 % to 9.01 % on the 13 dialogues, 18
  missing turns instead of 13). With `tea-asr-1.1` the first 25 minutes of one
  exam lost two lines (mean recall 0.915 to 0.895).

### Workbench

- Before adding Chinese recordings, a person can enter up to 20 terms the
  recordings may contain, one per line. They are stored with each recording
  added afterwards and sent as `expectedTerms`.
- Where a CUDA GPU is present and the installed speech content can use it, a
  person can require the GPU for the recordings added next
  (`requireSpeechRecognitionGpu`, off by default). When the GPU cannot be used,
  the recording fails and the queue, History and the result page say what to do.
  Start again keeps the choices stored with the recording.
- When the answer to the start of a capture is lost, the Workbench deletes the
  capture the runtime may have started by its request ID, then its ingestion.
- A long failure text wraps inside the queue and History tables instead of
  pushing the buttons out of view. In a window narrower than 768 px, History
  leaves out the length and the date.

### Dependencies

- Capture Runtime and its recording workers use PyAV 18.1.1. Its authors
  withdrew 18.1.0, which 0.13.0 ships, because of memory corruption when
  decoding audio with custom channel layouts. Decoded audio is unchanged.

### Consumers

- Cert Prep and LAW pin the runtime, the Web Component
  (`@gx-capture/capture-workbench-ui`), `@gx-capture/capture-runtime-client`,
  Python's `capture-runtime-client` and `capture-sidecar-launcher` to 0.14.0
  wherever used, and update both digests and their copies of
  `capture-document-v2.schema.json`. Neither uses the removed field.

### For maintainers

- A pull request that changes only documents runs the checks that read
  documents.
- Opt-in speech benchmarks trace at which step a turn is lost (#570) and
  compare ways of adjusting the level (#529). They are not run by CI.

## 0.13.0

A minor release that changes the contract. A host may require GPU speech
recognition for a single recording, and may find or delete a capture by the
request id it was started with after the original ingestion is gone. Chinese
recordings may also carry expected terms, and a capture reports located
recognition issues. The runtime and every host upgrade together.

The text recognition sources are pinned to the snapshot for
`capture-runtime-model-sources-v0.13.0` (OCR profile `ocr-285eeb8bab4e0128`,
since the profile carries the release version). The external model pins and
private speech fixture are unchanged.

The contract set moves from
`dada065e622a6d261c8946a2e949359e31775627886b4df13583a029eb811010` to
`54733819653c89963b9e4041ba7cb7b8fb9f08b930af8303a95a963808aa5fe6`. The capture
document schema moves from
`4fe300bdcf7a70dc8dd77b3a74a634b07cbd26251b2947b39b02883cb76a662a` to
`86ce56148ed6d1461595c8fbea7b5d131d1a2037f75579e4d874ee5bad3279b2` because
`recognitionIssues` was added (#546). `schemaVersion` stays `"2"`. The GPU
requirement and the request-id operations do not change the document schema.
`runtimeApiVersion` stays `"2.0"`.

### Breaking for clients and hosts: moving from 0.12.0

- The contract-set and capture-document digests move as above. Once 0.13.0 is
  applied, the runtime minor is 13. The Web Component requires the same
  runtime major and minor at the readiness handshake, and the Python client
  requires a runtime of exactly its own version, so a 0.12.x client refuses a
  0.13.0 runtime and the 0.13.0 clients refuse a 0.12.x runtime.
- `StartCapture.requireSpeechRecognitionGpu` is a strict boolean, default
  `false`. Omitting it and sending `false` are the same request and keep the
  runtime's device preference and CPU fallback. `true` requires GPU speech
  recognition for that recording only, on both recognition paths and when
  speakers are identified. A valid start is still HTTP 202; an unmet
  requirement fails the operation. A non-recording source fails with
  `invalid_speech_recognition_gpu_requirement`. The `cpu` speech pack, no
  usable GPU, a hidden GPU, or a classified GPU failure fails with
  `speech_recognition_gpu_unavailable`. Both codes use stage `extraction` and
  are not retryable (#554).
- `GET` and `DELETE /v2/captures/by-client-request-id` take the original
  `clientRequestId` in `X-Idempotency-Key` (1–128 characters). Lookup returns
  the retained operation, including a terminal one, and does not extend
  retention. Delete has the same cancellation and cleanup as delete by
  capture id. A repeated start that differs only by a new ingestion of the
  same source is `409 capture_ingestion_mismatch`. Every other mismatch stays
  `409 idempotency_conflict` (#555).
- Hosts can supply `StartCapture.expectedTerms` for Chinese recordings. Send
  up to 20 distinct terms likely to occur in the recording, or omit the field
  to keep the existing recognition behavior. The runtime applies the terms
  with or without speaker identification and reports only the count in speech
  engine provenance (#544).
- `RawCapture` and `CaptureDocument` add `recognitionIssues` with recording
  ranges for generation limits and repetition stops. Hosts that submit
  structured documents must copy the list from the raw capture. Hosts can use
  each range to offer playback for review. Human-readable summaries remain in
  `warnings` (#546).

### Consumers

- Cert Prep and LAW pin the runtime, the Web Component
  (`@gx-capture/capture-workbench-ui`), `@gx-capture/capture-runtime-client`,
  Python's `capture-runtime-client` and `capture-sidecar-launcher` to 0.13.0
  wherever used, and update both digests. The Web Component's required
  runtime minor becomes 13. The Python SDK checks the exact runtime version.
- The Workbench sends no `requireSpeechRecognitionGpu` and adds no setting.
  A host that wants GPU speech recognition sets the field on that capture.
- A host that lost a start response retries with the same `clientRequestId`,
  upload and options. While the first ingestion still exists, the runtime
  returns the same capture. If that ingestion was deleted, the retry uploads
  a new ingestion of the same source and the runtime answers
  `409 capture_ingestion_mismatch`. The TypeScript and Python SDKs then look
  the capture up once, check its source (digest, size, file name, media type
  and kind) against this upload and the runtime's record of it, delete the
  refused ingestion, and return the original operation, including a terminal
  one. They do not delete the recovered capture or its ingestion, and they
  do not start another capture. Lookup failure, a pruned capture, or a
  different source is a recovery failure that still carries the 409.
  `idempotency_conflict`, authentication failures and aborts propagate
  unchanged. Between the 409 and the lookup a released request id can be
  reused; the source check is what rejects that other capture.
- On any other start failure the SDKs delete the ingestion only when this
  call created it and no capture can be using it: the failure came before
  the start was sent, or the runtime refused the start with a 4xx other than
  a conflict. They keep the ingestion after `idempotency_conflict`, a 5xx, a
  lost response, or an abort after the start was sent, and they never delete
  an ingestion the open returned from an earlier attempt with the same
  request id. Cleanup is one request without retries, and its failure does
  not replace the original error. The Python SDK does not follow an
  interrupt with that cleanup. The Workbench desktop's own HTTP client does
  not run the lookup: a start it cannot confirm leaves the ingestion, and
  any other start error deletes the ingestion this attempt created.

### Speech recognition on the GPU

`requireSpeechRecognitionGpu: true` overrides a disabled GPU preference and
forbids CPU fallback for that capture only. It does not change the runtime's
settings or any other capture. A warm worker that was allowed to fall back is
not reused for it. The `cuda` pack runs on CUDA and keeps the configured
model, and reports `device` `cuda`. The `cpu` pack fails before a worker
starts. No usable GPU, a hidden GPU, or a classified GPU failure ends the
capture before CPU inference and without a CPU retry. On the `cpu` pack the GPU
check comes first, so an explicit `tea-asr-1.1` there also ends with
`speech_recognition_gpu_unavailable`; a missing installation keeps
`requirement_unavailable`. Speaker diarization in the
packaged product stays on CPU and is not governed by this field (#554).

### Finding a capture after its ingestion was deleted

Lookup and delete by client request id use `X-Idempotency-Key`. A missing or
malformed key is `422 validation_error`. An unknown, deleted or pruned
capture is `404 capture_not_found`. Retention stays
`CAPTURE_RETENTION_HOURS` (24 by default), enforced by pruning rather than
deletion at an exact time. Lookup does not renew `updated_at`. A terminal
capture stays until explicit deletion or pruning, including after its
ingestion is gone. Delete resolves the capture id once, before waiting for
the worker, so a request id released and reused during that wait is not the
capture that gets deleted (#555).

### A zero-length word keeps its speaker

With `identifySpeakers: true`, words whose start and end round to the same
millisecond take a speaker from the diarization turns or neighboring words.
This avoids splitting a transcript row around a word assigned to the same
speaker. Hosts consume the resulting rows through the existing contract.
Text, word times and the contract are unchanged (#550).

### Documentation

- Speech recognition's memory grows with the recording: waveform and model
  memory are not a fixed-size path. An out-of-memory worker still reports
  `speech_recognition_worker_failed` (not retryable) when speakers are
  identified and `session_failed` (retryable) when they are not, until an
  operating-system error code is observed (#515).
- The two-speaker measurement's figures predate the zero-length-word rule.
  The diarization domain doc states how those words take a speaker (#545,
  #550).

### For maintainers

- The installed capture lifecycle test's window helpers compile their C#
  types once per check run, before any input, and start Windows PowerShell
  with the runner's module settings, so a helper call no longer passes the
  60 s call timeout on the GitHub Windows runner. Each helper call records
  how long each phase took (#532).
- Opt-in speech benchmarks on synthetic Taiwanese Mandarin speech measure
  expected terms given to recognition as a prompt (#544), whether token
  probabilities point at recognition errors (#546), and where short turns
  are lost in two-speaker dialogue (#545). They are not run by CI.

## 0.12.0

A minor release that changes the contract. A capture whose source has no text
or no recognised speech completes with an empty result instead of failing, and
the host decides what that means. A failed capture's `error.retryable` now
states whether trying the same capture again can succeed.

The contract set (`dada065e…`) and capture document schema (`4fe300bd…`)
change from 0.11.1; the document's `schemaVersion` stays `"2"`. The text
recognition sources are pinned to the snapshot for
`capture-runtime-model-sources-v0.12.0` (OCR profile `ocr-6e625a2207839561`,
since the profile carries the release version). The external model pins and
private speech fixture are unchanged. Upgrade the runtime and its consumers
together.

### Breaking for clients and hosts: moving from 0.11.1

- The contract-set SHA-256 moves from
  `7802e8b85d45e687f2ad0ee9980f03e26b5a5ad43d9df079bfacc2ddbfa6780a` to
  `dada065e622a6d261c8946a2e949359e31775627886b4df13583a029eb811010`.
  The capture document schema SHA-256 moves from `7d2262f1…` to
  `4fe300bdcf7a70dc8dd77b3a74a634b07cbd26251b2947b39b02883cb76a662a`. The
  schema only accepts more documents than before, so documents stored earlier
  stay valid and `schemaVersion` stays `"2"`.
- Runtime minor 12. The Web Component requires the same runtime major and
  minor at the readiness handshake, and the Python client requires a runtime
  of exactly its own version, so 0.11.x clients refuse a 0.12.0 runtime and
  the 0.12.0 clients refuse a 0.11.x runtime. Tests that quote runtime minor
  11 move to 12.
- A capture without text or speech completes instead of failing (see
  "Captures without text complete" below). Where a host received
  `ocr_no_text` or `extraction_no_text`, it now receives a completed capture
  with empty text and zero segments.
- The failure codes `ocr_no_text`, `extraction_no_text` and
  `direct_model_retries_exhausted` are removed from the contract
  (`direct_model_retries_exhausted` has not been reported since 0.11.1;
  exhausted download retries report `installation_io_failed`). The worker
  stages `ocr-output-empty`, `speech-output-empty-window` and
  `speech-model-load-cpu-fallback-float32` are removed as well. Decoders and
  tests that list failure codes or worker stages drop them.
- A completed capture's `result` always contains a structured document. A
  document without blocks has `structuringEngine: null`, and a document with
  blocks requires a structuring engine: both clients refuse a
  `structuringEngine` without blocks and blocks without one.
- Capture and installation records that an earlier runtime stored with the
  removed failure codes read as `extraction_failed` and
  `installation_io_failed`, with their stored message and stage, and are not
  rewritten.

### Consumers

- Cert Prep and LAW Prep pin the runtime, the Web Component
  (`@gx-capture/capture-workbench-ui`), `@gx-capture/capture-runtime-client`,
  Python's `capture-runtime-client` and `capture-sidecar-launcher` to 0.12.0
  wherever used, and update both digests. The Web Component's required
  runtime minor is 12. The Python SDK checks the exact runtime version.
- Hosts decide how they treat a capture without text when they adopt 0.12.0.
  The runtime reports it as completed, with empty text and zero segments (for
  OCR, every page `empty`), never as a failure. A host that showed the removed
  failure codes as "nothing recognised", or refused such a source for its
  purpose, now makes that decision from the completed result.
- A host that structures documents itself (`host` mode) no longer receives
  `awaiting_structuring` for a capture without text, and its structuring
  provider is not called for it.
- A host that tries a failed capture again reads the corrected
  `error.retryable` (see "A capture failure says whether trying again can
  succeed" below).

### Captures without text complete

A successful OCR capture with only `empty` pages, a text extraction without
text, and a whole or progressive recording without recognised speech (with or
without speaker separation) complete with empty text and zero segments. Hosts
decide whether the content is useful. Empty captures skip structuring in every
mode and return a schema-v2 structured document with empty arrays and text,
and `structuringEngine: null`; `result` always contains a document. Documents
with blocks require a structuring engine. The failure codes `ocr_no_text`,
`extraction_no_text`, and `direct_model_retries_exhausted` are removed from
the contract; exhausted installation download retries report
`installation_io_failed`. Capture and installation records that earlier
runtimes stored with these codes read as `extraction_failed` and
`installation_io_failed`, with their stored message, and are not rewritten
(#521).

The Workbench shows 「沒有辨識到文字。」 for a document or image and
「沒有辨識到語音。」 for a recording that completed without text, and the
Desktop App's library stores such an OCR capture as completed with every page
`empty` (#521).

### A capture failure says whether trying again can succeed

A failed capture's `error.retryable` now means that the same capture, with the
same input and environment, may succeed when tried again. It was true whenever
the code that failed the capture did not say otherwise, so failures that the
same input always repeats asked hosts to try again. Every capture failure now
states the value, and the failure code registry records it for each code. The
contract's shape is unchanged; only these reported values change (#531):

- `true` → `false`: `extraction_failed`, `extraction_output_invalid`,
  `ingestion_source_unavailable` (a source that could not be opened),
  `worker_failed` (a recording longer than the audio limit),
  `ocr_page_failed`, `ocr_worker_failed`, `ocr_runtime_unavailable` (which
  also covers an OCR engine or compute plan that is not installed and ready),
  `progressive_decode_failed`, `progressive_decoder_init_failed`,
  `progressive_engine_resolution_failed`, `progressive_event_persist_failed`,
  `progressive_partial_invalid`, `progressive_session_failed`,
  `progressive_worker_event_invalid`, `progressive_worker_exit`,
  `progressive_worker_finish_failed`, `progressive_worker_frame_read_failed`,
  `progressive_worker_input_failed`, `progressive_worker_start_failed`,
  `session_credit_required`, `structuring_failed`, and
  `structuring_invalid_output` from runtime structuring.
- `requirement_unavailable` depends on its cause: `true` only when an engine
  check timed out; `true` → `false` for an engine that is not installed and
  ready and for an unavailable structuring provider; a speech model that is
  not installed stays `false`.
- Unchanged `true`: `capture_interrupted`, `ocr_worker_timeout`,
  `progressive_stall`, `session_backpressure`, `session_cancelled`, and
  `session_failed`. `speech_recognition_worker_failed` stays `false` and
  `session_failed` stays `true` until #515 decides them.

A failure a speech session worker reports, and a page failure in an OCR
projection that an installed OCR worker reports, carry the registered value
whichever worker build is installed. The runtime still never retries inside
itself.

### For maintainers

- The dev-server preview has the scenarios `empty-document` and
  `silent-recording` for a capture that completes without text (#521).
- The installed capture lifecycle test's key and drop window helpers write
  the phase they reached to stderr, a helper that times out names its last
  phase, and the test prints each helper call's duration. No timeout or
  behaviour changes (#534).
- The release procedure names the command that starts LAW Prep's Capture
  bump, since LAW's workflows no longer run on a schedule (#533).

## 0.11.1

A patch release that fixes PDFs with blank pages, downloads during a network
outage, requirements reads beside an installation, the overlap of a cancelled
capture's worker with the next capture's, the deletion of a running OCR
capture, and the runtime's diagnostic log.

The contract set (`7802e8b8…`) and capture document schema (`7d2262f1…`) are
unchanged from 0.11.0. The text recognition sources are pinned to the snapshot
for `capture-runtime-model-sources-v0.11.1` (OCR profile
`ocr-6ba17809b5992e46`, since the profile carries the release version). The
external model pins and private speech fixture are unchanged.

### Consumers

- Pin the runtime, the Web Component (`@gx-capture/capture-workbench-ui`),
  `@gx-capture/capture-runtime-client`, Python's `capture-runtime-client` and
  `capture-sidecar-launcher` to 0.11.1 wherever used. The Web Component
  defaults to matching the runtime's major and minor, and its required minor
  stays 11. The Python SDK checks the exact runtime version. No decoder,
  request or digest of the contract set changes.

### A PDF with blank pages is read

- An OCR capture with a page that has text after a blank one ended with
  `extraction_output_invalid`, because the dropped pages left gaps in the
  segment order. Only pages with text are numbered now, and only segments
  with times in recordings (#518).
- An OCR capture whose new OCR session read a blank page first ended with
  `ocr_worker_failed`, because the session's DirectML evidence was read before
  the recognition models had run. The evidence is now read after
  the first prediction that ran them; blank pages before it are held back and
  reported in order once it passed. A run with only blank pages still ends
  with `ocr_no_text` (#518).

### Captures, installation and requirements reads

- A capture started right after `POST /v2/captures/{capture_id}/cancel`
  replied ran beside the cancelled capture's worker for about 2.6 seconds
  (measured with OCR). A new capture now waits, before its engine work, until
  captures whose cancellation was requested have ended their work, for at most
  15 seconds. When the wait expires it starts anyway and the diagnostic log
  records `cancelled-capture-wait-expired`. The cancel reply stays immediate
  (#489).
- A short network outage failed an engine installation: a worker archive's
  download did not retry and reported `installation_unexpected`, and a model
  file's download gave up after about three seconds. Both now wait 1, 2, 4, 8,
  16 and 32 seconds while nothing new arrives and resume from the stored bytes.
  When the waits are used up the installation reports `installation_io_failed`.
  `direct_model_retries_exhausted` stays in the contract and is no longer
  reported (#494).
- A requirements read right after an engine version became active verified the
  whole engine inside the request (13.8 seconds measured for speech
  recognition). The verification record and the verified cache now exist
  before the version becomes active (#501).
- Each requirements read compares the installed engine's file snapshot with
  the verified one. For the 5,560-file speech engine that took a median of
  339 ms and now takes 88 ms. Records written before stay valid (#501).

### The diagnostic log records while the runtime serves

In 0.11.0 the runtime's diagnostic log
(`<app data>/logs/runtime-diagnostics.log`) received only the `runtime-start`
line: the server's logging setup closed the log's handler right after it was
attached. A worker failure or a capture's end left no line, so a failed
capture could not be traced afterwards. The log is now attached after the
server has configured logging, and records worker failures, capture ends and
expired waits for cancelled captures for as long as the runtime runs (#493).

### The diagnostic log names a worker's operating system error

When an engine worker fails with an `OSError`, its `worker-failure` line now
ends with `workerErrorType` (the error's built-in type, such as `OSError`) and
`osErrorNumber` (the operating system's error number: on Windows the Win32
error code when the error carries one, otherwise `errno`). A failure such as
Windows' "the paging file is too small" (1455) is then recorded instead of
inferred. The worker writes both values on stderr beside its response, and
the runtime keeps only an allowlisted type name and an integer, never the
error's message. Capture failures and the public contract are unchanged.
Workers built before this release write neither value, and their lines show
`none` for both (#493).

### Deleting a running OCR capture stops its worker

Deleting (or cancelling) an OCR capture in progress closed the worker's input,
which a warm worker takes as "finish this run, then exit": it went on
recognizing pages and was killed after 3 seconds, so `DELETE` answered after
about 3.2 seconds, and the killed worker left ONNX Runtime profile files
(`capture-runtime-ocr-*`) and the image of the page in progress (`ocr-*.png`)
in the temporary folder. An OCR worker of its own, used for large pages, was
killed at once and left the same files. The runtime now sends the cancel
before it closes the input. The worker finishes the page in progress
(loading its models included), removes its files and exits, and `DELETE` answers when it
has: 0.2 to 0.9 seconds after the first page, up to 2.5 seconds while the
models load (measured on a dedicated GPU). A worker that has not ended after 3
seconds is still killed.

Workers now also honour a cancel that arrives before their run has started: a
warm worker dropped one that came while it was still importing its engine, and
every worker could lose one that came together with the run's request. A
buffered speech or speaker identification worker that does not answer the
cancel now gets the same 3 seconds before it is killed, instead of 2. The
public contract and the worker protocol are unchanged.

Workers built before this release can still lose an early cancel; they are
killed after 3 seconds as before (#524).

### For maintainers

- Cert Prep's consumer gate, like LAW Prep's, is required only when the
  release's contract classification is not `no-impact`, and the gate ledger
  accepts zero gates for a `no-impact` release. The gate run is still
  dispatched, because the promotion requires its ledger (#520).
- `pnpm run code-complexity:check` measures function and file size and
  complexity with ESLint, Ruff and Clippy as a ratchet, and the pull-request
  `checks` job runs it. The capture route registration is split by route
  family; its routes and OpenAPI document are unchanged (#439).
- Every wait of the packaged real-engine journeys has its own deadline, and a
  deadline that passes leaves no timer, child process or server running
  (#496). Their checkpoint screenshots mask download sizes (#497).
- `capture-workbench-desktop:check-real-engine-devices` takes
  `--observe-runtime-data` for a runtime that another host or a test starts
  directly, and `observation.json` has `sampleCountsByWorker` (#513).
- The Stop hooks see every file of a new folder, both sides of a rename and
  paths with non-ASCII characters, spaces or quotes (PR #517).

## 0.11.0

Capture now calls OCR text recognition and uses `recording` for audio and
video captures. The runtime selects and reports its own structuring device.
Workbench shows live transcripts and treats captures as belonging to the app
run that started them. Installed engine verification survives restarts, and
full releases publish manifest v2.

The contract set (`7802e8b8…`) and capture document schema (`7d2262f1…`)
change from 0.10.0. The text recognition sources are pinned to the snapshot
for `capture-runtime-model-sources-v0.11.0` (OCR profile
`ocr-c3a409ecfd46b9ab`). The external model pins and private speech fixture
are unchanged. Upgrade the runtime and its consumers together.

### Breaking for clients and hosts: moving from 0.10.0

- The contract-set SHA-256 moves from
  `91ff5ff5cef6d68774cf036878843503f171044bf8c4a9f6a62e7fb418ce2380` to
  `7802e8b85d45e687f2ad0ee9980f03e26b5a5ad43d9df079bfacc2ddbfa6780a`.
  The capture document schema SHA-256 moves from `5452631c…` to
  `7d2262f13489df24eab83f8c3b5a5b5b7f5e8f7af0f521ac1b247ae86df9b493`.
- Capture kind `audio` → `recording`. Requirement ids `windowsml-ocr` →
  `text-recognition`, `ollama-runtime` → `structuring-runtime`, and
  `capture-ollama-model` → `structuring-model`. A requirement's `kind`
  is now its id. Fresh requests must use current values. General
  installation rejects `structuring-model`. Use
  `POST /v2/runtime/structuring-model-installations` for that model.
- Text recognition provenance `engine` changes with the requirement id.
  Its `device` changes from `windowsml-dml` to `directml` and its `model`
  from `pp-ocrv6-medium-windowsml` to `pp-ocrv6-medium`. The display name
  is now “Text recognition.” `OcrComputeMode` changes from `gpu-dml` to
  `gpu`, and `dml_provider_unavailable` becomes `gpu_provider_unavailable`.
- Rename `CAPTURE_WHISPER_PREFER_GPU` to `CAPTURE_SPEECH_PREFER_GPU` and
  `CAPTURE_WHISPER_ALLOW_CPU_FALLBACK` to
  `CAPTURE_SPEECH_RECOGNITION_ALLOW_CPU_FALLBACK`. Remove
  `CAPTURE_WINDOWSML_MODEL_DIR` and `CAPTURE_OLLAMA_PROFILE_ID`.
  Runtime startup rejects all four old variables.
- `GET /v2/streaming/health/ready` is removed. Use `GET /v2/health/ready`.
  The operation id changes from `v2.streaming.health.ready` to
  `v2.health.ready`. Read `RuntimeCapabilities` in `RuntimeReady.capabilities`
  and remove `RuntimeDiscovery.streaming`. Use `supportsProgressiveRecording`
  (Python `supports_progressive_recording`)
  in place of `supportsProgressiveAudio` (`supports_progressive_audio`).
  The `/v2/runtime/model-options` and `/v2/runtime/model-installations`
  routes move to `/v2/runtime/structuring-model-options` and
  `/v2/runtime/structuring-model-installations`, including installation
  status and cancellation under the new path.
- TypeScript SDK methods and Workbench client equivalents where applicable:
  `startStreamingCapture` → `startCapture`, `getStreamingCapture` →
  `getCapture`, `getStreamingPartial` → `getPartial`, `getStreamingRaw` →
  `getRaw`, `getStreamingResult` → `getResult`, `getStreamingEvents` →
  `captureEvents`, `cancelStreamingCapture` → `cancelCapture`, and
  `deleteStreamingCapture` → `deleteCapture`.
  `commitStreamingStructuredResult` → `commitStructure`,
  `reportStreamingStructuringFailure` → `reportStructuringFailure`,
  `getStreamingCapabilities` → `getReady`, `getModelInstallationStatus` →
  `getModelInstallation`, and `pullStructuringBatch` →
  `getStructuringBatch`. Replace `createCapture` with `startCapture`.
  `deleteIngestion` is available for ingestion cleanup.
- Python SDK: `start_streaming_capture` → `start_capture`,
  `get_streaming_capture` → `get_capture`, `get_streaming_result` →
  `get_result`, `cancel_streaming_capture` → `cancel_capture`,
  `commit_streaming_structure` → `commit_structure`,
  `report_streaming_failure` → `report_structuring_failure`,
  `delete_streaming_capture` → `delete_capture`, `delete_streaming_ingestion`
  → `delete_ingestion`, `get_model_installation_status` →
  `get_model_installation`, `pull_structuring_batch` →
  `get_structuring_batch`, and `get_streaming_capabilities` → `handshake`.
  Readiness now returns typed `capabilities` and `ocr_compute`.
  Model installation starts with `start_model_installation`, event
  iteration uses `capture_events`, and `upload_path` accepts
  `structuring_mode`.
- `structureStreamingCapture` and `structureCapture` are removed.
  The runtime still serves `POST /v2/captures/{capture_id}/structure`,
  returning `CaptureDocument`. The capture's `GET /result` returns the
  `CaptureResult` envelope.
- Contract types: `StreamingCaptureStatus` → `CaptureStatus`,
  `StreamingIngestionStatus` → `IngestionStatus`, `StreamingIngestionMode`
  → `IngestionMode`, `StreamingEventType` → `CaptureEventType`,
  `CaptureStreamingResult` → `CaptureResult`, `RuntimeStreamingCapabilities`
  → `RuntimeCapabilities`, and `CaptureFailure` / `CaptureFailureV2` →
  `OperationFailure`. The `RuntimeModelOption` and
  `RuntimeModelInstallation` families use the `StructuringModel` prefix.
  The problem registry names `ErrorDetails` in place of `ErrorDetailsV2`.
- Import `CaptureReview` and `CaptureReviewEdit` from the Workbench UI.
  For a Workbench client, replace `StartStreamingCaptureRequest` and
  `CreateCaptureRequest` with `StartCaptureRequest`,
  `CommitStreamingStructuredResultRequest` with
  `CommitStructuredResultRequest`, and
  `ReportStreamingStructuringFailureRequest` with
  `ReportStructuringFailureRequest`. Handle `capture_client_unavailable`
  in place of `streaming_client_unavailable`.
- Fields: `contractSha256` → `contractSetSha256`, OCR projection
  `pageCount` → `processedPageCount`, pull-session `rawSourceSha256` →
  `sourceSha256`, discovery index `schemaSha256` →
  `captureDocumentSchemaSha256`, model option `expectedBytes` →
  `downloadBytes`, and `suggestedUnits` → `suggestedRequirementIds`
  (Python `suggested_units` → `suggested_requirement_ids`).
  Remove `RuntimeReady.schemaSha256` and the discovery index's
  `catalogVersion`. Schema entries and the launcher manifest still use
  `schemaSha256`, and the engine catalogue still uses `catalogVersion`.
  Pass `expectedCaptureDocumentSchemaSha256` to the TypeScript client.
  Passing the old `expectedSchemaSha256` throws.
- To open a pull session, put the capture id in the route and send a
  nonblank `X-Idempotency-Key`. Remove body fields `captureId`,
  `clientRequestId` and `providerCapability.capability`. Supply
  `profileId` and keep the provider's actual model in its identity.
  OCR profile ids now use `ocr-<16 hex>` and structuring profiles use
  `qwen` in place of the `capture-workbench-qwen` prefix. A fresh
  pull-session request with a retired profile id gets 422
  `validation_error`.
- `kind` is required on `OpenIngestion`, `Ingestion`, `CaptureOperation`
  and `CaptureEvent`. Captures start at `extracting` or `waiting_input`.
  Remove capture status `created`, ingestion statuses `finalizing` and
  `expired`, and model option status `installed`. Handle an absent
  `PartialCapture.coveredUntilMs` for documents and for recordings whose
  coverage is unknown. `GET /ocr` on a recording is 409
  `ocr_unavailable`. A chunk whose `Content-Range` end is at or beyond
  the total gets 422 `invalid_chunk_headers` before the size check.
- Failure codes: `progressive_failed` → `extraction_failed`,
  `progressive_interrupted` → `capture_interrupted`,
  `progressive_output_invalid` → `extraction_output_invalid`,
  `progressive_no_text_at_sample` → `extraction_no_text` (non-retryable,
  stage `extraction`), `streaming_source_unavailable` →
  `ingestion_source_unavailable`, and `installation_filesystem` →
  `installation_timeout` or `installation_io_failed`. A stored
  `installation_filesystem` job reads as `installation_failed`. The
  SDKs drop the `authentication_failed` alias, classify HTTP 401 as
  authentication, and classify HTTP 403 as authorization regardless of
  its body. Update structuring device checks as described below.
- Desktop IPC: `runtime_start_streaming_capture` →
  `runtime_start_recording_capture`. The `runtime_get_streaming_`
  commands for `capture`, `events`, `partial` and `result` become
  `runtime_get_capture`, `runtime_get_capture_events`,
  `runtime_get_partial` and `runtime_get_result`. Replace
  `runtime_delete_streaming_capture`, `runtime_cancel_streaming_capture`
  and `runtime_cancel_capture` with `runtime_delete_capture`. Remove
  `runtime_structure_streaming_capture` and `runtime_structure_capture`.
  Documents still use `runtime_create_capture` with page selection.
  The library rejects new `persisting` and `recovery_required` statuses
  and recovery fields. Earlier rows remain readable.
- Launcher crate: `OwnedRuntimeSession` → `OwnedSidecarSession`,
  `RuntimeTerminationProof` → `SidecarTerminationProof`,
  `RuntimeCleanupError` → `SidecarCleanupError`,
  `RuntimeCleanupErrorKind` → `SidecarCleanupErrorKind`,
  `reserve_loopback_port` → `pick_free_loopback_port`, and
  `reserve_distinct_loopback_port` → `pick_distinct_free_loopback_port`.
- Contract bundle schema files remove the version suffix before
  `.schema.json` from these stems:
  - `-v2` on `capture-event`, `capture-operation`, `error-body`,
    `error-envelope`, `finalize-ingestion`, `ingestion`,
    `ocr-compute-preflight`, `ocr-page-scope`, `open-ingestion`,
    `open-structuring-session`, `partial-capture`,
    `report-structuring-failure`, `runtime-artifact-descriptor`,
    `runtime-installation`, `runtime-installations`,
    `runtime-requirement`, `runtime-requirements`, `start-capture`,
    `start-runtime-installation`, `structuring-batch`,
    `structuring-provider-capability`, `structuring-semantic-block`,
    `structuring-session` and `submit-structuring-batch`.
  - `-v3` on `capture-ocr-projection`, `ocr-box`,
    `ocr-page-projection`, `ocr-point`, `ocr-provenance`,
    `ocr-provenance-resolved`, `ocr-provenance-unavailable` and `ocr-raster`.
  - Stems also change: `capture-failure-v2` → `operation-failure`,
    `capture-streaming-result` → `capture-result`, both forms of
    `runtime-streaming-capabilities` → `runtime-capabilities`, and
    `runtime-model-{option,options,installation,installations}-v2` →
    `structuring-model-{option,options,installation,installations}`.
    `start-runtime-model-installation-v2` becomes
    `start-structuring-model-installation`.
  The standalone release asset is still `capture-document-v2.schema.json`.
- Update release automation for manifest v2 and the candidate verification
  summary below. Replace the `smoke-real-engines` target in
  `capture-workbench-e2e` and the `chromium-real-engines` Playwright project
  with the split installation and execution checks below. Remove
  `CAPTURE_REAL_ENGINES_REUSE_INSTALLED`.

### Consumers

- Cert Prep and LAW Prep should pin the runtime, the Web Component
  (`@gx-capture/capture-workbench-ui`), `@gx-capture/capture-runtime-client`,
  Python's `capture-runtime-client` and `capture-sidecar-launcher` to 0.11.0
  wherever used. Update both digests. The Web Component defaults to matching
  the runtime's major and minor. The Python SDK checks the exact runtime
  version.
- Migrate fresh requests and decoders to the new contract. The runtime reads
  supported 0.10.x records through compatibility adapters without migrating
  them on read. The Desktop App displays and exports stored library results
  as recorded.

### Text recognition is named by what it does

- Runtime startup removes the retired `engines/windowsml-ocr` and
  `runtime-assets/windowsml-ocr` directories under the app-data lock
  without following links. Reinstall text recognition. Unchanged model
  downloads can be reused from the cache.
- Stored OCR evidence remains readable. The runtime translates
  `pageCount` and `contractSha256` together in historical OCR projections.
  A projection mixing old and new keys is rejected.

### Speech settings are named by what they control

- `CAPTURE_SPEECH_PREFER_GPU` controls speech recognition and speaker
  identification. Speech recognition CPU fallback is on by default and
  controlled separately from worker mirroring. Set
  `CAPTURE_SPEECH_RECOGNITION_ALLOW_CPU_FALLBACK=false` to disable it.
- The Desktop App forwards worker-mirror and local OCR model overrides only
  with the respective verification opt-in and a loopback mirror URL or an
  absolute model root.

### A recording is the capture kind for audio and video

- Stored capture and ingestion metadata and events with `audio` or a
  missing kind read as `recording`. A stored document partial with
  `coveredUntilMs` of zero reads without that field.
- Old structuring installation and selection records remain readable.
  Host-commit retries and installation replays verify the historical
  fingerprint before translating the record.

### One readiness document, and client methods named by the action

- Readiness advertises capture kinds, structuring modes, cancellation and
  raw diagnostics, upload and chunk limits, timing and progressive recording
  support. SDKs take their chunk limit from readiness and fetch the contract
  index and bundle separately. The heartbeat uses the advertised interval.
  TypeScript rejects empty `structuringModes` or `maxChunkBytes` over 4 MiB.
- The Web Component forwards `pdfPageNumbers` only for PDF captures.
  Desktop IPC's `runtime_get_result` returns the terminal result envelope.

### What a failed capture and `/structure` report

- Discovery separates HTTP `problems` from job `failureCodes`, which both
  SDKs require. Host-reported structuring failure codes are kept as
  submitted, including codes that the runtime has retired.
- Caller-driven `POST /v2/captures/{capture_id}/structure` returns
  503 `requirement_unavailable` for a missing or unavailable provider.
  Invalid output or mismatched provider provenance gets 422
  `structuring_invalid_output` with a fixed message. Failed or abandoned
  requests release the capture back to `awaiting_structuring` for retry.
  An explicit capture cancel ends it as `cancelled` and the structure
  request can return 409 `invalid_capture_state`.
- Worker failures report `speech_recognition_worker_failed` or
  `speaker_identification_worker_failed` at stage `extraction`, with
  `retryable: false`. Engine-resolution timeouts report
  `requirement_unavailable`. An unconfigured extractor reports
  `extraction_runtime_unavailable` with `retryable: false`.
- Model installation retries are for transient failures. An invalid option,
  profile digest, or model digest or size is a permanent failure. Uninstall
  reports 409 `requirement_in_use` for active captures or installations,
  a busy install lock or a Windows file sharing or lock violation. Other
  uninstall execution failures report 500 `uninstall_failed`. Disabled
  structuring model management reports `requirement_disabled`.
- The runtime writes `<app_data_dir>/logs/runtime-diagnostics.log` in UTF-8,
  rotating at 1 MiB with three backups. It records runtime start, worker
  failures (requirement, code, failure class, exit code, cause type, worker
  stages and elapsed milliseconds) and each capture's terminal outcome.
  It never includes tokens, ids, file names, paths or content. Hosts that
  discard runtime stderr can read this file.

### Structuring runs on the device the runtime selects

- On Windows, the runtime-owned Ollama selects a dedicated GPU by dedicated
  memory, with NVIDIA then AMD preferred for ties. It uses CUDA for NVIDIA
  and pins the GPU by UUID when identified, ROCm for AMD, Vulkan for other
  dedicated or integrated-only GPUs, and CPU when no physical GPU is
  present. Incomplete inventories, unknown adapters without a confirmed
  dedicated GPU and non-Windows hosts leave selection to Ollama.
- A verified first-batch mismatch can trigger one restart and batch replay.
  Check `CaptureEngine.device` for the observed `cuda`, `rocm`, `vulkan` or
  `cpu` backend, and `deviceName` for the observed GPU description when
  available. Unknown observations and external Ollama leave device
  provenance unset. Older documents with `local` or `remote` remain readable.
- Batches use the session's configured context length (8192 by default),
  including batches for host providers. Output budgets remain adaptive.
  A historical model selection is accepted only if its option, base model
  and profile digest match. Previously accepted batches replay with their
  original digest.

### Installed engines keep their verification, and installation stays answerable

- The runtime reuses `verified-files.json` across restarts if its binding
  to the active engine or model and the installed file snapshot match.
  Missing, unreadable or stale records trigger full verification.
- Installation's blocking file operations no longer hold up status reads.
  The desktop transport reports a socket read timeout as “Capture Runtime
  sent no data for 60 seconds.” A stalled body read can trigger it as well.
- Live installation progress stays current while periodic progress writes
  occur at most once a second per job. A runtime shutdown leaves unfinished
  installations to be recovered as `runtime_restarted`.
- Workbench keeps the last installation progress visible and retries failed
  polls after 1, 2, 4 and then 8 seconds. On 404, it checks the requirements
  installation list for a current job or refreshes model options, depending
  on the job type. Confirmed cancellation stops that job's poll.
- On startup the runtime removes inactive versions of models-only units
  when it can do so safely.

### A capture belongs to the app run that started it

- Workbench starts one document or recording at a time, taking the oldest
  waiting item whose feature is ready. A previous run's unfinished row is
  shown as interrupted. Once the runtime is ready, Workbench requests
  cleanup of old capture links without waiting for a reply.
- In Workbench, Cancel aborts an in-flight upload or deletes its capture when
  an id is available. The row is saved as cancelled even if the runtime
  delete times out. Once the terminal write has been sent, Cancel is ignored.
- Success saves the result and clears the capture link in one library update.
  OCR success comes from its checkpoint and saves completed recognition
  evidence once. Failed or cancelled attempts save no partial result or OCR
  evidence from that attempt.
- Failed, cancelled or interrupted rows without raw text offer Start again.
  Workbench leaves failed attempts for the user to restart. To recapture a
  row with raw text, delete and reimport it. History can delete idle rows
  even if they still have a runtime link, without waiting for runtime cleanup.
  If a reload loses the capture id during upload, runtime retention handles
  the orphan (24 hours by default).
- While a recording runs, Workbench polls for live transcript updates.
  The desktop event read returns when the stream ends, after 250 ms of
  silence following a complete event, or at the 10-second request deadline.
- Runtime `POST /v2/captures/{capture_id}/cancel` requests a stop and can
  return while the worker is still running. Use
  `DELETE /v2/captures/{capture_id}` and wait for its response when the
  worker needs to release the device. Worker close clears speech window
  files, and runtime startup sweeps abandoned session directories without
  following links.

### Release manifest v2 and the checks an operator runs

- Full releases publish the desktop installer and
  `capture-release-manifest-v2.json` with `schemaVersion` `"2"` and
  `releaseAssets` in place of `runtimeAssets`. Readers accept manifest v1
  and v2 under their respective filenames and schema versions. An operator
  can supersede a v1 release with a v2 release.
- `candidate-verification-summary.json` replaces `release-ledger.json`.
  Candidate verification and consumer gates check its identity and digests
  against the candidate. The reader accepts legacy summaries for older
  versions.
- Run `capture-runtime:verify-release-model-candidate` for 0.11.0. This
  check is required when the model source lock, an engine worker, or model
  delivery differs from the last published release. Re-pinning text
  recognition sources triggers it for 0.11.0.
- Worker archives are reproducible from the same build inputs. Worker
  builds track their own inputs so unrelated runtime changes can reuse
  the same archive.
- `capture-workbench-e2e:smoke-real-engines-installation` starts with empty
  app data and verifies downloads, installation, cancellation, re-attach
  and restart. `capture-workbench-e2e:smoke-real-engines-execution` reuses
  app data from the same build and asks for a reinstall if the installed
  engines differ. It checks real captures and devices, editing, export,
  restart and deletion. Both check the installed speech pack. Execution
  also checks live and final transcripts when both a long recording and
  its oracle are configured.
- On Windows, `capture-workbench-desktop:check-real-engine-devices`
  checks the expected, reported and observed device. The manual
  `diagnostic-installed-deterministic-capture-lifecycle` target in that
  project checks reload, close during capture and native file drops on
  the installed QA app. It is optional for release.

### The sidecar launcher names the process it starts

Keep using `launch_sidecar` or `launch_sidecar_with_observer` with the renamed
types. The session still provides `spawn`, `terminate_and_prove` and
`terminate`. The port helpers report a currently free port. The process
that uses it must bind it.

## 0.10.0

A minor release. Speech recognition ships as two packs, so a computer without
an NVIDIA GPU installs a CPU pack of about 3.72 GB instead of the 10.5 GB CUDA
pack; a host can choose the speech recognition model apart from the device; the
runtime owns the built-in Ollama's port; a full release publishes 19 assets
instead of 28; and the sidecar launcher crate keeps only the launch path hosts
use, which removes part of its public API. The contract set (`91ff5ff5…`), the
capture document schema (`5452631c…`) and the models are unchanged from 0.9.0.
The Web Component and the Python client refuse a runtime of another minor, so
every consumer moves together with the runtime.

### Breaking for clients and hosts: moving from 0.9.0

- Runtime minor 10. The contract-set SHA-256 is unchanged
  (`91ff5ff5cef6d68774cf036878843503f171044bf8c4a9f6a62e7fb418ce2380`, as in
  0.9.0). The Web Component requires the same runtime major and minor at the
  readiness handshake (see "Compatibility policy"), and the Python client
  requires a runtime of exactly its own version. A 0.9.x Web Component or
  Python client therefore refuses a 0.10.0 runtime, and the 0.10.0 ones refuse
  a 0.9.x runtime. Bump the runtime and every Capture client together; the
  pinned contract-set hash stays. Tests that quote runtime minor 9 move to 10.
- `capture-sidecar-launcher` 0.10.0 removes the group lifecycle (R3) API; the
  removed and the unchanged items are listed under "Sidecar launcher keeps one
  launch path" below. A host that uses only `launch_sidecar`,
  `launch_sidecar_with_observer` and `OwnedRuntimeSession` (`spawn`,
  `terminate_and_prove`, `terminate`) builds unchanged. The runtime no longer
  reads `CAPTURE_RUN_STAGING_DIR`.
- Speech recognition pack: when it installs speech recognition, the runtime
  picks `cuda` if the NVIDIA driver is present and `cpu` otherwise;
  `CAPTURE_SPEECH_RECOGNITION_VARIANT` (`auto`, `cuda`, `cpu`) forces one. A
  host that sets `CAPTURE_SPEECH_RECOGNITION_MODEL=tea-asr-1.1` on machines
  without the driver also sets `CAPTURE_SPEECH_RECOGNITION_VARIANT=cuda`
  before installing, or its captures fail with `requirement_unavailable`. A
  host that reads the engine catalog itself must read the `contents` of
  `speech-recognition` (`requirement.contents[].artifacts`).
- Built-in Ollama: `CAPTURE_OLLAMA_HOST` is no longer read for the built-in
  provider, and the runtime sets the child's `OLLAMA_HOST` itself. A host can
  stop passing both; values it still passes are ignored. The external provider
  (`CAPTURE_OLLAMA_ENDPOINT`) is unchanged.
- Release assets: the nine per-asset `.sha256` files of the runtime assets,
  `runtime-size-report.json` and its `.sha256` are no longer published. Verify
  the executable and the schema against `capture-runtime-manifest.json`, and
  each worker archive, part and `*-files.json` against
  `capture-engine-catalog.json`. New assets:
  `capture-engine-speech-recognition-cpu-0.10.0-windows-x64.zip` and its
  `-files.json`.
- `CAPTURE_WHISPER_PRIMARY_MODEL` and `CAPTURE_WHISPER_FALLBACK_MODEL` are
  removed; they never reached the worker.

### Consumers

Cert Prep moves first, then LAW, each together with the runtime:

- Cert Prep: bump every Capture pin (`@gx-capture/capture-workbench-ui`,
  `@gx-capture/capture-runtime-client`, the Python client and
  `capture-sidecar-launcher`) to exactly 0.10.0; the pinned contract-set
  SHA-256 stays. Tests that quote runtime minor 9 move to 10. Cert Prep no
  longer reads the runtime assets' `.sha256` files
  (`WodenWang820118/cert-prep#133`).
- LAW: its catalog reader must walk `requirement.contents[].artifacts` before
  it moves to this release, or staging and `release-desktop` fail with
  "Invalid Capture engine requirement."; that change must be on LAW `main`
  before the release candidate's consumer gate. Then bump the Python client
  with `apps/law-prep-ai-service/src/app/capture_version.py`, the npm packages
  its web app uses, `capture-sidecar-launcher` where used, and their test
  samples (runtime minor).

### Speech recognition pack per machine

Speech recognition ships as two packs, so a computer without an NVIDIA GPU no
longer downloads the GPU runtime and the large model it cannot use (issue #154).

- The engine catalog offers `speech-recognition` as two contents. `cuda` is
  the 0.9.0 pack: the CUDA worker with TEA-ASR 1.1, TEA-ASR 1.1 mini and the
  aligner, about 10.5 GB. `cpu` is a CPU worker
  (`capture-engine-speech-recognition-cpu-<version>-windows-x64.zip`, one file
  of about 302 MiB) with mini and the aligner, about 3.72 GB.
- The runtime picks the pack when it installs: `cuda` when the NVIDIA driver is
  present (`%SystemRoot%\System32\nvcuda.dll`), `cpu` otherwise. The runtime
  setting `CAPTURE_SPEECH_RECOGNITION_VARIANT` (`auto`, `cuda`, `cpu`) forces
  one. The installed pack is kept until it is uninstalled.
- On the CPU pack, transcripts report model `tea-asr-1.1-mini` and device
  `cpu`. `CAPTURE_SPEECH_RECOGNITION_MODEL=tea-asr-1.1` on a CPU pack fails the
  capture with `requirement_unavailable` (stage `extraction`, not retryable)
  before a worker starts; the requirement stays `ready` and its `detail` says
  how to fix it.
- `GET /v2/runtime/requirements` reports the size of the pack this machine
  would download, and once installed, of the installed pack. Mini and aligner
  files already in the machine-wide engine cache are not downloaded again.
- The CPU worker archive and its `-files.json` are new release assets (see
  "Release assets"). The requirement id, the contract set and the capture
  document schema are unchanged.
- Hosts: LAW's catalog reader must read `contents` before it moves to this
  release, or staging fails with "Invalid Capture engine requirement." Cert Prep
  needs only the usual pin bump. A host that sets
  `CAPTURE_SPEECH_RECOGNITION_MODEL=tea-asr-1.1` on machines without the NVIDIA
  driver also sets `CAPTURE_SPEECH_RECOGNITION_VARIANT=cuda` before installing.
- After a version bump, speech recognition is reinstalled as usual; on a machine
  without the driver that reinstall downloads the CPU pack.

### Speech recognition model is chosen apart from the device

Speech recognition always ran TEA-ASR-1.1 on the GPU and TEA-ASR-1.1-mini on the
CPU, so mini could not use the GPU (issue #273).

- The runtime setting `CAPTURE_SPEECH_RECOGNITION_MODEL` is `auto` (the
  default: the installed pack's model, TEA-ASR-1.1 on the CUDA pack and
  TEA-ASR-1.1-mini on the CPU pack), `tea-asr-1.1` or `tea-asr-1.1-mini`. On the
  CUDA pack a chosen model runs on either device, also on the CPU retry after a
  CUDA failure. The CPU pack holds only mini.
- When CUDA is tried and when it falls back to the CPU are unchanged.
  Provenance reports the model and device that produced the result.
- `CAPTURE_WHISPER_PRIMARY_MODEL` and `CAPTURE_WHISPER_FALLBACK_MODEL` are
  removed: they were validated but never reached the worker.
- A runtime setting, not a capture option: the contract set is unchanged. The
  desktop app does not expose it yet.

### Speech device

- On the CUDA pack, TEA-ASR 1.1 runs on CUDA when a GPU is present and on CPU
  when it is not. A failed GPU attempt retries that same checkpoint on CPU; a run
  no longer switches to TEA-ASR 1.1 mini because the device is CPU. Mini on the
  CPU is the CPU pack, which a machine without the NVIDIA driver installs.

### The runtime owns the built-in Ollama's port

The desktop host reserved a loopback port, released it and passed it to the
runtime, so another local process could take the port before Ollama started and
receive extracted document text (issue #255).

- For the built-in provider the runtime picks an ephemeral `127.0.0.1` port at
  every start and, before any HTTP or CLI call, checks that the listener is the
  `ollama serve` child it started. A bind failure or a foreign listener stops
  the child and retries on a new port (five attempts), then the capture fails
  with `requirement_unavailable`.
- `CAPTURE_OLLAMA_HOST` is no longer read for the built-in provider, and the
  runtime sets the child's `OLLAMA_HOST` itself. A host that still passes
  either variable is not affected: the values are ignored. The external
  provider (`CAPTURE_OLLAMA_ENDPOINT`) is unchanged.
- The desktop launcher no longer reserves an Ollama port or passes
  `CAPTURE_OLLAMA_HOST` and `OLLAMA_HOST`.
- The contract set is unchanged.

### Release assets

- The per-asset `.sha256` files of the runtime assets and
  `runtime-size-report.json` (with its `.sha256`) are no longer release assets,
  so a full release publishes 19 assets instead of 0.9.0's 28. Hosts verify
  the executable against `capture-runtime-manifest.json` and the workers
  against the engine catalog. `capture-release-manifest-v1.json.sha256` and
  the `*-files.json` assets stay; there are four of them now (OCR, both speech
  recognition packs, diarization). The size report is the CI artifact
  `capture-size-report-<version>-<run>`.

### Sidecar launcher keeps one launch path (breaking for the launcher crate)

`capture-sidecar-launcher` drops its group lifecycle (R3), the launch journal,
run staging and restart reconciliation. No host used them. Desktop, Cert Prep
and LAW keep the launch path they use: a fresh loopback port and token per
attempt, every root in a kill-on-close Job object, and the runtime's startup
sweeps. The crate writes nothing to disk. This changes the crate's public API,
which is why the crate moves to a new minor version with this release.

- Removed functions and methods: `build_immutable_group_plan`,
  `OwnedRuntimeSession::prepare_group`, `OwnedRuntimeSession::activate_group`,
  `OwnedRuntimeSession::observe` and `OwnedRuntimeSession::close`.
- Removed types: `ActivationCancelHandle`, `ActivationCleanupObservation`,
  `BindingAttemptId`, `CleanupError`, `CleanupErrorKind`, `CleanupPhase`,
  `CloseReason`, `CompleteGroupBinding`, `CompleteGroupBindingReceiptV1`,
  `GroupLease`, `GroupLifecycleState`, `GroupObservation`, `GroupProof`,
  `GroupRootPlanInput`, `ImmutableGroupPlan`, `LaunchError`,
  `LaunchErrorKind`, `LaunchPhase`, `LifecycleError`, `LifecycleErrorKind`,
  `LifecyclePhase`, `PersistError`, `PrepareError`, `PreparedGroup`,
  `ReconcileRef`, `ReconcileRefSink`, `RootRefBinding`,
  `SemanticActivationCleanupState` and `VerifiedGroupBinding`.
- Unchanged: `launch_sidecar`, `launch_sidecar_with_observer`,
  `LaunchOptions`, `LaunchedSidecar`, `SidecarLaunchSpec`,
  `SidecarConnection`, `OwnedRuntimeSession` (`spawn`, `id`, `try_wait`,
  `monitor_root_exit`, `terminate_and_prove`, `terminate`),
  `OwnedSidecarProcess`, `RuntimeTerminationProof`, `RuntimeCleanupError`,
  `RuntimeCleanupErrorKind`, the manifest functions and types,
  `probe_ready_once`, `ProbeResult`, `ReadyHandshake`,
  `generate_bearer_token`, `reserve_loopback_port` and
  `reserve_distinct_loopback_port`.
- The runtime no longer reads `CAPTURE_RUN_STAGING_DIR`; only the removed
  group activation set it. Staging is always `app_data/jobs/staging`.

## 0.9.0

A minor release that is breaking for clients. Hosts can show how big an engine
download is and how much has arrived, uninstall an engine, and show page and
recording progress; interrupted engine downloads resume; the TypeScript client
reads raw captures again; and Japanese transcripts use Japanese kanji forms.
The contract set changes (`91ff5ff5…`), so a 0.9.0 runtime needs 0.9.0 clients
and every consumer moves with it. The capture document schema (`5452631c…`) and
the models are unchanged from 0.8.0. No Java SDK is published from this release
on.

### Breaking for clients

- Contract-set SHA-256
  `91ff5ff5cef6d68774cf036878843503f171044bf8c4a9f6a62e7fb418ce2380` (0.8.0:
  `664b2b32…`). Clients allowlist the contract set and require the same runtime
  minor, so 0.8.x clients refuse a 0.9.0 runtime at the readiness handshake.
- Both 0.8.x clients reject unknown response fields (the TypeScript client
  through its contract-set field lists, the Python client through
  `extra="forbid"`). Even with an override they would fail on fields this
  runtime sends: `RuntimeRequirementV2.downloadBytes`,
  `RuntimeInstallationV2.downloadBytes` and `downloadedBytes`, and
  `CaptureOperationV2.pagesTotal`, `pagesDone`, `durationMs` and
  `coveredUntilMs`. The 0.8.0 TypeScript client also rejects every raw capture
  (see below).
- The new fields are optional, so a host's own fakes and recorded samples stay
  valid. Nothing is removed or renamed.

### Consumers

Cert Prep moves first, then LAW, each together with the runtime:

- Cert Prep: bump every Capture pin (`@gx-capture/capture-workbench-ui`,
  `@gx-capture/capture-runtime-client`, the Python client and, where used,
  `capture-sidecar-launcher`) to exactly 0.9.0, and refresh the pinned
  contract-set SHA-256. Tests that quote runtime minor 8 move to 9. The Web
  Component now accepts any Angular 22 compiler and elements (`^22.0.0`)
  instead of exact 22.0.7, so pnpm reuses the host's. Optional: show download
  sizes and progress from `downloadBytes`/`downloadedBytes`, page and recording
  progress from `pagesDone`/`pagesTotal` and `durationMs`/`coveredUntilMs`, and
  offer `uninstallRequirement()`.
- LAW: bump the Python client with
  `apps/law-prep-ai-service/src/app/capture_version.py`, the npm packages its
  web app uses, and their test samples (contract-set hash, runtime minor).
  LAW's TypeScript path could not read raw captures on 0.8.0; on 0.9.0 it can.
  The new fields need no LAW change.

### Download size and downloaded bytes (contract change)

The runtime now says how big a download is and how much of it has arrived, so
hosts no longer hard-code sizes.

- `RuntimeRequirementV2.downloadBytes`: bytes a fresh install downloads (worker
  archive plus model files). Units whose install has no size the runtime knows
  (winget, manual, unavailable) omit it.
- `RuntimeInstallationV2.downloadBytes` and `downloadedBytes`: total and bytes
  so far, set together once the install starts downloading. `downloadedBytes`
  never exceeds `downloadBytes`; `progress` is unchanged.
- The contract set hash changes. The TypeScript client accepts and checks the
  two installation fields; clients older than this release reject them, so
  LAW and Cert move to it together with the runtime.

### Uninstall an engine (contract change)

Hosts can remove an installed engine to free disk space.

- `DELETE /v2/runtime/requirements/{requirementId}/installation` removes the
  engine's files and the cached downloads no other engine uses, then returns
  the `RuntimeRequirementV2`, now not installed. Uninstalling a requirement
  that is not installed returns it unchanged; no idempotency key is needed.
- Errors: `requirement_not_found` (404), `requirement_disabled` (422, a
  requirement this process delegates), `requirement_not_uninstallable` (422,
  anything the engine installer does not own, such as the Ollama model) and
  `requirement_in_use` (409, while its installation or any capture has not
  finished, or while its files are still open).
- The TypeScript client adds `uninstallRequirement(requirementId)` and the
  Python client `uninstall_requirement(requirement_id)`. The operation is
  additive, but the contract set hash changes and clients pin it, so LAW and
  Cert move to this release together with the runtime.

### Page and recording progress (contract change)

Hosts can show "page 9 of 12" for a document and "12:04 of 41:30" for a
recording without guessing from `progress`.

- `CaptureOperationV2.pagesTotal` and `pagesDone` (pdf and image captures):
  the pages to process (the selected PDF pages, 1 for an image) and the pages
  done, set together once the count is known, before the first page finishes.
  `pagesDone` never exceeds `pagesTotal` and equals it once extraction ends.
- `CaptureOperationV2.durationMs` and `coveredUntilMs` (audio captures): the
  recording's length from its container, and how far transcription has got
  (the value the partial and events already carry). A container that does not
  state its length leaves `durationMs` absent; a capture that identifies
  speakers transcribes in one pass and reports neither.
- `CaptureEventV2` gains `pagesDone`, `pagesTotal` and `durationMs`, set on the
  events that change them, so SSE consumers see them without polling.
- The values are stored with the operation and survive a runtime restart.
- The contract set hash changes. The TypeScript client accepts and checks the
  new fields on operations and events; clients older than this release reject
  them on operations, so LAW and Cert move to it together with the runtime.

### TypeScript client reads raw captures again

The TypeScript runtime client (`@gx-capture/capture-runtime-client`) rejected
fields the runtime sends in every raw capture: `diarizationEngine`, `speakers`,
`suggestedUnits` and `ocrPageScope` (null or empty when unused). `getRaw()`
failed with `unknown RawCapture field`, so the Web Component, Cert Prep and
LAW's TypeScript paths could not read a raw capture, with or without speaker
identification. The client now accepts them, and also `diarizationEngine`,
`speakers` and `suggestedUnits` in a capture document. A unit test now checks
that every response model the client decodes accepts all of its contract-set
fields, and the client's test target runs all its spec files (the
speaker wire-sample tests were never run). No contract change.

### Interrupted engine downloads resume

An engine download that is cancelled, loses its connection or stops with the
runtime keeps its partial file (`<file>.part`) and a record of the bytes it
holds (`<file>.part.json`). The next install continues each unfinished byte
range from its first missing byte, and skips published parts already verified,
instead of starting over; this matters for the ~3 GB speech worker. A server
that ignores the resume request makes that region restart cleanly. A checksum
or byte-count failure deletes the partial. Direct model files resume the same
way, with every redirect still checked. No contract change.

### Taiwan speech pack is optional and explains its models

Speech-to-text (TEA-ASR 1.1) and speaker identification (Nemotron 3 Diarization) form an
optional Taiwan speech pack. Capture Workbench lists both with a download button each, so users
add them when they want them; PDFs and images never wait for them. Before downloading, each
unit says what it does, which languages it suits (Taiwan Mandarin, including mixed
Mandarin–English), the hardware it uses, its download size and its license. The Web Component
shows the same guide when its host asks for a speech unit. The runtime now reports
`speech-recognition` as `optional`.

### Japanese transcripts use Japanese kanji forms

TEA-ASR learned Taiwan Mandarin, so when a capture names Japanese it still
writes many kanji in their old (Traditional) forms. Speech recognition now
converts them to their Japanese forms: 會議 becomes 会議, 天氣 becomes 天気.

- On the 45-minute JLPT N1 listening test, this changed 161 of 8,755
  characters (1.8%), and the share of the official script transcribed in order
  rose from 87.2% to 89.2%. No character of the official script was changed.
- The table (`capture_runtime/japanese_kanji`) maps 348 old forms. It comes
  from OpenCC's `JPShinjitaiCharacters.txt` (Apache License 2.0; its licence
  ships with the speech recognition engine), narrowed to pairs whose Japanese
  form is a jōyō kanji and whose old form is not, so a kanji standard Japanese
  writes never changes. `scripts/generate_japanese_kanji.py` rebuilds it from
  the pinned upstream files.
- Names written in old forms are converted too: 龍 becomes 竜, 澤 becomes 沢.
- Other languages, and captures that name none, are unchanged. The contract
  does not change.

### Java SDK no longer published

The Java SDK (`com.gx.capture:capture-runtime-client`) had no consumer, so it
is removed and no longer published. LAW's Java engine never calls Capture: its
OCR and ASR go through LAW's Python AI service and the Python client. Cert Prep
has no Java code.

- Releases publish npm (GitHub Packages), PyPI, and crates.io packages only.
  Versions through 0.8.0 stay on GitHub Packages Maven.
- The package candidate no longer carries Maven artifacts. The release
  candidate checks the contract set recorded in the package candidate manifest
  instead of the Java SDK manifest.
- Consumer gates no longer send `package_candidate_run_id`; LAW's gate dropped
  its Java SDK check.
- The contract set is unchanged: the Java SDK only projected it.

### Release resolver action for consumer bump workflows

The composite action `.github/actions/resolve-capture-release` finds the
release a consumer should pin next (`route-a`: newest unsuperseded runtime
release; `stable`: the release `stable.json` names), verifies its manifest
digest and signer-workflow attestation, and outputs the tag, manifest and
contract-set digests, contract classification and whether it differs from the
current pin. See the release runbook.

### Launcher restart guarantees (clarification)

The 0.4.2 launcher durability and verified staging release apply to explicit
live R3 use; restart reconciliation is not wired, and desktop, Cert Prep and
LAW still use legacy launch paths with native Windows Job containment
(`KILL_ON_JOB_CLOSE`).

## 0.8.0

A minor release: a host can name the language spoken in an audio capture, and
deleting a capture deletes its uploaded source. The contract set changes
(`664b2b32…`), so a 0.8.0 runtime needs 0.8.0 clients and every consumer moves
with it. The capture document schema and the models are unchanged from 0.7.2.

### Uploaded sources are deleted with their capture

Uploaded sources are host documents, often confidential, and the runtime now
keeps one only while a capture uses it:

- `DELETE /v2/captures/{id}` also deletes the capture's uploaded source
  (`jobs/streaming/ingestions/<id>/`) once no other capture refers to it. Before,
  the source stayed until its two-hour expiry, and expiry runs only at startup
  or on a request, so an idle runtime kept it longer. The first-party clients
  open one upload per capture, so cancelling and deleting a capture now removes
  the uploaded bytes at once.
- An unfinished capture with no activity for the retention period
  (`CAPTURE_RETENTION_HOURS`, default 24) is treated as abandoned and deleted
  with its source, like a finished one. Before, an OCR-only host-mode capture
  left in `awaiting_structuring`, or a capture interrupted by a runtime stop,
  kept its source forever. Running work records page checkpoints and other
  events, which keeps it fresh.
- The Python client adds `delete_streaming_ingestion()`, like the Java client's
  `deleteStreamingIngestion()`, for an upload that never got a capture.

### Spoken language of an audio capture

Speech recognition always told TEA-ASR the audio was Chinese, so other languages
were transcribed as if spoken in Chinese. A host can now name the language:

- `StartCaptureV2.spokenLanguage` is one of `zh`, `yue` (Cantonese), `en`, `ja`,
  `ko`, `fr`, `de`, `it`, `pt`, `ru` or `es`: the languages the forced aligner
  can time. Omit it to keep Chinese, the model's default. A capture of another
  kind that names one fails with `invalid_spoken_language`.
- On a 45-minute JLPT N1 listening test (RTX 4060), naming Japanese raised the
  share of the official script transcribed in order from 77.9% to 87.2%. The
  transcription took 311 s instead of 385 s.
- Japanese and Korean transcripts are aligned with the aligner's default word
  split, since the worker ships neither tokenizer package it would load for
  them (nagisa, soynlp).
- TEA-ASR still writes some kanji in Traditional forms in Japanese (學, 會, 畫),
  about 1.5% of the characters in that test.
- Hosts set it as `spokenLanguage` in the TypeScript client and the Workbench
  configuration (sent only with audio files), `CaptureUpload.spoken_language` in
  the Python client, and `CaptureUpload.spokenIn("ja")` in the Java client, which
  lists the values in `CaptureRuntimeTypes.SPOKEN_LANGUAGES`.
- The contract set changes (SHA-256
  `664b2b3244d338dd4de39cbc2f1ee83104d21ee454a11f1d65fd8309d3599670`). Clients
  allowlist the contract set, so this runtime needs matching clients: under the
  0.x policy this is a minor release.

## 0.7.2

A patch release that makes speech recognition and OCR faster and shows their
progress. Clients still require the exact runtime version, so a 0.7.2 runtime
needs 0.7.2 clients; the contract set hash (`60c62267…`) and the capture
document schema are unchanged, so moving a consumer from 0.7.1 is a version
bump. The OCR profile id becomes `capture-workbench-ocr-cdfec152f8131864`,
since the profile carries the release version. Engine workers carry the
release version too, so hosts download them again; unchanged model files are
restored from the download cache.

### Speed

Measured on a Windows laptop with an RTX 4060 Laptop GPU (8 GB). Contracts,
the capture document schema and transcripts are unchanged; OCR text changes
only for images over 1024 px, which are no longer enlarged.

Speech recognition:

- A speech recognition worker keeps TEA-ASR and its aligner loaded across a
  capture's 120 s windows (0.7.1 loaded both again for each window) and, for
  five idle minutes, for the next capture (`CAPTURE_SPEECH_WORKER_IDLE_SECONDS`,
  0 to close it after each capture). It frees its GPU memory when OCR or
  speaker identification needs it.
- A TEA-ASR generation whose last 32 patterns of up to 16 tokens repeat is
  stopped, and its chunk is halved as at the length limit. On the 40-minute
  private fixture 5 of 82 chunks repeated one character 564-727 times and took
  45% of the generation time. The parsed transcript already collapsed such
  runs, so transcripts are unchanged (the fixture's normalized output hash is
  the same).
- The first capture of a worker hashes the models for the provenance digest
  beside its model load instead of after it, 5-7 s sooner.
- A 30 s clip took 21-29 s each time in 0.7.1; it now takes 24 s for the
  first capture and 6 s after. A 40-minute recording took 819 s
  through a streaming capture; it now takes 339 s.

OCR:

- An image is enlarged for OCR only when its enlarged long side stays within
  2048 px; a larger one is read as is. A 1654 x 2339 page took 23-25 s and now
  takes 8 s, with fewer errors (character error rate 0.26% -> 0.20%); dense
  11 px text in a 1080p screenshot reads as well as before. PDF pages still
  render at the full scale.
- An OCR worker keeps its DirectML sessions between captures whose pages are
  at most 2048 x 2048 px, for two idle minutes
  (`CAPTURE_OCR_WORKER_IDLE_SECONDS`, 0 to start a worker for each capture)
  and at most 20 captures. A screenshot took 7-8 s and now takes 3 s, a short
  PDF 5-6 s and now 1 s, a 5-page PDF 12 s and now 8 s; the text is the same.
  The sessions are the ones whose DirectML execution the first capture
  evidenced; the selected GPU adapter is checked again before each capture,
  and acceptance runs with an execution proof always start a new worker.
- A larger image runs on fresh sessions: DirectML keeps the GPU buffers of
  every capture, and after a 12 MP photo a warm worker held 7.8 GB of the 8 GB
  and read its next page as empty.

### Downloads and progress

- Installing an engine hard-links its files from the download cache instead
  of copying them, saving about 10.5 GB for speech recognition, and the cache
  drops entries no install uses after seven idle days.
- A streaming capture reports `loading-model` while the speech model loads and
  its progress from the recording's covered time, instead of staying at its
  start until the end.
- A download that failed while its partial files were being removed reported
  the cleanup error instead of the download's; a rebuild of a worker that
  ships in parts left an earlier build's parts behind.

### Capture lifecycle

- A streaming capture published the speech session's `completed` while the
  capture was still extracting, so a host that stopped at `completed` read a
  snapshot without the result. Only the capture's own end is published now.

### Desktop

- The desktop app offers "Use the GPU for speech recognition" when an NVIDIA
  CUDA driver is present; turning it off restarts the runtime with speech on
  the CPU (TEA-ASR mini). It cannot change while a capture or installation
  runs.
- A component installation shows a rounded percentage and a progress bar; it
  showed the raw fraction times 100 (for example 33.33333333333333%).

### Release verification

- The private speech fixture that verifies a model-enabled release is now a
  40-minute Taiwanese Mandarin interview (M4A), with its expected TEA-ASR-1.1
  output frozen from two identical CUDA runs. It replaces an MP3 whose expected
  output still came from Whisper.

## 0.7.1

A patch release that makes 0.7.0's speech recognition usable from a host.
Clients still require the exact runtime version, so a 0.7.1 runtime needs 0.7.1
clients; the contract set hash (`60c62267…`) and the capture document schema
are unchanged, so moving a consumer from 0.7.0 is a version bump. The OCR
profile id becomes `capture-workbench-ocr-e012547f1f9da4da`, since the profile
carries the release version.

### Speech recognition

Found by driving the published 0.7.0 runtime the way LAW's AI service does:
list the requirements, install speech recognition and speaker identification
through the API, then transcribe.

- `GET /v2/runtime/requirements` answered 500 for every host, so nothing could
  be installed. The speech recognition worker ships as two parts of 2.95 GB,
  which the public artifact descriptor (one URL, at most 512 MiB) cannot
  describe. Such a requirement now carries no `artifact`, like a models-only
  unit, and installs from the runtime's catalog as before.
- Every capture failed while loading the speech model ("session failed at
  OSError"). Engine workers did not receive `USERNAME`, and PyTorch names its
  compile cache after it when Transformers loads a model.
- A capture with speakers timed out after 15 minutes while loading the speech
  model. The worker's cancellation listener held a blocked read of stdin, which
  on Windows holds a lock that the model load waited on. The listener now waits
  without a pending read; cancelling still stops a worker cooperatively.
- An install whose worker files would land beyond Windows MAX_PATH (a long
  `CAPTURE_APP_DATA_DIR`) failed only after about 10 GB had downloaded, as a
  bare "installation failed". It now stops before the model download and names
  the path length; a failed post-install probe keeps the worker's reason.
- Progressive transcriptions report `elapsedMs` and `stageMs` for the whole
  recording; they reported none.

The fixes are in the runtime and in rebuilt speech recognition and speaker
diarization workers. The release consumer smoke now reads the packaged
runtime's requirements, which would have caught the first defect.

## 0.7.0

A minor release with breaking changes, which the 0.x policy allows. Clients
require the same runtime minor, so a 0.7.0 runtime needs 0.7.0 clients, and
consumers move together. The contract set changes (SHA-256
`60c622670b00e144b174c210e96773e07e7d94ec7c721b33ac65ff6c722c1d93`): the speech
requirement is renamed, engine provenance gains timing, and the schemas describe
PDF page selection. The OCR profile id becomes
`capture-workbench-ocr-7680a930bb89b381`, since the profile carries the release
version.

### Breaking changes

- Rename the public runtime requirement from `whisper-primary` to `speech-recognition`; replace Whisper with TEA-ASR-1.1 (CUDA), TEA-ASR-1.1-mini (CPU) and Qwen3 forced alignment. Clients and installed engine catalogs must migrate together.
- Speech is always transcribed as Chinese (Traditional, Taiwan vocabulary), as the model card
  recommends; recordings in other languages need another model.

### Speaker diarization

- Replace the optional speaker model with NVIDIA Nemotron-3-Diarization under
  OpenMDW-1.1, using native Transformers offline inference. Preserve GPU preference,
  bounded CPU fallback, overlapping/exclusive speaker turns and worker isolation.
  Remove the internal speaker-count option.

### Engine packaging

- Publish a worker archive above 1.9 GB as ordered parts (`<archive>.001`, `.002`, ...) so every
  release asset stays under GitHub's 2 GB limit; the catalog lists each part with its digest, and
  the installer joins and verifies them. The CUDA speech-recognition worker ships this way, and
  worker extraction is bounded at 8 GiB.
- Speaker diarization runs CPU PyTorch again, which keeps its worker small; only speech
  recognition uses CUDA PyTorch.

### Engine provenance

- Add optional `elapsedMs` and `stageMs` engine provenance fields for speech recognition and speaker diarization, alongside the device that produced the result; total time includes failed CUDA attempts and CPU fallback.

### PDF page selection

- A capture's `pdfPageNumbers` may name any pages of a PDF, such as
  `[3, 7, 8, 20]`, not only a prefix from page 1. The pages are one-based
  source page numbers in ascending order without duplicates, at most 500. A
  prefix such as `[1]`, and leaving the field out to read every page, work as
  before.
- Results keep the source page numbers: the OCR projection's pages, the raw
  segments' page locators and `ocrPageScope` say 3, 7, 8 and 20, so a host maps
  them back without bookkeeping.
- The page limit (`CAPTURE_MAX_PDF_PAGES`, 200 by default) counts the pages
  that are read. Without a selection that is every page of the PDF, as before;
  with one, the PDF may be longer than the limit, and
  `ocrPageScope.sourcePageCount` is no longer capped at 500.
- A selection that names a page past the end of the PDF, or more pages than
  the limit, fails the capture with `invalid_pdf_page_selection` (not
  retryable) before any page is read; it used to fail as
  `ocr_source_preflight_failed`. `POST /v2/captures` still rejects an unsorted,
  repeated, zero or over-long selection with `validation_error`.
- The Python, Java and TypeScript clients check a selection the same way before
  uploading, and the TypeScript `CaptureUpload` gains `pdfPageNumbers`.

The OCR engine renders the selected pages, so the change reaches users with a
rebuilt `capture-engine-ocr` artifact. The contract schemas describe the
selection and require positive page numbers.

## 0.6.3

A patch release for recording transcription. Clients still require the exact
runtime version, so a 0.6.3 runtime needs 0.6.3 clients; the contract set hash
is unchanged, so moving a consumer is a version bump. The OCR profile id
becomes `capture-workbench-ocr-1f5dcb0f58337c71`, since the profile carries
the release version.

### Recording transcription

- Whisper's voice activity filter now ignores sounds shorter than 250 ms,
  Silero's own default; faster-whisper kept every sound it heard. A click at
  the start of a phone recording had become a speech chunk:
  - Whisper heard "You" in an otherwise silent window.
  - With speakers, a word spoken at 4:43, whose aligned span reached back into
    the click, was timed at 0:00 without a speaker.

  On the 40-minute interview from 0.6.2, both are gone.

The filter runs in the Whisper engine, so the fix reaches users with a rebuilt
`capture-engine-whisper` artifact.

## 0.6.2

A patch release for recording transcription. Clients still require the exact
runtime version, so a 0.6.2 runtime needs 0.6.2 clients; the contract set hash
is unchanged, so moving a consumer is a version bump. The OCR profile id
becomes `capture-workbench-ocr-5b63d123f524e4b1`, since the profile carries
the release version.

### Recording transcription

Found by transcribing a 40-minute phone interview (M4A, AAC) through LAW and
directly through the runtime:

- The progressive audio decoder kept the alignment padding of every resampled
  frame, so for Opus, MP3 and AAC sources about a fifth of the PCM sent to
  Whisper was junk and segment times drifted. It now keeps the samples only:
  a four-minute stretch sent as Opus went from one segment to 93.
- A capture no longer fails when its first five minutes produce no text.
  Recordings often open with minutes of waiting; the speech after is now
  heard. `progressive_no_text_at_sample` means the whole recording had no
  text and, as the contract already declared, is not retryable.
- Consecutive progressive windows both transcribe their 30-second overlap,
  often in different words or scripts. Each moment is now kept from one
  window, which removed the doubled sentences (877 segments became 683 on
  the interview).
- A Whisper or speaker-diarization run may take 15 minutes plus the
  recording's length; with the fixed 15 minutes, a 40-minute interview with
  speakers failed.
- The runtime, the Web Component and Capture Workbench accept any audio or
  video recording FFmpeg decodes (AAC, AMR, WMA, AIFF, CAF, MOV, MKV, WebM,
  AVI, FLV, MPEG-PS and MPEG-TS besides WAV, MP3, FLAC, Ogg and MP4); the
  audio track of a video is transcribed.
- Capture Workbench shows a recording's transcript as timed lines with the
  speakers' names beside a player, and plays the recording from a line.

The window merging and the checkpoint rule run in the Whisper engine, so
they reach users with a rebuilt `capture-engine-whisper` artifact.

## 0.6.1

A patch release. Clients still require the exact runtime version, so a 0.6.1
runtime needs 0.6.1 clients, but the contract set hash is unchanged: moving a
consumer is a version bump. The OCR profile id becomes
`capture-workbench-ocr-be5a35092b5cc3be`, since the profile carries the
release version.

### Fixes

- GPU OCR no longer fails about half the time with `ocr_worker_failed`
  (`worker_crashed`). The text detection and recognition models shared one
  ONNX Runtime profile prefix; when both loaded within the same second they
  wrote one profile file, which the DirectML execution proof then rejected as
  invalid. Each model now profiles under its own prefix.

## 0.6.0

This release is incompatible with 0.5.x: a 0.6.0 runtime needs 0.6.0 clients.
Cert Prep and LAW migrate once.

### Contract

- The contract set no longer carries the release version, so a later patch
  release keeps the same contract hash and does not force a client update.
- Capture results can carry speakers: each segment may name a speaker label,
  and the result lists the speakers with the time of a listening sample. Names
  are not part of the contract; the host stores what a person calls a speaker.
- `StartCaptureV2.identifySpeakers` asks for speaker labels. Such a capture
  reports progress but sends no partial transcript.
- Requirements may be optional (`RuntimeRequirementV2.optional`), and a result
  may suggest an optional unit that would have helped (`suggestedUnits`).

### Runtime

- New optional install unit `speaker-diarization`: who spoke when, on the CPU,
  with the Community-1 model (CC-BY-4.0) from the Capture model source.
- The second reader for vertical Japanese pages is now the optional unit
  `vertical-japanese-reader` (157 MB of models, no worker of its own). Without
  it every page is read by the regular OCR pipeline, and a page the reader
  would have taken reports the unit so the host can offer it. The OCR profile
  id does not depend on whether the unit is installed.
- A result with more than 1,000 segments is sent in several events.

### Clients and UI

- The Web Component offers optional units, shows progress while speakers are
  identified, plays each speaker's sample and emits `capture-speakers-named`.
- The Java client decodes captured text that contains line breaks.

## 0.5.1 (2026-10-07)

### Runtime

- The second reader for vertical pages is a Japanese model and now reads only
  Japanese pages: a vertical page is sent to it when its text has kana. Vertical
  Chinese pages stay with the regular pipeline, which reads them better. The OCR
  profile id changes with the routing rule.

## 0.5.0 (2026-10-06)

### Runtime

- Vertical Japanese OCR now assembles detected article columns from right to
  left and places separately detected ruby after its article, while preserving
  unchanged regions' recognized strings, polygons and scores. Horizontal-only pages
  without furigana retain their previous output.
- A second reader for vertical pages. The OCR engine now also installs the
  NDLOCR-Lite models (National Diet Library, Japan; CC BY 4.0; about 150 MiB more).
  A page that is vertical throughout is read as a whole by that reader, with its
  recognizers on the DirectML device of the regular pipeline when there is one, and
  its lines, reading order and scores are returned in the existing page and box
  fields. Other pages keep the regular pipeline. A routed page takes several
  seconds longer; the first one on a machine also prepares the recognizers once in
  the shared engine cache.
- The OCR profile declares the vertical reader, so the profile id changes
  (`capture-workbench-ocr-1c6be4a3cebc2b21`, algorithm
  `capture-workbench-ocr-profile-v3`).
- On horizontal Japanese pages, furigana lines are no longer interleaved with the
  text they annotate: the readings of each block of lines follow that block,
  separated by blank lines. Regions, polygons and scores are unchanged; only
  their order and the page text change, and only on pages with furigana.
- A detector box spanning two body bands can be split when neighboring columns,
  raster whitespace and the same recognition pass agree on the text boundary.
  Child regions retain exact source substrings and inherited scores, with checked
  polygon partitions and private parent/span lineage.
- Vertical reading order also covers scans of two facing pages that lean
  differently (each page is read in its own frame instead of keeping detector
  order), narrow columns of small type beside regular ones, long source lines aligned to the bottom
  of an article, ruby boxes padded into their owner column, and a corner page
  header or page number beside a single article.
- A page whose tall boxes mostly hold digits or Latin text (a sideways scan of a
  horizontal page), or only low-score marks such as chart axes, is no longer
  treated as vertical and keeps its previous output.
- On a page of horizontal questions around a boxed vertical passage, the option
  numbers above the passage stay with their question instead of being read as the
  passage label, and a page number in digits under a column is no longer read as
  body text.
- Stacked bands of a page are read top to bottom even when their outlines overlap
  by a few pixels and a page number stands beside them.
- Known limitation: on dense periodical scans the columns inside a band are ordered,
  but the order of pages, bands, headings and page numbers is not reliable (narrow
  gutters, borders, centre titles and detector boxes spanning two bands).
- This work is unreleased and unversioned: the OCR model, profile and public
  page/box fields are unchanged.

## 0.4.4 (2026-09-30)

- Published to npm, Maven, PyPI, and crates.io, with the runtime, engine zips,
  and desktop installer on the GitHub release; the stable pointer moved to
  `v0.4.4`. Cert Prep and LAW consume it. The published runtime passed OCR
  verification on the 44-page 2024-07 N1 PDF.

### Runtime

- A PDF page where PaddleOCR returns a region with empty text (score zero) no
  longer fails the whole capture; the blank region is skipped after its
  polygon and score are validated. The 44-page 2024-07 N1 PDF, which failed on
  its vertical-text page 16 with 0.4.2 and 0.4.3, now completes.
- PDF captures report page progress while extracting (up to 90%, one checkpoint
  per validated page, no OCR text); a failed checkpoint write skips that update.
- OCR worker failure evidence names a rejected normalization step
  (`ocr-normalize-failed-*`).
- Known limitation: vertical Japanese text is recognized but returned in the
  wrong column order, with more recognition errors than horizontal text.

### Release tooling

- The post-publish PyPI readback waits up to about five minutes for PyPI's
  metadata instead of failing on the first 404.

## 0.4.3 (2026-09-29)

- Published to npm, Maven, PyPI, and crates.io, with the runtime, engine zips,
  and desktop installer on the GitHub release; the stable pointer moved to
  `v0.4.3`. Cert Prep and LAW consume it.
- A first OCR install on fresh app data takes about 40 s (was 9–17 minutes
  with 0.4.2), and about 8 s once any Capture host on the machine has
  downloaded the engine.

### Runtime

- Engine artifacts of 16 MiB or more download as four concurrent byte ranges
  when the host supports them, falling back to one stream otherwise; size and
  SHA-256 are still verified. The 152 MB OCR engine took 4.7 minutes instead of
  roughly 15 when GitHub Releases served ~170 KB/s per connection.
- Engine workers and model files are kept in a machine-wide cache
  (`%LOCALAPPDATA%\gx-capture\engine-cache`), keyed by SHA-256 and re-verified
  on every read. A second host, a fresh app-data directory, or a reinstall
  copies the verified bytes instead of downloading them again; entries unused
  for 60 days are evicted. Set `CAPTURE_ENGINE_CACHE_DIR` to move the cache or
  to `off` to disable it.

### CI and release tooling

- Release candidates read size budgets from the tooling ref.
- `sync-versions` also updates workspace crates in `Cargo.lock`.
- The launcher's activation probe fixture keeps serving after a test client
  drops a connection, which removes the intermittent launcher test failure.

## 0.4.2 (2026-09-27)

- Runtime OCR is delivered as an installable `windowsml-ocr` engine from the
  release catalog and gated by an OCR compute preflight; PDFs are OCR-only.
- The public launcher lifecycle (prepare, activation, Running, Closing,
  Terminal) persists durable ownership and releases verified staging.
- Published to npm, Maven, PyPI (`capture-runtime-client`, first PyPI
  release), and crates.io, with the runtime, engine zips, and desktop
  installer on the GitHub release; the stable pointer moved to `v0.4.2`.
- Known limitations: handwritten text is recognised poorly (printed text is
  the supported floor); the first engine download from GitHub releases can take
  over ten minutes.

## 0.4.1

- Canonical v2 contract set shared by the runtime and its TypeScript, Python,
  and Java clients; releases require matching contract-set digests.

## 0.3.9

- Published the shared contracts, structuring SDK, and sidecar launcher
  artifacts used by the desktop and host integrations.
