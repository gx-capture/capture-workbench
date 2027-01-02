# Capture Workbench release runbook

Current as of 2027-01-02. This is the operational procedure for publishing a
Capture Workbench release and moving its consumers. Workflow files remain the
source of truth for inputs.

## Current state

- **0.16.0** (minor, changes the contract) is being prepared (release tracking
  issue #679). The contract set is `773b197a…`; the capture document schema stays
  `8018a3f1…`. The model-source snapshot is
  `capture-runtime-model-sources-v0.16.0` (on `ad2b7c5b`, OCR profile
  `ocr-24d99d5eac046099`). Every engine worker changes, so an update from 0.15.0
  downloads all of them again; from this release on the speech recognition and
  speaker diarization workers do not contain the contract (#681).
- **0.15.0** (minor, changes the contract) is published through the full
  route on 2026-12-20/21 (release tracking issue #634): Route A (package
  promotion 50618016183, runtime promotion 50618214246: npm on GitHub
  Packages, PyPI, crates.io and the `v0.15.0` runtime release), the release
  candidate (run 50611951844, `breaking` against 0.14.1), both consumers'
  migrations (`WodenWang820118/cert-prep#195`, `WodenWang820118/gx.law-prep#607`),
  the consumer gates (run 50651839840: Cert Prep and LAW) and the release
  promotion (run 50654118285). `v0.15.0` carries the 19 assets and the stable
  pointer names it (release manifest SHA-256 `ed48e22d…`). Installed engines
  whose content did not change are reused after an update (#579,
  `installKind`), TEA-ASR 1.1 is the optional unit
  `speech-recognition-high-accuracy` (#274), and a speech recognition worker
  out of memory fails with `speech_recognition_memory_exhausted` (#515). The
  contract set is `f4ce668e…` and the capture document schema `8018a3f1…`. The
  model-source snapshot `capture-runtime-model-sources-v0.15.0` (on
  `61eb792a`, OCR profile `ocr-b9d0d036f63a6582`) is the first without the
  release version (D6 of `.agents/PLANS/installed-engine-reuse.md`).
- **0.14.1** (patch, contract unchanged) is published through the full route
  on 2026-12-19 (release tracking issue #581): Route A (npm on GitHub
  Packages, PyPI, crates.io and the `v0.14.1` runtime release), the release
  candidate (run 50362937782, `no-impact` against 0.14.0), both consumers'
  bumps (`WodenWang820118/cert-prep#191`, `WodenWang820118/gx.law-prep#605`),
  the consumer gates (run 50366254745: no gate ran) and the release promotion
  (run 50374241542). `v0.14.1` carries the 19 assets and the stable pointer
  names it (release manifest SHA-256 `557affcf…`). Speech recognition windows
  without speaker identification join at matching words (#575), text
  recognition gets the fixes of #592, and the download size shown before an
  engine is installed is what is downloaded (#587). The contract set
  (`a60c281c…`) and the capture document schema (`2af7b836…`) are unchanged.
  Details are in "Published: 0.14.1" below and the 0.14.1 entry of
  `CHANGELOG.md`.
- **0.14.0** (minor, changes the contract) is published through the full
  route on 2026-12-14: Route A (npm on GitHub Packages, PyPI, crates.io and
  the `v0.14.0` runtime release), the release candidate (run 49222662108,
  `breaking` against 0.13.0), both consumers' migrations
  (`WodenWang820118/cert-prep#185`, `WodenWang820118/gx.law-prep#582`), the
  consumer gates (run 49240995468: Cert Prep and LAW) and the release
  promotion (run 49246198655). `v0.14.0` carries the 19 assets; the stable
  pointer named it (release manifest SHA-256 `eb006f90…`) until 0.14.1.
  The located recognition issues leave the contract (#568), long digital
  silence is shortened (#570) and quiet speech raised (#529) before
  recognition, and audio is decoded with PyAV 18.1.1. The contract-set SHA-256
  is `a60c281c787818dd392c828b14f056c32f29b16a9ebd976a0771a79fd55e8237` and the
  capture document schema digest
  `2af7b836b8f55415188e58618454492919ffb9c54bef4c263210b05dde49cb55`.
  `runtimeApiVersion`, the contract-set version and the document
  `schemaVersion` stay. Details are in "Published: 0.14.0" below and the
  0.14.0 entry of `CHANGELOG.md`.
- **0.13.0** (minor, changes the contract) is published through the full
  route (#553): Route A on 2026-12-12 (npm on GitHub Packages, PyPI,
  crates.io and the `v0.13.0` runtime release), then the release candidate
  (run 48992687768, `breaking` against 0.12.0), both consumers' migrations
  (`WodenWang820118/cert-prep#180`, `WodenWang820118/gx.law-prep#559`), the
  consumer gates (run 49007907221: Cert Prep and LAW) and the release
  promotion (run 49011073788) on 2026-12-13. `v0.13.0` carries the 19 assets;
  the stable pointer named it (release manifest SHA-256 `4eabebec…`) until
  0.14.0.
  It is one contract upgrade: the contract-set
  SHA-256 becomes
  `54733819653c89963b9e4041ba7cb7b8fb9f08b930af8303a95a963808aa5fe6` (0.12.0
  was `dada065e622a6d261c8946a2e949359e31775627886b4df13583a029eb811010`).
  `runtimeApiVersion` stays `"2.0"`, and the contract-set version and the
  document `schemaVersion` stay `"2"`. The capture document schema digest is
  `86ce56148ed6d1461595c8fbea7b5d131d1a2037f75579e4d874ee5bad3279b2`, set by
  the recognition-issue fields (#551) and left unchanged by the per-capture
  GPU requirement (#554) and the request-id routes (#555). Consumers repin
  the runtime, the Web Component, both SDKs and the launcher together, and
  update both digests. Details are in "Published: 0.13.0" below and the
  0.13.0 entry of `CHANGELOG.md`.
- **0.12.0** (minor, changes the contract: a capture without text completes)
  is published through the full route on 2026-12-04: Route A, the release
  candidate (`breaking`), both consumers' migrations, the consumer gates (run
  47299493291: Cert Prep and LAW) and the release promotion (run 47304802078)
  on the same day. `v0.12.0` carries the 19 assets; the stable pointer named
  it (release manifest SHA-256 `6fcf8d9d…`) until 0.13.0. Details are in
  "Published: 0.12.0" below.
- **0.11.1** (patch, contract unchanged) is published through the full route
  on 2026-12-02: Route A, the release candidate, the consumer gates (no gate
  ran: `no-impact`) and the release promotion (run 46798195564) on the same
  day. `v0.11.1` carries the 19 assets; the stable pointer named it (release
  manifest SHA-256 `4fa96f37…`) until 0.12.0. Details are in "Published:
  0.11.1" below.
- **0.11.0** (minor, changes the contract) is published through the full route:
  Route A on 2026-11-25, then the consumer gates (run 46545614120: Cert Prep and
  LAW) and the release promotion (run 46549548742) on 2026-12-01. `v0.11.0`
  carries the 19 assets (desktop installer and
  `capture-release-manifest-v2.json` included); the stable pointer named it
  (manifest SHA-256 `47ed6eb9…`) until 0.11.1. Details are in "Published:
  0.11.0" below.
- **0.9.0** (2026-11-03) took the full route before 0.11.0 (release
  candidate 41649253900, consumer gates 41659676388, release promotion
  41666190542), so `v0.9.0` carries `capture-release-manifest-v1.json` and the
  desktop installer. Route A publishes npm (`@gx-capture/capture-workbench-ui`,
  `@gx-capture/capture-runtime-client` on GitHub Packages), PyPI
  (`capture-runtime-client`), crates.io (`capture-sidecar-launcher`), and the
  GitHub release (runtime exe, OCR, speech recognition and diarization
  engines, catalog). Consumers' release workflows that attest the release
  manifest need the full route.
- **0.10.0** is published through Route A only (2026-11-15): the registries
  and the `v0.10.0` runtime release carry it, and consumers pin it. It has no
  desktop installer and no `capture-release-manifest-v1.json`, because its
  release candidate cannot pass `verify-windows-install` (see "Published through
  Route A: 0.10.0" below).
- Releases after 0.8.0 publish no Java SDK. Maven publication was removed on
  2026-10-31 (no consumer used it); versions through 0.8.0 stay on GitHub
  Packages.
- Both consumers adopted 0.11.0: Cert Prep
  (`WodenWang820118/cert-prep#159` and `WodenWang820118/cert-prep#160`, merged
  2026-11-25) and LAW (`WodenWang820118/gx.law-prep#405`, merged 2026-11-26; its
  remaining naming work is tracked in
  [#477](https://github.com/gx-capture/capture-workbench/issues/477)). Their
  0.11.1 bumps are `WodenWang820118/cert-prep#170` and
  `WodenWang820118/gx.law-prep#468` (see "Published: 0.11.1"), and both
  adopted 0.12.0 with their own handling of captures without text
  (`WodenWang820118/cert-prep#175` and `WodenWang820118/gx.law-prep#484`, see
  "Published: 0.12.0"); both adopted 0.13.0 (`WodenWang820118/cert-prep#180`
  and `WodenWang820118/gx.law-prep#559`, see "Published: 0.13.0").
- The consumers' `Capture bump` workflows cannot open pull requests: since
  2026-12-02 GitHub does not let `GITHUB_TOKEN` create them in either
  repository. The branch push still works, and the bump pull request is opened
  by hand (the workflows' change to open an issue with the pull-request link
  instead is `WodenWang820118/cert-prep#171` and
  `WodenWang820118/gx.law-prep#469`).
- The workspace runs Nx 24 with task-based affected. The pre-commit hook checks
  staged files (Prettier, ESLint, Ruff, and rustfmt). The pull request `checks`
  job and `pnpm run verify:affected` lint, type-check, and unit-test only the
  projects a change affects. Push CI on `main` still verifies every project.
- The contract set no longer carries the release version: a patch release keeps
  its hash, and only a contract change moves it.
- **Open**: the licence lineage of the NDLOCR-Lite line detector's weights,
  delivered only in the optional `vertical-japanese-reader` unit; see
  `.agents/RESEARCH/ndlocr-lite-detector-licence-lineage-2026-10-06.md` ([#490](https://github.com/gx-capture/capture-workbench/issues/490)).
- Known limitations: handwriting OCR quality (printed text is the floor); page
  structure of dense vertical periodical scans and pages that mix directions;
  about a fifth of furigana on textbook pages is not set aside.
- Speech recognition ships as two packs from 0.10.0 (issue #154, see
  "Published through Route A: 0.10.0" below). The CUDA worker
  archive (about 2.95 GB, parted into files under 2 GB) is the `cuda` content
  of `speech-recognition`. The CPU worker archive,
  `capture-engine-speech-recognition-cpu-<version>-windows-x64.zip`, built from
  the `speech-recognition-cpu` extra (CPU PyTorch, environment
  `.venv-speech-recognition-cpu`), is the `cpu` content: one zip of 302 MiB
  (316,666,018 bytes at 0.9.0, about 825 MB extracted) with no CUDA runtime
  libraries. `generate-release-engine-catalog` builds and passes it, and
  `build-release-artifacts` also runs `verify-speech-recognition-cpu-boundary`.
  Push CI on `main` builds and probes it too. Size budgets still cover only
  the runtime executable and the NSIS installer.

## In preparation: 0.16.0 (minor, changes the contract)

Evidence of 2027-01-02, on the release-preparation code. The computer ran on a
100 W supply or on battery that day, which held the dedicated GPU back, so its
times are no reference for speed.

- Full local model check (`verify-release-model-candidate`): required, because
  every worker and the text recognition model files changed. Passed with every
  worker rebuilt (17 minutes, the check 50). All four normalized outputs equal
  those of 0.15.0:
  - OCR: `text-recognition` / `pp-ocrv6-medium` / `directml`, on the dedicated
    GPU;
  - the `cuda` pack alone: `tea-asr-1.1-mini` / `cuda`, 132 ordered segments, on
    the dedicated GPU;
  - with `speech-recognition-high-accuracy`: `tea-asr-1.1` / `cuda`, 105 ordered
    segments, equal to the frozen value (`38a787c2…`), on the dedicated GPU;
  - the `cpu` pack: `tea-asr-1.1-mini` / `cpu`, 118 ordered segments, 32 minutes
    on the CPU with no GPU use.
  Evidence `model-probe-evidence.json` (hashes and counts only): SHA-256
  `e9a6c880…`, catalog `c65933cd…`, source lock `fcc11aea…`.
- Text recognition against 0.15.0, with the packaged workers of both versions
  on the common evaluation's pages (screenshots, seed 578; documents, seed 657),
  one page of each of the 66 combinations of template and language, on the
  dedicated GPU, the integrated GPU and the CPU. On each device 64 pages have the
  same text, boxes, confidence and order. On the other two, both tables, the same
  boxes are read in another order (#665), and the character errors fall from 138
  to 1 of 584 and from 389 to 1 of 433. The nine blank lines of three invented
  pages are reported alike on all three devices (#678). A computer with only the
  integrated GPU was simulated by leaving the dedicated one out of the plan.
- Speech recognition against the stored results of 0.15.0, `tea-asr-1.1` /
  `cuda`, windowed and whole: three synthetic dialogues, one public listening
  exam and the private recording give the same text in every case.
- Localhost real-engine journeys on the local release build, its workers served
  on loopback: the installation journey on empty app data passed in 6.5 minutes,
  and the execution journey passed its stages in 6.4 minutes with device sampling
  beside it. OCR ran as `directml` and speech recognition as `tea-asr-1.1-mini` /
  `cuda` on the dedicated GPU, structuring on `cuda`; the integrated GPU was not
  used. A cancelled capture's speech worker was gone 1.5 s after the delete.
- `capture-workbench-e2e:e2e`: 54 passed.

## Published: 0.15.0 (minor, changes the contract)

- Release-preparation pull request #635 (tracking issue #634; the release
  blockers check passes), squash-merged as the source commit `4f8e5567`; push
  CI on it 50607009393 (`installer` included) passed in 28 minutes.
  Model-source tag
  `capture-runtime-model-sources-v0.15.0` on `61eb792a` (OCR profile
  `ocr-b9d0d036f63a6582`, the first without the release version). The lock's
  `speech-recognition-high-accuracy` unit was split from `speech-recognition`
  by #632 with unchanged hashes and approval; this release only moves the
  version and the text-recognition pins.
- Candidates (2026-12-20), first run of the concurrent route (#617): the
  package candidate 50609803526 (candidate `1a1dd345…`, manifest
  `eae3628e…`, 1.5 minutes) and the runtime candidate 50609832641
  (`model-enabled`; candidate `7df0ec6e…`, manifest `afdfaa1b…`, 18 minutes)
  were dispatched together; the release candidate 50611951844 (candidate
  `24fd3264…`, manifest `28c3ef72…`) followed 4 minutes after the runtime
  candidate, while `main` was still the source commit, and passed every job
  in 15 minutes (`verify-windows-install` and `verify-model-enabled-runtime`
  included). `contract-impact.json` classifies it `breaking` against 0.14.1:
  the contract-set hash, with the new requirement id and `installKind` as
  `manual-review` schema changes.
- `cpu` speech pack evidence: manual transcription on 2026-12-20 (Windows 11)
  against runtime candidate 50609832641. With
  `CAPTURE_SPEECH_RECOGNITION_VARIANT=cpu` and the model left on `auto`, speech
  showed `installable` with `downloadBytes` 3,746,402,267, and
  `speech-recognition-high-accuracy` showed `unavailable` before and after.
  The installation completed in 1,670 s with the engine cache off (a slow
  network that evening) and `active.json` names `contentId` `cpu`. The same
  37.6 s `zh` recording as for 0.14.1 transcribed in 29.3 s: provenance
  `tea-asr-1.1-mini` / `cpu`, 5 ordered, time-located segments, no warnings.
  Only the `cpu` content's worker was served on loopback, checked against the
  candidate catalog. Device sampling: the speech worker ran on the CPU, and no
  process of the runtime used a GPU adapter.
- Full local model check (`verify-release-model-candidate`): required, because
  the OCR worker (its profile) and the speech model deliveries changed. It
  passed on 2026-12-20 on the release-preparation branch with every worker
  rebuilt (worker builds 12 minutes from a cold cache, the check 32 minutes):
  - OCR: `text-recognition` / `pp-ocrv6-medium` / `directml`, on the dedicated
    GPU; normalized output as in 0.14.1;
  - the `cuda` pack alone: `tea-asr-1.1-mini` / `cuda` on the private fixture,
    132 ordered segments, on the dedicated GPU (no transcript frozen);
  - with `speech-recognition-high-accuracy`: `tea-asr-1.1` / `cuda`, 105
    ordered segments, normalized output equal to the frozen value
    (`38a787c2…`), on the dedicated GPU;
  - the `cpu` pack: `tea-asr-1.1-mini` / `cpu` on the same fixture, 118
    ordered segments (the same output as 0.14.1), 20 minutes on the CPU with
    no GPU use.
  The integrated GPU was not used. Evidence `model-probe-evidence.json`
  (hashes and counts only): SHA-256 `a6ed8347…`, catalog `43879964…`, source
  lock `2f82aed6…`. The separate speech preflight was not run: it accepts
  only a lock blocked for a new freeze, and the frozen value is unchanged.
- Comparison with 0.14.1 (speech recognition changed by #515 and #274), on
  2026-12-20 with `tea-asr-1.1` / `cuda` on the dedicated GPU and the same
  model files: three synthetic dialogues, the private recording and one public
  listening exam, each windowed and whole. Every recording and path gave the
  same text in both versions (dialogues: 97.8, 92.1 and 93.2 % of the
  characters kept windowed, 99.5, 91.8 and 85.9 % whole, no repeated
  characters). `speech_completeness.py` needs `--high-accuracy-model-dir` for
  `tea-asr-1.1` from 0.15.0.

- Route A on 2026-12-20: the package promotion 50618016183 (npm 17 s, PyPI
  80 s) and the runtime promotion 50618214246 with `publication_scope=registries`
  (crates.io 43 s, PyPI verification 3.7 minutes, runtime release upload 8.8
  minutes; 15.5 minutes in all). `v0.15.0` carried the 14 runtime assets until
  the release promotion. The promotions were dispatched from the main session:
  a subagent's dispatch of `package-promote.yml` was refused by the local
  permission check.
- Consumers: Cert Prep migrated minimally (`WodenWang820118/cert-prep#195`:
  `installKind`, the optional unit never blocks a flow, a `reuse` check is a
  retryable "checking the engine", the memory failure has its own message);
  LAW Prep migrated and offers the high-accuracy unit
  (`WodenWang820118/gx.law-prep#607`, runtime responses re-recorded from the
  published runtime). Both consumer gates were pre-run locally against the
  release candidate and passed. Cert Prep's packaged acceptance passed image
  and PDF OCR; its two other failures exist on `main` too
  (`WodenWang820118/cert-prep#196`, `#197`).
- Consumer gates 50651839840 (Cert Prep and LAW, 20 minutes) and the release
  promotion 50654118285 (12 minutes): `v0.15.0` carries the 19 assets and
  `release-index/stable.json` names it (manifest SHA-256 `ed48e22d…`).
- Downloads were slow on 2026-12-20 (single connections 70–200 KB/s); the
  candidate files were fetched with parallel range requests. Sharing
  downloaded content between the release steps and the consumers on one
  computer is #637.

## Published: 0.14.1 (patch)

- Published through Route A and through the full route on 2026-12-19.
  Source commit `e63b8a57` (squash merge of the release-preparation pull
  request #607, whose head `3322d774` has the same tree); model-source tag
  `capture-runtime-model-sources-v0.14.1` on `8bb52b55` (OCR profile
  `ocr-5a69a44d2938296c`; the profile changed only because it carries the
  release version); push CI on the source commit 50343033220 (`installer`
  included). Package candidate 50348353844 (candidate `612f1511…`, manifest
  `c90fba8c…`), runtime candidate 50348891984 (`model-enabled`; candidate
  `a647df5e…`, manifest `9a7998e7…`), package promote 50359753680, runtime
  promote 50360265558 (`registries`). npm, PyPI, crates.io and the `v0.14.1`
  runtime release (14 assets) carry 0.14.1. The contract set (`a60c281c…`)
  and the document schema (`2af7b836…`) are unchanged; see the 0.14.1 entry
  of `CHANGELOG.md` for the fixes.
- Full route: release candidate 50362937782 (candidate `4b68afe2…`, manifest
  `9cd4e8f6…`) passed every job, `verify-windows-install` and
  `verify-model-enabled-runtime` included. It was dispatched right after
  Route A, while `main` was still the source commit. `contract-impact.json`
  classifies it `no-impact` against 0.14.0, so the consumer gates run
  (50366254745) dispatched no gate and only wrote the ledger. The release
  promotion (50374241542, `all`), dispatched after both consumers had merged
  their bumps, passed every job: `v0.14.1` carries the 19 assets and the
  stable pointer on the `release-index` branch names it (release manifest
  `557affcf…`).
- Comparison with 0.14.0 (speech recognition changed by #575), on
  2026-12-18 with `tea-asr-1.1` on the dedicated GPU, three synthetic
  dialogues. Without speaker identification (the windowed path) 0.14.1 kept
  97.8, 92.1 and 93.2 % of the characters, against 91.7, 90.9 and 87.6 % for
  0.14.0, and repeated none (0.14.0 repeated 0, 121 and 52 characters). With
  speaker identification (the recording recognized as a whole) both versions
  gave the same result.
- Full local model check (`verify-release-model-candidate`): required, because
  the speech and OCR worker code changed. It first passed on the
  release-preparation branch before the version bump, on the same source and
  with every worker rebuilt, and passed again on its head `3322d774` once the
  model-source tag existed; that second run (2026-12-19) is the evidence of
  record:
  - OCR: `text-recognition` / `pp-ocrv6-medium` / `directml`, on the dedicated
    GPU;
  - speech: `tea-asr-1.1` / `cuda` on the private fixture, 105 ordered
    segments, normalized output equal to the frozen value (`38a787c2…`), on
    the dedicated GPU;
  - the `cpu` pack: `tea-asr-1.1-mini` / `cpu` on the same fixture, 118 ordered
    segments, on the CPU with no GPU use.
  The integrated GPU was not used. Evidence `model-probe-evidence.json`
  (hashes and counts only): SHA-256 `1c6a6470…`, catalog `6ac96dbc…`, source
  lock `39d22053…`.
- Localhost real-engine journeys (2026-12-18, the release-preparation code),
  with the dev host and the local release build served on loopback: the
  installation journey on empty app data passed in 5.1 minutes (installed
  speech pack `cuda`), and the execution journey passed all 9 stages in 3.9
  minutes with device sampling beside it. OCR reported `pp-ocrv6-medium` /
  `directml` and ran on the dedicated GPU; speech recognition reported
  `tea-asr-1.1` / `cuda` and ran on the dedicated GPU; speaker identification
  ran on the CPU; structuring reported the Ollama model on `cuda`. The
  integrated GPU was not used. The capture lifecycle stage stopped the speech
  worker about 1.2 s after the runtime answered a delete.
- `cpu` speech pack evidence: manual transcription on 2026-12-19 (Windows 11)
  against runtime candidate 50348891984. With
  `CAPTURE_SPEECH_RECOGNITION_VARIANT=cpu` and the model left on `auto`, speech
  showed `installable` with `downloadBytes` 3,746,395,758. The installation
  completed in 241 s and `active.json` names `contentId` `cpu`. The same
  37.6 s `zh` recording as for 0.14.0 transcribed in 28.4 s: provenance
  `tea-asr-1.1-mini` / `cpu`, 5 ordered, time-located segments, no warnings.
  Only the `cpu` content's worker was served on loopback, checked against the
  candidate catalog. Device sampling: the speech worker ran on the CPU, and no
  process of the runtime used a GPU adapter.
- Checks after publishing (2026-12-19). `v0.14.1` (tag on the source commit)
  carries 19 assets; the 17 that the candidates contain have the candidates'
  hashes, and the release manifest is `557affcf…`.
  `tools/resolve-capture-release.ts --mode stable --current-version 0.14.0`
  accepts the release with its attestation and reports `v0.14.1`,
  `no-impact`. npm (both packages) and PyPI install into empty folders; the
  npm tarballs, the wheel, the source archive and the crate on crates.io equal
  the candidate's files. The published runtime, on empty app data with the
  engine cache off and no engine installed, completes the readiness handshake
  with both published clients. A published 0.14.0 runtime is accepted by the
  TypeScript client and refused by the Python client, which requires a
  runtime of exactly its own version (see the 0.14.1 entry of
  `CHANGELOG.md`); a 0.13.0 runtime is refused by both. The installer was not
  installed, updated or uninstalled on a machine after publishing, and no
  engine was downloaded from the release.
- Consumers (both repin the runtime, the Web Component,
  `@gx-capture/capture-runtime-client`, Python's `capture-runtime-client` and
  `capture-sidecar-launcher` together; the digests are unchanged):
  - Cert Prep (`WodenWang820118/cert-prep#191`, closes `#190`, merge commit
    `509a9d13`): the bump workflow wrote everything. `ci:local` passed in
    full. Its real-engine journey against the published runtime passed text
    recognition (PDF and image, `directml` on the dedicated GPU), but its
    device-observation check, in all three runs, did not credit the OCR
    worker with GPU time (the image worker lived under 3 s and was sampled
    once) and stopped the journey before speech recognition
    (`WodenWang820118/cert-prep#192`). Speech recognition in Cert Prep was not
    run against 0.14.1.
  - LAW (`WodenWang820118/gx.law-prep#605`, closes `#604`, merge commit
    `63c19b49`): the runtime responses were re-recorded from the published
    0.14.1 runtime; only the version, the engine artifacts and the download
    sizes changed. The bot commit's lock change was reduced by hand to the two
    `@gx-capture` entries. `ci:local` passed in full, and the real OCR and
    speech checks against the published runtime (`directml` and `tea-asr-1.1`
    / `cuda` on the dedicated GPU, speaker identification on the CPU) gave
    the same texts as 0.14.0. The recorded OCR download size now depends on
    the shared download cache of the machine that records it (#587).

## Published: 0.14.0 (minor, changes the contract)

- Published through Route A and through the full route on 2026-12-14.
  Source commit `99d1e593` (squash merge of the release-preparation pull
  request #576, whose head `45270440` has the same tree); model-source tag
  `capture-runtime-model-sources-v0.14.0` on `11fc732f` (OCR profile
  `ocr-a27ff01a56aa9a5b`; the profile changed only because it carries the
  release version); push CI on the source commit 49214051958 (`installer`
  included). Package candidate 49216220111 (candidate `a9c2c3b1…`, manifest
  `e9f9bafc…`), runtime candidate 49216783596 (`model-enabled`; candidate
  `0a2462dc…`, manifest `ef2e2e43…`), package promote 49220591027, runtime
  promote 49220923176 (`registries`). npm (`@gx-capture/capture-workbench-ui`,
  `@gx-capture/capture-runtime-client`), PyPI (`capture-runtime-client`),
  crates.io (`capture-sidecar-launcher`) and the `v0.14.0` runtime release
  (14 assets) carry 0.14.0, each file with the hash of its candidate.
- The contract loses the located recognition issues (#568, added in 0.13.0 by
  #551). A 0.13.x client refuses a 0.14.0 runtime at the readiness handshake,
  and the Python client requires a runtime of exactly its own version. The
  contract set moves to `a60c281c…` and the capture document schema to
  `2af7b836…`. Protocol, contract-set version and `runtimeApiVersion` stay
  `"2"` / `"2.0"`.
- Full route: release candidate 49222662108 (candidate `1b897cca…`, manifest
  `7f2cfd14…`), dispatched right after Route A while `main` was still the
  source commit; every job passed (`verify-windows-install` and
  `verify-model-enabled-runtime` included). `contract-impact.json` classifies
  it `breaking` against 0.13.0: the contract-set hash, and the located
  recognition issues removed from the raw capture and the capture document
  together with their schema; changed `$defs` are `manual-review`. After both
  consumers had merged their migrations, both consumer gates were pre-run
  locally with `--skip-checks` on the candidate members fetched with range
  requests (284 MB, the speech and diarization archives left out) and passed.
  The consumer gates run (49240995468) passed for both (Cert Prep
  49241112067, LAW 49242770971), on the first attempt. The release promotion
  (49246198655, `all`) passed every job: `v0.14.0` carries the 19 assets
  and the stable pointer on the `release-index` branch names it (release
  manifest `eb006f90…`).
- The private speech fixture's normalized output hash is renewed with the
  two-preflight procedure ("Manual runtime targets" below), because the
  recognizer now gets raised audio (#529). Owner's consent of 2026-12-13.
  Both preflights (2026-12-14) gave `38a787c2…`: `tea-asr-1.1` / `cuda`, 105
  ordered segments, on the dedicated GPU. The transcript of 0.13.0 was
  reproduced with its own worker (106 segments, the earlier frozen hash) and
  compared: 6,370 characters became 6,695; no piece of more than 40 characters
  is gone and two are new; over 15 characters, one is gone (19) and five are
  new. Nobody checked how many of the added characters are correct.
- `cpu` speech pack evidence: manual transcription on 2026-12-14 (Windows 11)
  against runtime candidate 49216783596. With
  `CAPTURE_SPEECH_RECOGNITION_VARIANT=cpu` and the model left on `auto`, speech
  showed `installable` with `downloadBytes` 3,746,395,208. The installation
  completed in 193 s and `active.json` names `contentId` `cpu`. The same short
  `zh` recording as for 0.13.0 transcribed in 40.4 s: provenance
  `tea-asr-1.1-mini` / `cpu`, 5 ordered, time-located segments, no warnings.
  Only the `cpu` content's worker was served on loopback, checked against the
  candidate catalog. Device sampling: the speech worker ran on the CPU, and no
  process of the runtime used a GPU adapter.
- Full local model check (`verify-release-model-candidate`): required, because
  the speech worker changed. It passed on 2026-12-14 on the
  release-preparation branch (the source commit adds only pixel baselines and
  runbook text) in 26 minutes, with the workers built for 0.14.0 just before:
  - OCR: `text-recognition` / `pp-ocrv6-medium` / `directml`, on the dedicated
    GPU;
  - speech: `tea-asr-1.1` / `cuda` on the private fixture, 105 ordered
    segments, normalized output equal to the frozen value, on the dedicated
    GPU;
  - the `cpu` pack: `tea-asr-1.1-mini` / `cpu` on the same fixture, 118 ordered
    segments, on the CPU with no GPU use.
  Evidence `model-probe-evidence.json` (hashes and counts only): SHA-256
  `6a31066a…`, catalog `6d04c055…`, source lock `b0504a4e…`.
- Localhost real-engine journeys (2026-12-14, same code as the source commit),
  with the dev host and the local release build served on loopback: the
  installation journey on empty app data passed in 4.1 minutes (installed
  speech pack `cuda`), and the execution journey passed in 4.7 minutes with
  device sampling beside it. OCR reported `pp-ocrv6-medium` / `directml` and ran
  on the dedicated GPU; speech recognition reported `tea-asr-1.1` / `cuda` and
  ran on the dedicated GPU; speaker identification ran on the CPU; structuring
  reported the Ollama model on `cuda`. The integrated GPU was not used. The
  capture lifecycle stage (reload and cancel during a recording) stopped the
  speech worker within about 0.9 s of the runtime's answer.
- Four pixel baselines of the packaged speech acceptance are renewed from one
  complete run on 2026-12-14, approved by the owner. `asr-ready`,
  `asr-done-row` and `asr-cancelled-row` show the two options added by #567.
  `asr-result` is 56 px higher, because the test recording gives 5 rows
  instead of 4 since quiet speech is raised (#529).
- Checks after publishing (2026-12-14). Every asset of `v0.14.0` that the
  candidates contain has the candidate's hash, and
  `tools/resolve-capture-release.ts --mode stable` accepts the release with its
  attestation. npm (both packages) and PyPI install into empty folders, and
  the crate on crates.io equals the candidate's. Both published clients
  complete the handshake with the published runtime and refuse a 0.13.0 one.
  The published runtime, on empty app data with the engine cache off,
  installed text recognition (48 s) and the `cuda` speech pack (755 s) from
  the release. A synthetic two-page document reported `pp-ocrv6-medium` /
  `directml` and a synthetic recording `tea-asr-1.1` / `cuda`; both ran on the
  dedicated GPU, and no process of the runtime used the integrated one.
- The published installer, silently: install, update over 0.13.0 and uninstall
  passed, and the installed runtime has the published hash. On the dev host
  with the published runtime, a library that a script filled with results of
  the published 0.13.0 runtime opened without errors, including a recording
  stored with a (synthetic) recognition issue; text recognition was installed
  again from the engines page, and a cancelled document then ran on
  `directml`. Engines of the earlier version are not used after an
  update: each is offered for installation again. The installed app itself has
  not been opened for this check yet.
- Consumers (both repin the runtime, the Web Component,
  `@gx-capture/capture-runtime-client`, Python's `capture-runtime-client` and
  `capture-sidecar-launcher` together; neither used the removed field):
  - Cert Prep (`WodenWang820118/cert-prep#185`, closes `#184`, merge commit
    `7619d0d0`): the bump workflow wrote everything, no commit by hand.
    `ci:local` passed in full, and the dev-server real-engine smoke against
    the published runtime passed (OCR `directml`, speech
    `tea-asr-1.1-mini` / `cuda`, both on the dedicated GPU).
  - LAW (`WodenWang820118/gx.law-prep#582`, closes `#577`, merge commit
    `1c12a2cf`): the runtime responses were re-recorded from the published
    0.14.0 runtime. `ci:local` passed in full, and the real OCR and speech
    checks against the published runtime passed (OCR `directml` and speech
    `tea-asr-1.1` / `cuda` on the dedicated GPU, speaker identification on
    the CPU). On the same two synthetic recordings the words equal those of
    0.13.0, but numbers can be written differently (四月三日 became
    4 月 3 日); the cause was not investigated.
  - Both took the schema from the release asset
    `capture-document-v2.schema.json` and compared its SHA-256 with the
    published value.

## Published: 0.13.0 (minor, changes the contract)

- Published through Route A on 2026-12-12 and through the full route on
  2026-12-13. Source commit `2f7c7a75` (squash merge of the
  release-preparation pull request #561, whose head `3d780fe5` has the same tree); model-source tag
  `capture-runtime-model-sources-v0.13.0` on `eaf8a24d` (OCR profile
  `ocr-285eeb8bab4e0128`; the profile changed only because it carries the
  release version); push CI on the source commit 48984272778 (`installer`
  included). Package candidate 48986434822 (candidate `df22040e…`, manifest
  `69d0744e…`), runtime candidate 48986624961 (`model-enabled`; candidate
  `4f315bd0…`, manifest `1bbe6b41…`), package promote 48990913986, runtime
  promote 48991141523 (`registries`). npm (`@gx-capture/capture-workbench-ui`,
  `@gx-capture/capture-runtime-client`), PyPI (`capture-runtime-client`),
  crates.io (`capture-sidecar-launcher`) and the `v0.13.0` runtime release
  (14 assets; executable and catalog equal to the candidate's) carry 0.13.0.
- One minor contract change covers expected terms and located recognition
  issues (#551), the per-capture speech-recognition GPU requirement (#554)
  and capture lookup and delete by client request id (#555). #552 changes
  speaker assignment only and does not change the contract. All hosts
  (Workbench, Cert Prep, LAW) upgrade with the runtime; a 0.12.x client
  refuses a 0.13.0 runtime at the readiness handshake, and the Python client
  requires a runtime of exactly its own version. The contract set moves to
  `54733819…` and the capture document schema to `86ce5614…` (0.12.0 was
  `4fe300bd…`; #551 moved it by adding `recognitionIssues`; the GPU field and
  the two request-id operations change neither the document schema nor the
  raw-capture schema). Protocol, contract-set version and `runtimeApiVersion`
  stay `"2"` / `"2.0"`.
- Full route: release candidate 48992687768 (candidate `d696eba4…`, manifest
  `afee3f50…`), dispatched right after Route A while `main` was still the
  source commit; every job passed (`verify-windows-install` and
  `verify-model-enabled-runtime` included). `contract-impact.json`
  classifies it `breaking` against 0.12.0 (the contract-set hash; new optional request and result properties,
  the `recognition-issue` schema and the `capture_ingestion_mismatch` error
  code are `manual-review` or `additive` entries). After both consumers had
  merged their migrations, both consumer gates were pre-run locally with
  `--skip-checks` on the candidate members fetched with range requests
  (282 MB, the speech and diarization archives left out) and passed. The
  first consumer gates run (49004433345) failed in LAW's own engine tests:
  one timing-sensitive test (`TranscriptSpeakerLinkingTest`, LAW's speaker
  linking with a simulated AI service) found two speakers where one was
  expected after linking; it had passed in LAW's local `ci:local`, and
  Cert Prep's gate passed. The second run (49007907221) passed for
  both (Cert Prep 49008057198, LAW 49008974012). The release promotion
  (49011073788, `all`) passed every job: `v0.13.0` carries the 19 assets and
  the stable pointer on the `release-index` branch names it (release manifest
  `4eabebec…`).
- `cpu` speech pack evidence: manual transcription on 2026-12-12 (Windows 11)
  against runtime candidate 48986624961. With
  `CAPTURE_SPEECH_RECOGNITION_VARIANT=cpu` and the model left on `auto`, speech
  showed `installable` with `downloadBytes` 3,745,020,717. The installation
  completed in 143 s and `active.json` names `contentId` `cpu`. The same short
  `zh` recording as for 0.12.0 transcribed in 50.8 s end to end: provenance
  `tea-asr-1.1-mini` / `cpu`, 5 ordered, time-located segments, no warnings.
  Only the `cpu` content's worker was served on loopback, checked against the
  candidate catalog. Device sampling: the speech worker ran on the CPU, with
  no GPU adapter use and 0 % on `nvidia-smi`.
- Full local model check (`verify-release-model-candidate`): required, because
  the speech worker changed (#551). It passed on 2026-12-12 on the
  release-preparation branch (same tree as the source commit) with every
  worker rebuilt from an empty `dist/engines` (`--skip-nx-cache`), in 72
  minutes with the build:
  - OCR: `text-recognition` / `pp-ocrv6-medium` / `directml`, on the dedicated
    GPU;
  - speech: `tea-asr-1.1` / `cuda` on the private fixture, 106 ordered
    segments, normalized output equal to the frozen value, on the dedicated
    GPU;
  - the `cpu` pack: `tea-asr-1.1-mini` / `cpu` on the same fixture, 126 ordered
    segments, on the CPU with no GPU use.
  Evidence `model-probe-evidence.json` (hashes and counts only): SHA-256
  `46782645…`, catalog `52db8c6b…`, source lock `24ea2e09…`.
- Localhost real-engine journeys on the source commit (2026-12-12), with the
  dev host and the local release build of the same tree served on loopback:
  the installation journey on empty app data passed in 4.8 minutes (engines,
  structuring model, first start and restart; installed speech pack `cuda`),
  and the execution journey passed in 9.8 minutes with device sampling beside
  it. OCR reported `pp-ocrv6-medium` / `directml` and ran on the dedicated GPU
  (no integrated-GPU use); speech recognition reported `tea-asr-1.1` / `cuda`
  (the NVIDIA GPU showed up to 67 % use and up to 5 GB more memory during the
  recordings); speaker identification ran on the CPU; structuring reported the
  Ollama model on `cuda`. The capture lifecycle stage (reload and cancel
  during a recording) stopped the speech worker within about 1.4 s of the
  runtime's answer.
- Expected terms (#551) with the real models on 2026-12-12 (`tea-asr-1.1` /
  `cuda`, one transcription per condition; local release build of the same
  tree beside the published 0.12.0 runtime). On the private fixture (about 40
  minutes) both transcription paths complete with 20 expected terms
  (`expectedTermCount` 20): without speakers 96 segments, with speakers 830.
  Without expected terms the result equals 0.12.0's: without speakers the same
  91 segments (start, end and text hash equal); with speakers the same text
  (edit distance 0, 8 speakers) in 803 segments instead of 1,695, the change
  #552 makes. On a meeting recording of about 27 minutes with a human
  transcript (3,084 characters), the character error rate is 0.2844 without
  terms (the same for 0.12.0) and 0.2435 with 20 terms that a script took from
  the human transcript; the terms' 184 occurrences were matched 145 and 162
  times. Speech recognition ran on the dedicated GPU and speaker
  identification on the CPU. Transcripts and terms stayed local; the evidence
  holds numbers and hashes only.
- Consumers (both repin the runtime, the Web Component,
  `@gx-capture/capture-runtime-client`, Python's `capture-runtime-client` and
  `capture-sidecar-launcher` together; neither uses the new optional fields
  yet, and the Workbench sends no `requireSpeechRecognitionGpu`):
  - Cert Prep (`WodenWang820118/cert-prep#180`, closes `#179`, merge commit
    `676e4a92`): the bump workflow now also writes the document-schema digest
    and the test schema (`WodenWang820118/cert-prep#178`); the only fix by
    hand was a handshake test that had the runtime minor written into it.
    `ci:local` passed in full, and the dev-server real-engine smoke against
    the published runtime passed (OCR `directml` on the dedicated GPU, speech
    `tea-asr-1.1-mini` / `cuda`).
  - LAW (`WodenWang820118/gx.law-prep#559`, closes `#558`, merge commit
    `6be5c2ce`): the bump also writes the digest and the schema fixture
    (`WodenWang820118/gx.law-prep#547`); the runtime responses were
    re-recorded from the published 0.13.0 runtime. `ci:local` passed in full,
    and the real OCR check against the published runtime passed (`directml` on
    the dedicated GPU).
  - Both took the schema from the release asset
    `capture-document-v2.schema.json` and compared its SHA-256 with the
    changelog.

## Published: 0.12.0 (minor, changes the contract)

- Published on 2026-12-04 through Route A and then the full route, all on the
  same day. Source commit `a85dc7d6` (merge commit of PR #536); model-source
  tag `capture-runtime-model-sources-v0.12.0` on `7d40d960`; push CI on the
  source commit 47237590750. Package candidate 47240389389 (candidate
  `f86038a7…`, manifest `0c11b86a…`), runtime candidate 47242510430
  (`model-enabled`; candidate `b56f9465…`, manifest `3f8653c0…`), package
  promote 47258589395, runtime promote 47258835815 (`registries`). The
  contract set moves to `dada065e…` and the capture document schema to
  `4fe300bd…`; see the 0.12.0 entry of `CHANGELOG.md`.
- Full route: release candidate 47262154956 (candidate `a8e6d888…`, manifest
  `a5cd12d1…`), dispatched right after Route A while `main` was still the
  source commit. `contract-impact.json` classifies it `breaking` against
  0.11.1, so both consumer gates were pre-run locally with `--skip-checks`
  (both passed) on the candidate members fetched with range requests (about
  290 MB: the Cert Prep gate also reads the OCR worker archive). The consumer
  gates run (47299493291) passed for Cert Prep and LAW, after both consumers
  had merged their migrations. The release promotion (47304802078, `all`)
  passed every job: `v0.12.0` carries the 19 assets and the stable pointer on
  the `release-index` branch names it (release manifest `6fcf8d9d…`).
- `cpu` speech pack evidence: manual transcription on 2026-12-04 (Windows 11)
  against runtime candidate 47242510430. With
  `CAPTURE_SPEECH_RECOGNITION_VARIANT=cpu` and the model left on `auto`, speech
  showed `installable` with `downloadBytes` 3,745,011,879. The installation
  completed in 252 s and `active.json` names `contentId` `cpu`. The same short
  `zh` recording as for 0.11.1 transcribed in 53.7 s end to end: provenance
  `tea-asr-1.1-mini` / `cpu`, 5 ordered, time-located segments, no warnings.
  Only the `cpu` content's worker was served on loopback, checked against the
  candidate catalog.
- Full local model check (`verify-release-model-candidate`): required, because
  the text recognition sources were re-pinned to the 0.12.0 snapshot. It
  passed on 2026-12-04 at the source commit with every worker rebuilt from an
  empty `dist/engines` (`--skip-nx-cache`), in 65 minutes:
  - OCR: `text-recognition` / `pp-ocrv6-medium` / `directml`;
  - speech: `tea-asr-1.1` / `cuda` on the private fixture, 106 ordered segments;
  - the `cpu` pack: `tea-asr-1.1-mini` / `cpu` on the same fixture, 126 ordered
    segments.
  Evidence `model-probe-evidence.json` (hashes and counts only): SHA-256
  `6735770f…`, catalog `21aa978e…`, source lock `e7a6d854…`.
- Consumers (the owner decided each host's handling of captures without text):
  - Cert Prep (`WodenWang820118/cert-prep#175`, closes `#174`): a capture that
    completes without text shows 「沒有辨識到文字。」, makes no questions,
    calls no structuring and offers no retry; a failed capture offers a retry
    only when `error.retryable` allows it (its migration 36 stores the flag).
  - LAW (`WodenWang820118/gx.law-prep#484`, closes `#483`): a blank page is
    read and marked 「沒有文字」 without 重新讀取; a recording part without
    speech adds no lines, and a recording without any speech shows
    「沒有辨識到語音。」.
  - Neither bump workflow updates the pinned capture document schema digest or
    the test fixtures that embed the schema; both were changed by hand after
    the consumers' `ci:local` failed on them. Cert Prep issue #176 and LAW
    issue #485 list the files and track making the bump update them; until
    they are done, update them by hand. Take the schema from the release asset
    `capture-document-v2.schema.json` and compare its SHA-256 with the
    changelog.
  - LAW's runtime responses were re-recorded from the published 0.12.0
    runtime (`node tools/update-capture-version.mts record-runtime`).

## Published: 0.11.1 (patch)

- Published on 2026-12-02 through Route A and then the full route, all on the
  same day. Source commit `5a15c47e` (merge commit of PR #528); model-source tag
  `capture-runtime-model-sources-v0.11.1` on `ff7bf46f`; push CI on the source
  commit 46561956721. Package candidate 46562027525 (candidate `cfec3b5e…`,
  manifest `8c97007d…`), runtime candidate 46564630788 (`model-enabled`;
  candidate `14ed2a4b…`, manifest `d6958458…`), package promote 46788291428,
  runtime promote 46788649818 (`registries`). The contract set (`7802e8b8…`)
  and the document schema (`7d2262f1…`) are unchanged; see the 0.11.1 entry of
  `CHANGELOG.md` for the fixes.
- Full route: release candidate 46791261123 (candidate `ea23100c…`, manifest
  `7a21af97…`) passed every job, `verify-windows-install` included. It was
  dispatched right after Route A, while `main` was still the source commit.
  `contract-impact.json` classifies it `no-impact` against 0.11.0, so the
  consumer gates run (46797999291) dispatched no gate and only wrote the
  ledger. The release promotion (46798195564, `all`) passed every job:
  `v0.11.1` carries the 19 assets, the stable pointer names it (release
  manifest `4fa96f37…`), and `resolve-capture-release --mode stable` reports
  `v0.11.1`, `no-impact`.
- `cpu` speech pack evidence: manual transcription on 2026-12-02 (Windows 11)
  against runtime candidate 46564630788. With
  `CAPTURE_SPEECH_RECOGNITION_VARIANT=cpu` and the model left on `auto`, speech
  showed `installable` with `downloadBytes` 3,745,002,865. The installation
  completed in 195 s and `active.json` names `contentId` `cpu`. A 37.6 s `zh`
  recording transcribed in 33.4 s end to end: provenance `tea-asr-1.1-mini` /
  `cpu`, 5 ordered, time-located segments, no warnings. Only the `cpu`
  content's worker was served on loopback, checked against the candidate
  catalog; the candidate's executable, catalog and CPU archive matched the
  candidate checksums. Downloading the candidate's members over range requests
  failed once overnight on a DNS error and finished on a retry the next morning.
- Full local model check (`verify-release-model-candidate`): required, because
  OCR and speech worker code changed since 0.11.0. It passed on 2026-12-02 at
  the source commit with every worker rebuilt (`--skip-nx-cache`), in 38
  minutes:
  - OCR: `text-recognition` / `pp-ocrv6-medium` / `directml`;
  - speech: `tea-asr-1.1` / `cuda` on the private fixture, 106 ordered segments;
  - the `cpu` pack: `tea-asr-1.1-mini` / `cpu` on the same fixture, 126 ordered
    segments.
  Evidence `model-probe-evidence.json` (hashes and counts only): SHA-256
  `30072101…`, catalog `af5875f7…`, source lock `8de541b6…`.
- Consumers: the `Capture bump` workflows could not open their pull requests,
  because GitHub no longer lets `GITHUB_TOKEN` create them in Cert Prep or LAW
  (2026-12-02).
  - Cert Prep's workflow pushed `bot/capture-bump-0.11.1`; its pull request was
    opened by hand (`WodenWang820118/cert-prep#170`, `pnpm ci:local` passed).
  - LAW's bot commit first failed at the pre-commit hook on the Linux runner,
    which needs the WebKitGTK libraries and the Tauri sidecar placeholders. A
    run from the fixed workflow pushed the branch, and its pull request was
    opened by hand (`WodenWang820118/gx.law-prep#468`).
  - LAW's `ci:local` also needed the bodies its fixture-runtime and Tauri
    tests compare with re-recorded from the published 0.11.1 runtime; only
    the version, the 0.11.1 engine artifacts and the download sizes changed.

## Published: 0.11.0 (minor, changes the contract)

- Published on 2026-11-25 through Route A, and through the full route on
  2026-12-01. Runs: package candidate 45410358031
  (candidate `c47dba7e…`, manifest `e2f712a8…`), runtime candidate 45410943505
  (`model-enabled`; candidate `a3412ba6…`, manifest `71c094bb…`), package promote
  45518586680, runtime promote 45518938013 (`registries`). Source commit
  `29b948d` (merge of PR #495, a merge commit so that the model-source commit
  `76e8df09` stays in `main`'s history).
- Full route: release candidate 45521214727 (candidate `163a11d0…`, manifest
  `8d70d92d…`) passed every job, `verify-windows-install` included. It was
  dispatched right after Route A, while `main` still pointed at the source
  commit, so `main` could take other changes again. On 2026-12-01 the consumer
  gates (run 46545614120) ran against it: Cert Prep (`d23d2e44`, run
  46545716217) and LAW (`d5eef311`, run 46547298325; the classification is
  `breaking`, so LAW's gate is required) both passed. Both gates had been
  pre-run locally with `--skip-checks` on the candidate's files before the
  dispatch, without the CUDA archive. LAW's `main` passed its GitHub CI the same
  day, the first run since its Actions quota renewed. The release promotion (run
  46549548742) then verified the registries, uploaded the assets and the release
  manifest, and moved the stable pointer to `v0.11.0`.
- The gate pre-run needs only part of the candidate artifact (3.9 GB): the
  manifest, the summary, the contracts, the packages, the runtime executable and
  the OCR archive. Copy those members with range requests instead of the whole
  artifact; the two CUDA parts (2.9 GB) are not read by either gate.
- Compatibility: the contract set changes (`7802e8b8…`, was `91ff5ff5…`), so
  `resolve-capture-release` in `route-a` mode reports `manual-review` and
  consumers migrate by hand; see the 0.11.0 entry of `CHANGELOG.md` for the
  changes.
- Model-source snapshot: annotated tag `capture-runtime-model-sources-v0.11.0`
  on `76e8df09`, pushed before the candidates.
- `cpu` speech pack evidence: manual transcription on 2026-11-24 (Windows 11)
  against runtime candidate 45410943505; with
  `CAPTURE_SPEECH_RECOGNITION_VARIANT=cpu` and the model left on `auto`, speech
  showed `installable` with `downloadBytes` 3,744,998,183; the installation
  completed in 287.5 s and `active.json` names `contentId` `cpu`. A 75 s `zh`
  excerpt transcribed in 26.4 s end to end: provenance `tea-asr-1.1-mini` /
  `cpu`, 4 ordered, time-located segments, no warnings.
- Packaged acceptance (#163) against the runtime candidate: OCR and speech
  journeys passed with provenance `pp-ocrv6-medium` / `directml` and
  `tea-asr-1.1` / `cuda`, and cleanup passed. Five pixel comparisons differed
  only in download-size digits, because the worker archives built locally and
  by CI differ in size; the product owner accepted the run, and masking those
  values is #497.
- Consumers: Cert Prep adopted 0.11.0 on 2026-11-25
  (`WodenWang820118/cert-prep#159`). Its first real-engine run on the dev
  server found that Cert's capture event decoder rejected the progress and
  speaker fields the runtime always sends (`pagesDone`, `pagesTotal`,
  `durationMs`, `speaker`, `speakerOverlap`, null included), which its
  `ci:local` fixtures did not carry; `WodenWang820118/cert-prep#160` fixed it
  and added that journey (`cert-prep-e2e:smoke-real-engines-dev-server`). Both
  layers then passed: the dev-server journey (OCR on DirectML, speech
  `tea-asr-1.1-mini` / `cuda`, questions on the Cert-owned Ollama on CUDA) and
  the packaged Capture Workbench smoke on an installed Cert Prep (OCR on
  DirectML, uninstall clean); #476 is closed. LAW adopted 0.11.0
  on 2026-11-26 (`WodenWang820118/gx.law-prep#405`); its installed layer was
  verified on 2026-11-30 (`WodenWang820118/gx.law-prep#435`). Its remaining
  naming work is tracked in #477.

## Published through Route A: 0.10.0 (minor)

- Published on 2026-11-15 through Route A only. Runs: package candidate
  43694978756 (candidate `9340e428…`, manifest `ba85612a…`), runtime candidate
  43695168834 (`model-enabled`; candidate `b11b7bd4…`, manifest `a3a78e61…`),
  package promote 43702784865, runtime promote 43702964332 (`registries`).
  Source commit `b0924a8` (merge of PR #373). The first candidates
  (43682269376 and 43682540780, for `b890158`) were refused by the promotion
  and rebuilt; see the pitfalls.
- No full route: release candidate 43704963630 built the installer and passed
  the cross-framework, runtime-product and model-enabled verifications, but
  `verify-windows-install` fails for this source commit on every run (the
  installed smoke's real app-data guard; see the pitfalls). No consumer gate
  and no release promotion ran. The decision (product owner, 2026-11-15) is to
  leave 0.10.0 as it is and take the full route with the next release.
- Contents: two speech recognition packs (issue #154), the speech recognition
  model chosen apart from the device (issue #273), the runtime-owned built-in
  Ollama port (issue #255, PRs #368 and #369), the release-asset reduction
  (issue #278) and the launcher crate's removal of the group lifecycle (R3).
- Compatibility: contract-set SHA-256 unchanged (`91ff5ff5…`, as in 0.9.0);
  capture document schema unchanged (`5452631c…`). Clients require the same
  runtime minor, so 0.9.x clients refuse a 0.10.0 runtime at the handshake.
  `capture-sidecar-launcher` 0.10.0 removes public API (see the changelog).
- Model-source snapshot `3834db2` (annotated tag
  `capture-runtime-model-sources-v0.10.0`, pushed before the candidates). The
  lock pins the same models as 0.9.0, with the same approval record. OCR
  profile `capture-workbench-ocr-8530e3130b89f10b`.
- Consumers: Cert Prep first (`cert-prep#142`), then LAW
  (`gx.law-prep#382`); both bumped every Capture pin; the contract-set hash
  stays and `resolve-capture-release` reports `no-impact`.
- `cpu` speech pack evidence: manual transcription on 2026-11-15 (Windows 11,
  no GPU override) against runtime candidate 43695168834; the runtime reported
  0.10.0. With `CAPTURE_SPEECH_RECOGNITION_VARIANT=cpu` and the model left on
  `auto`, speech showed `installable` with `downloadBytes` 3,746,379,569; the
  installation completed and `active.json` names `contentId` `cpu` (993 s with
  every download in the first run against the superseded candidate
  43682540780, 97 s here with the model files restored from the engine cache).
  A 75 s `zh` excerpt transcribed in 55.2 s end to end (model load 10.6 s,
  transcription 21.1 s, aligner load 4.5 s, alignment 11.0 s): provenance
  `tea-asr-1.1-mini` / `cpu`, 4 ordered, time-located segments, no warnings.

### Two speech recognition packs

- What changes: a full release publishes 19 assets instead of 0.9.0's 28: the
  per-asset `.sha256` files and the size report are gone, and the new
  `capture-engine-speech-recognition-cpu-<version>-windows-x64.zip` and its
  `-files.json` make four `*-files.json`; the Route A runtime release gains the
  same two. The contract set and the capture document schema do not change.
- Hosts, when they bump:
  - LAW: its catalog reader must read `contents` first (the LAW change that
    walks `requirement.contents[].artifacts`). Without it, staging and
    `release-desktop` throw "Invalid Capture engine requirement." It must be
    on LAW `main` before the release candidate's consumer gate pre-run.
  - Cert Prep: only the usual pin bump.
  - A host that sets `CAPTURE_SPEECH_RECOGNITION_MODEL=tea-asr-1.1` on machines
    without the NVIDIA driver also sets `CAPTURE_SPEECH_RECOGNITION_VARIANT=cuda`
    before installing, or its captures fail with `requirement_unavailable`.
- Users: on a machine without the driver the speech reinstall after the bump
  downloads about 3.72 GB instead of about 10.5 GB, and transcripts report
  `tea-asr-1.1-mini` / `cpu`. Mini and aligner files already in the engine
  cache are restored without downloading. Hosts that show `downloadBytes` need
  no change.
- Release evidence for the `cpu` pack (product owner, 2026-11-11): one manual
  transcription with TEA-ASR-1.1-mini on the CPU, recorded in the release's
  section above. The model-source lock and the frozen private
  fixture stay `tea-asr-1.1` / `cuda`. With the machine-wide cache seeded from
  the runtime candidate, no loopback mirror is needed. Steps, with the runtime
  candidate's `runtime` directory or a local `build-release-artifacts` output:
  1. Skip this step when the cache is seeded. Otherwise serve the engine
     archives over a loopback mirror (for example
     `python -m http.server 8765 --bind 127.0.0.1` in that directory).
  2. Start `capture-runtime-x86_64-pc-windows-msvc.exe serve --port <P>` with
     `CAPTURE_SPEECH_RECOGNITION_VARIANT=cpu`, a short `CAPTURE_APP_DATA_DIR`,
     `CAPTURE_PORT=<P>`, `CAPTURE_API_TOKEN` and
     `CAPTURE_STRUCTURING_PROVIDER=host` (the default provider is Ollama). For
     a mirror run only, also set `CAPTURE_SMOKE_WORKER_MIRROR_OPT_IN=1` and
     `CAPTURE_SMOKE_WORKER_MIRROR_URL=http://127.0.0.1:8765`. A
     hand-built environment must keep `USERNAME`: PyTorch reads the user name
     while the model loads, and without it the capture fails with
     `session_failed` at `speech-model-load-cpu-failed-oserror`.
  3. `GET /v2/runtime/requirements` shows speech `installable` with
     `downloadBytes` about 3.72e9. Install it with
     `POST /v2/runtime/installations` and wait for `completed`; the
     requirement's `active.json` names `contentId` `cpu`.
  4. Transcribe a short recording through the Python client and check
     provenance `tea-asr-1.1-mini` / `cpu`.
  5. Record the date, runtime version, candidate run, `downloadBytes`, the
     elapsed time and the provenance. Never record the recording, its name or
     its transcript.
  The `auto` choice is covered by the same run with the variant forced to
  `cpu` plus the unit tests of the driver check; no machine without a driver is
  needed (product owner, 2026-11-11).

## Published: 0.9.0 (minor)

- Published on 2026-11-03 through Route A (issue #181), then the full route
  (issue #237): release candidate 41649253900 (candidate `bc3a03ef…`, manifest
  `f7ff7286…`), consumer gates 41659676388 (the first run, 41652701739, failed
  on LAW's e2e web-server timeout, fixed in `gx.law-prep#339`), release promotion
  41666190542 (`all`); release manifest `a5e9a77f…`. Route A runs: package
  candidate 41603006054 (candidate `dbf64d07…`, manifest `5160231a…`), runtime
  candidate 41603269848 (`model-enabled`; candidate `c064d8d4…`, manifest
  `2e924341…`), package promote 41605327337, runtime promote 41605563992
  (`registries`). Source commit `c030eb4` (merge of PR #231).
- Contents: download size and downloaded bytes (PR #141), resumable engine
  downloads (PR #151), uninstalling an engine (PR #145), page and recording
  progress (PR #148), the TypeScript client reading raw captures again
  (PR #229), the optional Taiwan speech pack (PR #123), Japanese kanji forms in
  Japanese transcripts, and Angular `^22.0.0` ranges for the Web Component's
  compiler and elements (PR #195). The desktop installer includes UI phase 2
  (PR #149). No Java SDK.
- Breaking for clients: contract-set SHA-256 `91ff5ff5…` (0.8.0: `664b2b32…`).
  0.8.x clients reject the new response fields
  (`RuntimeRequirementV2.downloadBytes`, `RuntimeInstallationV2.downloadBytes`
  and `downloadedBytes`, `CaptureOperationV2.pagesTotal`, `pagesDone`,
  `durationMs` and `coveredUntilMs`), besides the handshake's minor and
  contract-set checks. Capture document schema unchanged (`5452631c…`).
- Model-source snapshot `e2c41ae` (annotated tag
  `capture-runtime-model-sources-v0.9.0`, pushed before the candidates). The
  lock pins the same models as 0.8.0, with the same approval record. OCR
  profile `capture-workbench-ocr-8a80b428fa4968ac`.
- Consumers: Cert Prep first, then LAW; both bump every Capture pin, the
  contract-set hash and tests that quote runtime minor 8 (see the changelog).

## Published: 0.8.0 (minor)

- Published on 2026-10-31 through Route A. Runs: package candidate
  41181447228, runtime candidate 41181635905 (`model-enabled`), package promote
  41183372874, runtime promote 41183508942 (`registries`). Source commit
  `97bb151` (merge of PR #116). The full route followed on 2026-11-02 at
  `cdbee11`: release candidate 41185624191, release promotion 41411635581.
  0.8.0 is the last release with a Java SDK on Maven.
- A host can name the language spoken in an audio capture
  (`StartCaptureV2.spokenLanguage`, PR #115), and deleting a capture deletes its
  uploaded source (PR #114). The owner approved the release on 2026-10-31.
- Measured with this source: on a 45-minute JLPT N1 listening test (RTX 4060),
  the speech worker with `ja` covered 87.2% of the official script in order,
  against 77.9% with the default Chinese, in 350 s instead of 385 s.
- Breaking for clients: contract-set SHA-256 `664b2b32…` (0.7.x: `60c62267…`).
  Capture document schema unchanged (`5452631c…`). Model-source snapshot
  `b4b62e3` (annotated tag `capture-runtime-model-sources-v0.8.0`). The lock
  pins the same models as 0.7.2, with the same approval record. OCR profile
  `capture-workbench-ocr-cea24c3eb2bcce57`.
- Consumers: Cert Prep migrates first and sends `ja` for Japanese audio; LAW
  then bumps `apps/law-prep-ai-service/src/app/capture_version.py` and its test
  samples. LAW does not need `spokenLanguage`.

## Published through Route A: 0.7.2 (patch)

- Published on 2026-10-26 through Route A only. Runs: package candidate
  40245444531, runtime candidate 40245677878, package promote 40246889088,
  runtime promote 40247082290. Source commit `d600d42` (merge of PR #111).

- Speed, progress and a desktop GPU switch (see the changelog). Measured on an
  RTX 4060 Laptop (8 GB) with locally built 0.7.2 workers installed through the
  runtime API from a local catalog:
  - speech: a 30 s clip 24 s first, then 6 s (0.7.1: 21-29 s each); a 40-minute
    streaming capture 339 s (0.7.1: 819 s); the private fixture's normalized
    output hash is unchanged (`73cd4c6c…`), 538 s -> 325 s one-shot;
  - OCR: 7 inputs x 3 in 211.8 s one-shot vs 140.8 s with the warm worker, same
    text; a 1654 x 2339 PNG 23-25 s -> 8 s (no 2x enlargement above 1024 px).
- New host settings: `CAPTURE_SPEECH_WORKER_IDLE_SECONDS` (300) and
  `CAPTURE_OCR_WORKER_IDLE_SECONDS` (120); 0 restores a worker per capture.
  The desktop app writes `speech-gpu-settings.json` and passes
  the speech GPU preference to the runtime.
- Compatible with 0.7.x clients. Contract-set SHA-256 unchanged (`60c62267…`);
  capture document schema unchanged (`5452631c…`). Model-source snapshot
  `954f19f` (annotated tag `capture-runtime-model-sources-v0.7.2`). The lock
  pins the same models as 0.7.1; its approval record is the owner's of
  2026-10-25 for the M4A private fixture (PR #108). OCR profile
  `capture-workbench-ocr-cdfec152f8131864`.
- Known limitations: a 12 MP photo peaks at about 7.9 GB of DirectML memory on
  a fresh OCR worker, so it can fail on a busy 8 GB GPU (capping the detector's
  input would change the OCR profile); the 0.7.1 OCR worker failed 2 of about
  60 one-shot runs (`ocr_worker_failed`), cause unproven.

## Published through Route A: 0.7.1 (patch)

- Published on 2026-10-25 through Route A only: npm, Maven, PyPI, crates.io and
  GitHub release `v0.7.1` (runtime exe `40e7eb74…`). Source commit `ce47d89`
  (merge of PR #107). Runs: package candidate 40168256301, runtime candidate
  40168394199 (`model-enabled`), package promote 40173058964, runtime promote
  40173207862 (`registries`).
- Consumers on 0.7.1: Cert Prep (PR #47) and LAW (PR #209); LAW's ASR E2E passed
  three plain and one speakers recording.
- Full route not finished: release candidate 40183828977 passed (after PR #109
  fixed the size checker); consumer gates 40185196544 ran Cert Prep's gate, but
  LAW's gate could not start because gx.law-prep had used its GitHub Actions
  budget (it resets on 2026-11-01). The full route moves to 0.7.2.
- 0.7.0 could not be used from a host. LAW found `GET /v2/runtime/requirements`
  answering 500. Driving the published runtime through the API with the
  published Python client then found three more defects; all four are fixed
  here (see the changelog):
  - the parted speech worker cannot be described by the artifact descriptor;
  - workers lacked `USERNAME`;
  - a blocked stdin read in the worker server stalled model loading;
  - an install beyond MAX_PATH failed only after the downloads.
- Verified before release:
  - The fixed runtime, with the published 0.7.0 catalog and workers, lists its
    requirements, installs speech recognition (140 s) and speaker
    identification (109 s) from the release assets and Hugging Face, and
    transcribes a 30 s recording on CUDA with `tea-asr-1.1`.
  - Locally built 0.7.1 workers, run through the runtime's `WorkerClient` as a
    capture with speakers does, load and transcribe instead of hanging.
- Compatible with 0.7.x clients. Contract-set SHA-256 unchanged (`60c62267…`);
  capture document schema unchanged (`5452631c…`). Model-source snapshot
  `61c7ecd` (annotated tag `capture-runtime-model-sources-v0.7.1`). The lock
  pins the same models as 0.7.0, and its approval record is unchanged. OCR
  profile `capture-workbench-ocr-e012547f1f9da4da`.
- Hosts: keep `CAPTURE_APP_DATA_DIR` to about 130 characters. The speech
  worker's longest DLL path is 78 characters below its install folder.
- The private speech reference fixture's expected output hash was still Whisper's in
  0.7.1. After the release it was frozen on the owner's 40-minute M4A interview,
  which replaced the missing MP3 (see the speech recognition decision); that
  change shipped in 0.7.2 (PR #108).

## Published through Route A: 0.7.0 (minor, breaking)

- Published on 2026-10-25 through Route A only: npm, Maven, PyPI, crates.io and
  GitHub release `v0.7.0` (runtime exe `0fefcce9…`; speech recognition worker
  as parts `.001`/`.002`, diarization, OCR). Not usable from a host; see 0.7.1.
- Runs: package candidate 40153882801, runtime candidate 40154057525
  (`model-enabled`), package promote 40155316510, runtime promote 40155490467
  (`registries`). Source commit `cd3c805` (merge of PR #106).
- 0.6.3 is published (GitHub release `v0.6.3`, 2026-10-16).
- Speech recognition: TEA-ASR-1.1 (CUDA) / TEA-ASR-1.1-mini (CPU) with
  Qwen3-ForcedAligner-0.6B under the renamed requirement `speech-recognition`
  (was `whisper-primary`; see `.agents/DECISIONS/speech-recognition-tea-asr.md`).
- Speaker diarization: NVIDIA Nemotron-3-Diarization (OpenMDW-1.1), revision
  `f667ed73aee57d40cc39428eb768b4fd87a0a29e`, Transformers 5.20.2, CPU PyTorch.
- Worker archives: speech recognition about 2.95 GB (CUDA PyTorch), published
  as parts `.001`, `.002` under 2 GB each; diarization about 315 MB. The size
  budgets cover only the runtime executable and the NSIS installer, which hold
  no worker, so they are unchanged.
- Breaking: contract-set SHA-256 `60c62267…` (0.6.3: `fc8a994e…`). Consumers
  (Cert Prep; LAW's Java engine and AI service) change `whisper-primary` to
  `speech-recognition` with the version bump.
- Model-source snapshot `d4b95bf` (annotated tag
  `capture-runtime-model-sources-v0.7.0`). The lock (34 files, about 7.5 GB)
  was approved by the owner on 2026-10-25. OCR profile
  `capture-workbench-ocr-7680a930bb89b381`.

## Published: 0.6.3 (patch, Route A then full route)

- Published on 2026-10-16 through Route A first: npm, Maven, PyPI, crates.io
  and GitHub release `v0.6.3` (runtime exe `3b96746c…`, OCR, rebuilt Whisper
  and diarization engine zips). The full publish below followed the same day.
- Fixes the two transcription defects the 0.6.2 consumer checks found
  (PR #96): Whisper's voice activity filter kept a click as speech, so a
  silent window yielded "You" and, with speakers, a word was timed at 0:00.
  The filter now ignores sounds shorter than 250 ms. Verified before release
  in a packaged Whisper engine installed through the runtime's install path.
- Compatible with 0.6.x clients. Contract-set SHA-256 unchanged
  (`fc8a994e…`). Model-source snapshot `d16effb` (annotated tag
  `capture-runtime-model-sources-v0.6.3`). OCR profile
  `capture-workbench-ocr-1f5dcb0f58337c71`. Source commit `2a117cc` (merge
  of PR #97).
- Runs: package candidate 38711240238, runtime candidate 38711539283
  (`model-enabled`), package promote 38830211377, runtime promote
  38830349779 (`registries`: crate, PyPI, tag and GitHub release). Consumer
  gates and the full publish were not run, for the reason given under 0.6.1.
- The runtime candidate artifact is about 620 MB; `gh run download` failed
  on dropped connections. A resumable download of the artifact's signed URL
  (fresh URL per resume) worked.
- Consumers moved: Cert Prep PR #43 and LAW PR #117. Each was checked against
  the published runtime (CUDA), and all runs passed:
  - Capture directly: the 40-minute phone interview 3 times (675 to 682
    segments, about 2 minutes each) and once with speakers (1033 seconds); no
    text before the first speech at 3:07, and the first word with speakers at
    4:42.93 with a speaker.
  - Cert Prep, through its backend Capture adapter: a PDF page, a JPEG and a
    short Chinese recording, 10 times each; then the interview 3 times.
  - LAW, through its engine and AI service: the PDF and JPEG 10 times each;
    the interview 3 times (83-84 lines from 3:07) and once with speakers
    (992 seconds).
  - No hallucination-like text ("You", "Thank you", subscribe or subtitle
    outros) in any saved output.
- Release candidate 38842806012 passed (candidate `792c521c…`, manifest
  `9feca0b1…`, contract impact `breaking` against 0.5.1), including the
  model-enabled runtime and Windows install verification. Both consumer
  gates passed a local full pre-run (2026-10-16): Cert Prep on `main`
  (`8ff4ef0`, 8 checks) and LAW on `feat/legal-ontology-hybrid` (`f4db1a7`,
  9 checks). LAW then merged `feat/legal-ontology-hybrid` into `main`
  (PR #118, `c3a7bdf`, tree identical to `f4db1a7`), so LAW `main` carries
  0.6.3. Consumer gates run 38846795348 passed (ledger verdict `passed`):
  Cert Prep run 38846826555 on `8ff4ef0` and LAW run 38847285881 on
  `c3a7bdf`.
- Full publish: release-promote run 38849532005 (`publication_scope=all`)
  passed every job: registries re-verified, tag, GitHub release with the
  desktop installer `Capture.Workbench_0.6.3_x64-setup.exe` (26 assets),
  stable pointer and promotion ledger. The pointer lives on the protected
  `release-index` branch, not `main`: `836ced2` points stable at `v0.6.3`
  with manifest `7154f54d…`, which matches the published
  `capture-release-manifest-v1.json`.

## Published through Route A: 0.6.2 (patch)

- Published on 2026-10-15 through Route A only, like 0.6.1: npm, Maven,
  PyPI, crates.io and GitHub release `v0.6.2` (runtime exe `82ea45a2…`, OCR,
  rebuilt Whisper and diarization engine zips). `release-index/stable.json`
  still points at `v0.5.1`, and no desktop installer is published for 0.6.x.
- Fixes recording transcription (PR #93):
  - The progressive decoder kept frame padding.
  - A silent first five minutes failed a capture.
  - Overlapping windows doubled sentences.
  - Speaker runs had a fixed 15-minute limit.
  - It also accepts any recording FFmpeg decodes, and Capture Workbench
    shows a transcript beside its recording.
  - The window merging and the checkpoint rule run in the Whisper worker,
    so the runtime candidate rebuilt `capture-engine-whisper`.
- Compatible with 0.6.x clients. Contract-set SHA-256 unchanged
  (`fc8a994e…`). Model-source snapshot `abe8b55` (annotated tag
  `capture-runtime-model-sources-v0.6.2`). OCR profile
  `capture-workbench-ocr-5b63d123f524e4b1`. Source commit `251cdb9` (merge
  of PR #94).
- Runs: package candidate 38684265560, runtime candidate 38684516941
  (`model-enabled`), package promote 38686114774, runtime promote
  38686311532 (`registries`: crate, PyPI, tag and GitHub release). Consumer
  gates and the full publish were not run, for the reason given under 0.6.1.
- Consumers moved: Cert Prep PR #43 and LAW PR #117 (LAW's recording
  transcription, on `feat/legal-ontology-hybrid`). Each was checked against
  the published runtime (CUDA), and all runs passed:
  - Cert Prep, through its backend Capture adapter: a PDF page, a JPEG and a
    short Chinese recording, 10 times each; then a 40-minute phone interview
    (M4A) 3 times, with 677 to 687 segments in 104 to 110 seconds.
  - LAW, through its engine and AI service: the PDF and JPEG 10 times each;
    the interview 3 times (82 lines, 115 to 124 seconds) and once with
    speakers (996 seconds; on 0.6.0 the whole interview with speakers failed
    at the 15-minute limit).
- Those checks found two transcription defects (a hallucinated "You" after a
  silent opening, a word with speakers timed at 0:00); 0.6.3 fixed both.

## Published through Route A: 0.6.1 (patch)

- Published on 2026-10-14 through Route A only, like 0.6.0: npm, Maven,
  PyPI, crates.io and GitHub release `v0.6.1` (runtime exe `6b9f33f4…`, OCR,
  Whisper and diarization engine zips). `release-index/stable.json` still
  points at `v0.5.1`, and no desktop installer is published for 0.6.x.
- One fix: each OCR model profiles under its own ONNX Runtime prefix, so GPU
  OCR no longer fails about half the time with `ocr_worker_failed` (PR #90).
- Clients still require the exact runtime version, so consumers move to 0.6.1
  clients; the contract-set SHA-256 is unchanged (`fc8a994e…`). Model-source
  source snapshot `10524f9` (annotated tag `capture-runtime-model-sources-v0.6.1`).
  OCR profile `capture-workbench-ocr-be5a35092b5cc3be`. Source commit
  `90b386f` (merge of PR #91).
- Runs: package candidate 38558758781, runtime candidate 38559118888 (both
  `model-enabled`), package promote 38561146766, runtime promote 38561502678
  (`github-release`) then 38562351390 (`registries`, which publishes PyPI and
  the crate; use `registries` the first time). Release candidate 38567018276
  passed; consumer gates and the full publish were not run.
- Consumers moved: Cert Prep `main` (PR #42) and LAW
  `feat/legal-ontology-hybrid` (PR #116). Before merging, each ran OCR (a PDF
  page and a JPEG) and ASR (a short Chinese recording) 10 times in a row
  against the published runtime, and all runs passed. Cert Prep went through
  its backend Capture adapter and LAW through its AI service OCR endpoint;
  LAW has no ASR path yet, so its ASR runs went straight to the runtime.
- Why the full route stopped: a release candidate's contract impact is
  measured against the stable pointer (0.5.1), so 0.6.x is `breaking` and the
  LAW gate is required. The gate runs on LAW `main`, which still pins 0.5.1;
  LAW's 0.6.x adoption lived on `feat/legal-ontology-hybrid` until 0.6.3.
- Observed: an audio capture's event stream reports `completed` about half a
  second before `GET /v2/captures/{id}` does, and `get_raw` answers
  `raw_unavailable` in between. Poll the operation before reading results.

## Published through Route A: 0.6.0

- Published on 2026-10-14 through Route A only (no consumer gates, desktop
  installer or stable pointer). The notes below describe how it was prepared.
- Incompatible with 0.5.x. Contract-set SHA-256
  `fc8a994e5a2a822376821da277e949eb203df9223977da4db4cdc7ab29724523`; the set no
  longer carries the release version, so the version bump did not change it.
- Model-source snapshot `99bfd21` (annotated tag
  `capture-runtime-model-sources-v0.6.0`). OCR profile
  `capture-workbench-ocr-09c2568f8a130abe`: the profile still carries the
  release version, so its id changes with every release.
- The lock has four units: the OCR unit, `speech-recognition` (until 0.6.3:
  `whisper-primary`), and the optional
  `speaker-diarization` (worker archive about 272 MB, models from
  `gx-capture/capture-model-sources`) and `vertical-japanese-reader` (models
  only, no worker archive).

## Workflow map

| Stage             | Workflow                                          | Produces                                                            |
| ----------------- | ------------------------------------------------- | ------------------------------------------------------------------- |
| Package candidate | `package-candidate.yml`                           | npm/PyPI/crate candidate bytes                                      |
| Runtime candidate | `runtime-candidate.yml`                           | runtime exe, engine zips, catalog                                   |
| Route A publish   | `package-promote.yml`, then `runtime-promote.yml` | registries, runtime seed GitHub release                             |
| Release candidate | `release-candidate.yml`                           | desktop installer + full candidate                                  |
| Consumer gates    | `consumer-gates.yml`                              | gate ledger; dispatches Cert/LAW gates unless `no-impact`           |
| Full publish      | `release-promote.yml`                             | re-verified registries, tag, desktop assets, stable pointer, ledger |

Route A alone publishes the libraries and runtime. A runtime candidate built
from a source commit before this change cannot be published with the current
tooling; rebuild the runtime candidate. The full route reuses the Route A
candidate runs at the same source commit and is required for the desktop
installer and the stable pointer. Every publish step is idempotent:
npm and crates.io compare remote bytes, PyPI uses `skip-existing`, and
`tools/create-github-release.ts` keeps runtime seed assets and uploads only
missing ones.

The package and runtime candidates run at the same time: the runtime
candidate is dispatched with the package run's ID and binds the package bytes
only at assembly, after that run has succeeded. The release candidate reads
only the two candidates, no promotion run, so it runs beside Route A.

- Contract impact: the release candidate classifies its contracts against the
  stable release (`tools/contract-impact.ts`): `no-impact`, `additive`,
  `breaking` or `manual-review`, the last for any change it cannot place.
  `.github/consumer-gates.json` lists the gates: Cert Prep and LAW are both
  required whenever the classification is not `no-impact` (and neither when it
  is `no-impact`).
- `release-tag-audit.yml` audits every pushed `v*` tag against its candidate, release and
  registries. `release-supersede.yml` marks a defective tag superseded in
  `release-index/releases.json` and moves the stable pointer to a known-good
  replacement; its assets stay, and the defective release's notes get a
  warning footer.

## Manual runtime targets (not run by CI)

No workflow runs these `capture-runtime` targets. They are kept as tools for a
person:

- `verify-speech-recognition-worker` probes the locally built CUDA speech
  worker (`dist/workers/capture-engine-speech-recognition/`) with
  `scripts/probe_packaged_worker.py`. CI probes only the diarization and CPU
  speech workers. Run it after `build-speech-recognition-worker` when the CUDA
  worker's dependencies or its PyInstaller spec change.
- `generate-speech-recognition-preflight-catalog` and
  `verify-speech-recognition-preflight` are the way to freeze the private
  speech fixture again when the private recording or the speech model changes.
  They accept only a model-source lock whose approval is `blocked` with the
  single pending-freeze blocker (`PENDING_SPEECH_FREEZE_BLOCKER` in
  `scripts/model_source_lock.py`) and whose `speech-recognition` fixture has no expected
  model, device or output hash. On the approved lock they stop with an error;
  that is intended. Procedure: put the lock in that blocked state, run the
  preflight twice with the private recording (`--private-speech-fixture`),
  compare the two evidence files (they hold hashes, provenance and segment
  bounds, never the audio path or the transcript), then write the frozen
  model, device and normalized output hash into the lock and approve it.

## GitHub Release assets

From 0.10.0, a full release publishes 19 assets:

- Runtime: `capture-runtime-x86_64-pc-windows-msvc.exe`, `capture-runtime-manifest.json`, `capture-document-v2.schema.json`.
- Engines: `capture-engine-catalog.json`; each worker archive (the CUDA speech recognition worker is `capture-engine-speech-recognition-<version>-windows-x64.zip.001` and `.zip.002`, the CPU one is the single `capture-engine-speech-recognition-cpu-<version>-windows-x64.zip`); and the four `*-files.json` manifests (OCR, speech recognition, CPU speech recognition, diarization).
- Desktop: `Capture.Workbench_<version>_x64-setup.exe`.
- Evidence: `candidate-manifest.json`, `capture-runtime-candidate-manifest.json` (the Route A seed), `capture-contract-snapshot.json`, `capture-release-manifest-v2.json`, and `capture-release-manifest-v2.json.sha256`.

GitHub also attaches the source zip and tarball. A release keeps the assets it was published with. `tools/resolve-capture-release.ts` checks the release-manifest bytes against `release-index/stable.json` `manifestSha256` and the attestation. That check holds whether or not the release also carries per-asset `.sha256` files.

Check a new release like this:

- The executable and schema bytes match `capture-runtime-manifest.json` (`sha256`, `schemaSha256`).
- Each engine archive, split part, and `*-files.json` matches
  `capture-engine-catalog.json`, and a new model-enabled release's
  `speech-recognition` requirement must use `contents` with exactly `cuda` and
  `cpu`. Two checks verify this on the local release output, before
  publication; neither reads the published GitHub assets:
  - `capture-runtime:build-release-artifacts`
    (`packages/capture-runtime/src/capture_runtime/release.py`) validates the
    local engine directory: every delivery of every requirement is complete;
    each worker archive and part matches the catalog's size and sha256 and
    has exactly one matching `*-files.json`, equal to the archive's inner
    manifest; and the directory holds no uncatalogued archive or manifest.
  - `capture-runtime:local-release-consumer-smoke`
    (`tools/local-release-consumer-smoke.ts`, catalog shapes tested in
    `tools/release/engine-catalog-parts.test.ts`) verifies the local release
    directory and then a copy downloaded from a loopback mirror: each worker
    archive, its parts and its `*-files.json` manifest against the catalog
    digests. It also requires exactly the canonical asset names: a missing or
    extra file fails it. After readiness, the digest in the runtime's contract
    index and the SHA-256 of the bundle it serves under that digest must equal
    this checkout's `contract-set.sha256`, so run it from the checkout that
    built the release, also with `--runtime-dir` and `--version`.
  - Both, and the model-candidate verifier, reject a legacy or single-content
    speech requirement.
  - Re-checking a published legacy release (up to 0.9.0) still works, and each
    check that reads both shapes proves only its own part. The practical
    installed OCR rehearsal (`practical-installed-ocr.ts`), given a runtime
    release directory, checks its executable, manifest and schema and
    verifies the bytes of the OCR worker the installer selected, not every
    content's archive or manifest. The
    real-media smoke only requires each delivery of the embedded catalog to be
    complete (worker artifacts and model files listed, no unavailable reason);
    it reads no archive bytes. The tag audit (`audit-release-tag.ts`),
    `resolve-capture-release.ts` and `verify-release-candidate.ts` do not read
    the speech requirement's shape. The model-candidate verifier
    (`verify_release_model_candidate.py`) requires the two packs explicitly
    and installs both (below).
  - When the full local model check (`pnpm nx run
    capture-runtime:verify-release-model-candidate`) is required: whenever
    `release-model-source-lock.json`, an engine worker or a model delivery
    differs from the last published release (compare those files and the
    engine catalogue against the last release tag). 0.11.0 is such a release:
    the text recognition sources were re-committed and re-pinned. Otherwise
    the check is an optional diagnostic. Record its evidence file
    (`dist/candidate/model-probe-evidence.json`: hashes and counts only)
    beside the manual CPU transcription below.
  - `verify_release_model_candidate.py` compares model deliveries with the
    source lock: both speech contents carry exactly the lock's
    `speech-recognition` files (mini and the aligner), with the same bytes and
    sha256. TEA-ASR-1.1 is the lock's optional models-only unit
    `speech-recognition-high-accuracy` (#274); `model_source_lock.py
    validate` refuses a model file of one speech unit in the other, and the
    catalog lists the unit right after `speech-recognition`, in the lock's
    order (the candidate workflow compares the two orders).
  - `verify_release_model_candidate.py` runs both packs. It installs `cuda`
    whatever the machine's driver, transcribes the private fixture with the
    pack alone and requires `tea-asr-1.1-mini` / `cuda` (no transcript frozen),
    then installs `speech-recognition-high-accuracy` and checks the frozen
    private fixture (`tea-asr-1.1` / `cuda`). It then installs the candidate's own `cpu` archive and model subset in a
    second install root, probes it and transcribes the same private audio,
    requiring `tea-asr-1.1-mini` / `cpu`, a non-empty transcript and ordered
    segments; no transcript is frozen for this pack, and the evidence keeps
    only hashes and counts. On the CPU this pass can take far longer than
    the CUDA one (its run timeout is 3 hours).
  - Run locally, the verifier and its speech preflight keep their work
    directory (the OCR, `cuda` and `cpu` installs and a copy of the private
    recording) as a fresh `model-candidate-<time>` / `model-preflight-<time>`
    tree under `.kept-run-trees` beside the checkout and print its path;
    remove it when the machine is idle with
    `pnpm run kept-run-trees -- --remove <path>`. On a GitHub runner
    it is a temporary directory, deleted at the end.
  - Smokes whose oracle is `tea-asr-1.1` / `cuda` install the optional unit: the real-media smoke installs
    `speech-recognition-high-accuracy` after `speech-recognition`, and the
    progressive audio oracle installs it when
    `CAPTURE_REAL_ENGINES_HIGH_ACCURACY_SPEECH=1` (otherwise it expects
    `tea-asr-1.1-mini`). The real-media smoke sets
    `CAPTURE_SPEECH_RECOGNITION_VARIANT=cuda`; the oracle passes on the pack it
    selected, and refuses the unit on the `cpu` pack. The ambient-environment
    check in `release-candidate.yml` rejects any
    `CAPTURE_SPEECH_RECOGNITION_*` variable.
- Every runtime, engine, and desktop asset matches `releaseAssets` in `capture-release-manifest-v2.json` (size and SHA-256). Published v1 releases keep their original asset list and bytes.
- That manifest's digest is recorded in `capture-release-manifest-v2.json.sha256` and `release-index/stable.json` `manifestSha256`.

For local checks, the application-level journeys with real engines run on the
dev server: `pnpm nx run capture-workbench-e2e:smoke-real-engines-installation` on an empty app data after a change to
installation, the engine catalog, a worker or a model delivery, and before a
release; `pnpm nx run capture-workbench-e2e:smoke-real-engines-execution` on the app data an installation journey of
the same build left, for every runtime or UI fix and before a release (it
checks that the installed engines match this build and never installs). A
change to code or data that a worker packages changes that worker's archive,
so the execution journey then needs a new installation journey first; other
runtime changes leave the archives byte-identical (#478). A
Desktop App run is only for WebView2 behaviour, native dialogs, drag and drop of
native paths, the installer, process cleanup on exit and pixel baselines.

The packaging budget still fails the release candidate when a measured size exceeds its budget. The size report is the CI artifact `capture-size-report-<version>-<run>`. It is not one of the 19 release assets.

Candidate checksums stay inside the candidate artifact and are not release assets: `checksums/*.sha256`, `candidate-manifest.json.sha256`, and the same files on the package and runtime candidates. They are the expected digests recorded before the release manifest exists.

## Procedure

1. Check that nothing blocks the release: run
   `pnpm run release-blockers:check -- --issue <n>` with the number of the open
   `release` tracking issue and an authenticated `gh`, and stop when it fails.
   It fails on an open blocker of the tracking issue, on open issues of one
   `core:` label outside its epic, on a `runtime` issue without a core label,
   and on a core bug that does not block the release. To leave an issue out of
   the core checks, list `- #123: reason` under `## 不納入的理由` in the
   tracking issue body; an open blocker cannot be left out.
2. Merge the release source to `main` and wait for **push** CI on that commit
   (`ci.yml`), whose `installer` job includes the release-mode installed smoke
   (`installed-nsis-smoke.ts --release`). To pre-flight a branch before
   merging, dispatch `ci.yml` (`workflow_dispatch`), which runs only
   `installer`. Release candidates verify the `push` run on `main` with
   `tools/verify-main-ci.ts` (never a `workflow_dispatch` run). `ci.yml` skips
   commits that change only Markdown or `.agents/`, so name the latest `main`
   commit that changed code.
3. For releases that change speech recognition, run the
   [comparison with the last release](verification-evidence.md#verification)
   before dispatching candidates. Dispatch `package-candidate.yml` for the
   exact commit and find the run that dispatch created: the newest listed run
   can still be an older one until GitHub lists the new run, so take only a
   run newer than every run before the dispatch, dispatched on the source
   commit, and stop if there is more than one:

   ```bash
   sha=<release-source commit>; version=<version>
   before="$(gh run list --workflow package-candidate.yml --limit 50 --json databaseId --jq 'map(.databaseId) | max // 0')"
   gh workflow run package-candidate.yml --ref main -f version="$version" -f commit_sha="$sha"
   until package_runs="$(gh run list --workflow package-candidate.yml --event workflow_dispatch --commit "$sha" --limit 20 --json databaseId,headSha,event \
       --jq "map(select(.databaseId > $before and .headSha == \"$sha\" and .event == \"workflow_dispatch\") | .databaseId) | join(\" \")")" &&
     [ -n "$package_runs" ]; do sleep 5; done
   [ "$(wc -w <<< "$package_runs")" -eq 1 ] && echo "package_candidate_run_id=$package_runs"
   ```

   Then dispatch `runtime-candidate.yml` at once with that
   `package_candidate_run_id`; the package run may still be running. Before
   its build the runtime job refuses a run that is not a dispatched
   `package-candidate.yml` run on `commit_sha` or that has already failed. The
   runtime build does not read the package bytes: only before assembly does
   the runtime job wait for the package run to succeed, download its artifact,
   confirm that the run is still the successful attempt it waited for (a
   re-run fails the runtime candidate), verify the artifact
   (`verify-package-candidate.ts --require-evidence`), and bind that
   `candidateId` and manifest SHA-256 into the runtime candidate. A failed
   package run fails the runtime candidate; dispatch both again. The runtime
   run's job summary lists the run ID, `candidateId` and
   `candidate-manifest.json` SHA-256 of both candidates: record them.
4. As soon as the runtime candidate has succeeded, dispatch
   `release-candidate.yml` with both candidates' values and the
   `release_mode` recorded in the runtime candidate manifest (`model-enabled`
   for every release since 0.5.0). It reads no promotion run, so it runs while
   steps 5 and 6 proceed. Dispatch it while the head of `main` is still the
   release-source commit (the release promotion checks the candidate run's
   head commit); after that `main` can take other changes while Route A runs
   and the consumers migrate. Record the run ID, `candidateId`, and the
   `candidate-manifest.json` hash from artifact
   `capture-candidate-<version>-<run>`; its artifacts are kept 14 days.
5. Run the manual `cpu` speech pack transcription against the runtime
   candidate and record the runtime candidate ID and digest, installed `cpu`
   content, `tea-asr-1.1-mini` / `cpu` provenance, non-empty output, ordered
   segment count and elapsed time (see "Two speech recognition packs" under
   "Published through Route A: 0.10.0"). Record this manual evidence for every
   release that ships the CPU speech pack, before Route A publishes. When the
   full local model check is required, record its evidence as well.
6. Route A: dispatch `package-promote.yml`, then `runtime-promote.yml`. The
   runtime promotion requires a successful `workflow_dispatch` package promotion
   on `main` whose commit contains the candidate source.
7. Migrate consumers (pins, locks, generated clients), run their CI and a
   published-mode practical OCR check, and merge them to `main` (Cert Prep
   first, then LAW). Cert Prep's `Capture bump` workflow finds the release on
   its daily run. LAW's workflows have no schedule (its Actions allowance is
   kept for desktop releases and Capture Runtime updates): start its bump with
   `gh workflow run capture-bump.yml -R WodenWang820118/gx.law-prep -f mode=latest`.
   Each workflow pushes the bump branch and opens an issue with the
   pull-request link; a person opens the pull request. LAW's checklist
   includes re-recording the runtime responses its tests compare, on Windows:
   `node tools/update-capture-version.mts record-runtime`.
8. Read `classification` in the release candidate's `contract-impact.json`.
   Unless it is `no-impact`, pre-run both consumer gates locally against the
   downloaded release candidate (see below). Then dispatch
   `consumer-gates.yml` in every case: for `no-impact` it dispatches no gate
   and still writes the ledger that `release-promote.yml` requires.
9. Dispatch `release-promote.yml` with `publication_scope=all`, the release
   candidate, Route A candidates, the consumer gate run ID, and the contract-set
   hash. Verify `gh release view v<version>` and `release-index/stable.json`.

## Consumer bump workflows: `resolve-capture-release`

Consumers find and verify the next release with the composite action
`.github/actions/resolve-capture-release` (implementation
`tools/resolve-capture-release.ts`). It fails closed on a digest mismatch, a
missing or wrong-signer attestation, a superseded release or a malformed
manifest.

- `mode: route-a` (bump PRs, step 7): the newest published release that
  `release-index/releases.json` does not mark superseded. It verifies
  `capture-runtime-candidate-manifest.json` against
  `_publish-runtime-github-release.yml`. Route A records no contract
  classification: the output is `no-impact` when `current-contract-set-sha256`
  matches, else `manual-review`.
- `mode: stable` (gate before an app release): the tag `stable.json` names. It
  checks the v1 or v2 full release manifest named by `stable.json`'s `manifestAssetName` against its
  `manifestSha256`, verifies it against `_publish-github-release.yml`, and takes
  `contract_classification` from the manifest's
  `contractClassification.classification` and `contract_set_sha256` from the
  digest-bound `candidate-manifest.json`.
- Outputs: `tag`, `version`, `manifest_sha256`, `contract_classification`,
  `contract_set_sha256`, `changed` (`false` when equal to `current-version`).

```yaml
- id: capture
  uses: gx-capture/capture-workbench/.github/actions/resolve-capture-release@<commit-sha>
  with:
    mode: route-a
    current-version: ${{ steps.pin.outputs.version }}
    current-contract-set-sha256: ${{ steps.pin.outputs.contract_set_sha256 }}
- if: steps.capture.outputs.changed == 'true'
  run: pnpm capture-version apply "${{ steps.capture.outputs.version }}"
```

Open a draft PR when `contract_classification` is `breaking` or
`manual-review`. Locally: `node tools/resolve-capture-release.ts --mode stable
--current-version 0.7.2` (needs `gh` signed in).

## Shared downloads on one computer

After the runtime candidate succeeds, seed the machine-wide engine cache once:

```sh
uv run --project packages/capture-runtime --no-sync python \
  packages/capture-runtime/scripts/fetch_candidate.py \
  --run-id <runtime candidate run> --kind runtime --output <runtime-dir> \
  --member runtime/capture-runtime-x86_64-pc-windows-msvc.exe \
  --member runtime/capture-engine-catalog.json --seed-engines
```

The two members are the runtime and catalog the manual `cpu` transcription
starts. Without them the command only fills the cache.

The published archives are the same bytes, so the manual `cpu` transcription,
the consumers' `record-runtime`, and their OCR and speech E2E then install from
the machine-wide cache. Do not set `CAPTURE_ENGINE_CACHE_DIR=off` in those
runs unless a cold download is what is measured. Entries that no install links
to are removed after seven days without use.

## Consumer gate pre-run

Only when the release candidate's contract classification is not `no-impact`;
otherwise no gate runs. First fetch the release candidate files (this is
network work and does not need to wait for other heavy jobs):

```sh
uv run --project packages/capture-runtime --no-sync python \
  packages/capture-runtime/scripts/fetch_candidate.py \
  --run-id <release candidate run> --kind release --files gate --output <rc-dir>
```

Both consumers use the same `<rc-dir>`. The gates run rarely and drift with
toolchain upgrades; each CI round-trip costs about 20 minutes. From each
consumer checkout on `main`:

```sh
# Cert Prep (use a scratch worktree: the full check installs the candidate)
node tools/capture-candidate-gate.mts --candidate <rc-dir> --candidate-id <id> \
  --candidate-manifest-sha256 <sha> --source-commit <sha> --release-version <v> \
  --workflow-run-id 1 --output <out.json> --skip-checks
# LAW (Nx targets are the same ones LAW CI runs)
node tools/capture-contract-gate.mts --candidate <rc-dir> ... \
  --contract-classification <from rc contract-impact.json> --skip-checks
```

Drop `--skip-checks` for the full run. For Cert Prep, first install the
candidate with `node tools/install-capture-workbench-dependencies.mts
--candidate-package-dir <rc-dir>/package` and set
`CAPTURE_CANDIDATE_INSTALL=1`.

## Pitfalls already fixed (keep them fixed)

- Size budgets come from the tooling ref. Re-baseline
  `packages/capture-runtime/size-budgets/*` and the measurement evidence file
  (budget = measured bytes plus `headroomBasisPoints`) when the runtime grows.
- PyPI Trusted Publishing binds the top-level workflow: uploads stay inline in
  `package-promote.yml` and `release-promote.yml`. `_verify-pypi-publication.yml` only
  verifies and has no Trusted Publisher entry on pypi.org; do not re-add one.
- Consumer gate workflows pin `pnpm/action-setup@f40ffcd9…`; `b0f76dfb`
  installs a broken pnpm v11 shim. Gate check steps need GitHub Packages auth
  because pnpm 12 re-verifies `@gx-capture` lockfile entries.
- pnpm 12 rejects `pnpm install --lockfile=false`.
- Workflows read the Node.js version from `.node-version` of the commit they
  check out. A candidate cut before that file existed (#660) can no longer be
  promoted: its source commit has none, and the Node.js setup fails. Cut a new
  candidate.
- GitHub Packages npm needs a token even for public packages.
- Launcher `cargo test` runs through `tools/cargo-test-retry-failed.ts`.
- Local practical OCR runs: keep `CAPTURE_APP_DATA_DIR` short (installed OCR
  worker paths beyond Windows MAX_PATH crash the worker) and set `CAPTURE_PORT`
  together with `--port`, or the allowed-host check rejects requests.
- PyPI's JSON API can lag an upload by minutes; the post-publish readback
  retries a 404 for about five minutes before failing. The simple index lags
  too: the clean-install check after the upload retries for about ten minutes
  (in 0.5.1 it failed three times within four minutes of the upload).
- Consumer migrations: bump only exact version tokens (never `10.4.2` or other
  packages' `0.4.2` in lock files), move tests that use the new version as a
  "wrong" value to `99.0.0` first, and let each package manager update its
  own lock. If `pnpm install` re-resolves unrelated peers (LAW), change only the
  `@gx-capture` lock entries and verify with `pnpm install --frozen-lockfile`.
  Regenerate consumer contract artifacts (LAW `law-contracts-generate`) and
  recompute pinned receipt digests from their canonical bytes.
- Cert Prep pins its `minimumReleaseAgeExclude` entries to exact
  `@gx-capture` versions. When the previous release is less than about a day
  old, `pnpm install` rejects the old lock entries before it can re-resolve;
  move only the two `@gx-capture` lock entries (integrity and tarball from
  GitHub Packages) and verify with `pnpm install --frozen-lockfile`.
- A version bump sets the lock's `releaseVersion` and every requirement's
  `artifactVersion` to the new version by hand (`release-version-sync` never
  rewrites the lock, `repin-text-recognition` keeps both, and `validate`
  rejects any that differ from `release/version.json`). Since 0.15.0 the
  text-recognition snapshot does not record the release version (D6 of
  `.agents/PLANS/installed-engine-reuse.md`), so a version bump alone needs no
  new snapshot: `scripts/generate_text_recognition_sources.py --check` still
  passes and `TEXT_RECOGNITION_SOURCE_COMMIT` stays. Only when the generator's
  output changes (a model, dictionary or profile change): run
  `scripts/generate_text_recognition_sources.py`, commit only
  `model-sources/text-recognition/` (source snapshot), push it with the
  annotated tag `capture-runtime-model-sources-v<version>`, put its SHA in
  `TEXT_RECOGNITION_SOURCE_COMMIT`, run
  `scripts/model_source_lock.py repin-text-recognition` to recompute the
  digests and byte counts of the first-party files from the committed bytes,
  and copy `text-recognition/model/pipeline.json` to
  `src/capture_runtime/assets/ocr-profile.json` (from 0.11.0 its profile id
  reads `ocr-<16 hex>`, e.g. `ocr-b9d0d036f63a6582`). The lock's approval record
  changes only with the owner's consent. The lock is public: `approvedBy` is
  the role `release-owner`, never a person's machine account (the validator
  refuses anything else).
- Version management: preview with
  `pnpm nx run capture-tools:release-version-plan --args="--version <version>"`
  and apply with
  `pnpm nx run capture-tools:release-version-sync --args="--version <version>"`
  (`release/version.json` is the release intent). The updater never rewrites
  locks or approves model provenance and contract hashes. When the version
  changes, its `followUp` lists the steps that remain, in this order:
  1. Refresh the Python and Cargo locks with their package managers,
     keeping external dependency resolutions.
  2. Prepare and verify the model-source snapshot and lock through the
     existing model approval workflow (the snapshot bullet above); never
     rewrite approval or provenance.
  3. Run `pnpm nx run capture-runtime:generate-contracts` and the existing
     engine/profile generators for the selected source lock. The placeholder
     catalog `src/capture_runtime/assets/engine-catalog.json` comes from
     `uv run python scripts/generate_engine_catalog.py --development-stub
     --output src/capture_runtime/assets/engine-catalog.json` (in
     `packages/capture-runtime`).
  4. Recompute and review the contract and receipt identities from canonical
     bytes, then run `pnpm nx run capture-tools:release-version-check`.

  The check verifies the version owners and derived declarations, the
  generated versions and identities, the local Cargo and uv lock versions and
  the release inventory; it fails on a mismatch and otherwise prints one
  success line. Passing it is not candidate publication or installed
  acceptance. Keep negative versions and historical byte/digest evidence
  independent.
- Pull requests run only the quick `checks` job of `ci.yml` (lint, type
  checks, unit tests, and `capture-workbench:production-bundle-check` when the
  Workbench is affected) and, beside it, the `workspace-gates` job (the
  whole-workspace contract, architecture, dead-code, pinned-value,
  retired-name, and code size and complexity gates). One that changes only Markdown or `.agents/` runs
  `document-checks.yml` instead: retired names and pinned values,
  `architecture:check` when `docs/architecture/` changes, and the runtime tests
  that read `docs/domain/` and the glossary when those change. Only `main` runs
  the full verification, so a build, packaging, or installer failure first
  shows on `main`'s push run: run the affected build targets locally before
  merging such a change, and fix `main` before dispatching a candidate.
- Engine downloads are served from the machine-wide cache
  (`%LOCALAPPDATA%\gx-capture\engine-cache`) once any host has installed
  them. Set `CAPTURE_ENGINE_CACHE_DIR=off` to time or debug a cold download.
- A minor version bump also needs `CAPTURE_RUNTIME_MINOR` in
  `packages/capture-workbench-ui/src/lib/constants/runtime.ts`; the version sync
  and its check do not own it, and `capture-workbench-ui:test` is what fails.
- Lock refresh after a version bump: `cargo update -p <crate> --offline`
  changes only the first-party version lines. Once a project's version
  changes, uv re-resolves its whole lock (an implicit `uv run` does too) and
  can rewrite the environment markers of unrelated packages: keep only the
  first-party `version` line of each `uv.lock` and confirm with
  `uv lock --check --offline`. Once the lock passes that check, later
  `uv run` targets leave it alone; check `git diff --stat` before committing.
- Local `build-release-artifacts` after a version bump: delete the previous
  version's files from `packages/capture-runtime/dist/engines` and run with
  `--skip-nx-cache`, or the cache restores them and the catalog step rejects them.
  The ignored `src-tauri/resources/capture-runtime-manifest.json` is re-staged by
  `capture-workbench-desktop:stage-core-runtime`.
- Worker archives are built to be reproducible: the four worker builds run
  PyInstaller with a fixed `SOURCE_DATE_EPOCH` and `PYTHONHASHSEED`, UPX is off,
  and `scripts/worker_archive.py` writes explicit ZIP metadata and compression.
  To check it, build a worker twice with `--skip-nx-cache` from the same
  commit, compare the files manifests first, then the archive and part SHA-256
  values and lengths, then the catalog's worker descriptors (issue #478).
- Worker code does not contain the release version (#579): no worker imports
  `constants/runtime_version.py` (an import-linter contract) and the runtime
  sends its version in the OCR preflight and run requests. The workers
  therefore keep the same SHA-256 after a version bump when their inputs did
  not change; only the file name carries the version, which is why
  `runtime_version.py` stays in `workerArchiveInputs` and a bump still
  rebuilds them (to the same bytes). The OCR worker also packages the OCR
  profile; from the 0.15.0 snapshot on the profile and the provenance record
  carry no `releaseVersion` (D6), so the OCR worker and its model files stay
  the same across a version bump too, and installed OCR is reused. The runtime
  still tolerates the field in a profile and never compares it.
- Each worker build is cached on its own named input in
  `packages/capture-runtime/project.json` (its entry's import closure, data and
  notices, its spec and build script, and the shared archive inputs), so a
  runtime change outside that closure restores the archive from the Nx cache.
  The cache holds only the archive, its parts and its files manifest, not the
  onedir tree; a worker probe checks `dist/workers/<worker>` against the files
  manifest and re-extracts it from the archive when it differs. Use
  `--skip-nx-cache` to force a rebuild; in Nx 24 such a run also stores
  nothing in the cache, so the next run without the flag builds again. To
  probe without rebuilding the worker, add `--exclude-task-dependencies` to the
  `verify-*-worker` run. `test_worker_cache_inputs.py` fails when a module a
  worker imports is missing from its named input.
- Pin upstream model and configuration digests from git blobs or a real download,
  never from a checkout with `autocrlf`: text files there are CRLF copies.
- `capture-tools:promotion-registry-test` fails under Git Bash on Windows (its
  `tar` reads `C:` as a remote host). Run it where `tar` resolves to
  `C:\Windows\System32\tar.exe` (`Get-Command tar`): a PowerShell started from
  Git Bash inherits Git's `tar` first.
- Fresh worktrees, of this repository (the release-source branch) and of
  consumers: Nx can hang or pick the wrong workspace unless
  `NX_WORKSPACE_ROOT_PATH` is unset and `NX_DAEMON=false`.
  LAW's pre-commit runs `cargo check` (create the sidecar placeholder with
  `tauri:prepare-sidecar-placeholder` and `resources/.ci-placeholder` as CI
  does). GitHub Packages npm auth for a local `pnpm install`: a temporary
  `NPM_CONFIG_USERCONFIG` file, deleted afterwards.
- Consumer tests that quote the client's runtime minor (`runtime minor 4`) fail
  on a minor bump; LAW's `test_startup_timeout_waits_for_owner_cleanup` is
  timing-sensitive and failed once in CI on an unrelated change.
- The release-preparation pull request runs only the affected lint, type-check
  and unit-test targets. Before merging it, run
  `pnpm nx run capture-workbench-e2e:e2e` locally: the Web Component refuses a
  runtime of another minor, so a test double that reports a fixed runtime
  version fails the reference flow only after the bump (0.10.0: the OCR journey
  pinned `0.9.0`; it now reports `RELEASE_VERSION`). Push CI on `main` runs the
  reference flow, and a failure there means a new release-source commit.
- Dispatch the package, runtime and release candidates while the head of
  `main` is the release-source commit, and merge nothing to `main` between
  them. Each promotion requires the candidate run's `headSha` (the head of the
  dispatch ref) to equal `source_commit`, and the runtime candidate requires
  it of the package run it binds; otherwise the candidate workflows only
  require the commit to be reachable from `main`, so a candidate built for
  an older commit succeeds and is then refused by `package-promote.yml`
  ("not a successful exact-source package candidate") before anything is
  published. 0.10.0: the first candidates named `b890158` after `main` had
  moved to `b0924a8`; both were rebuilt for `b0924a8`.
- `ci.yml`'s `installer` job runs `installed-nsis-smoke.ts --release`
  on `main` pushes (and on `workflow_dispatch` as a branch pre-flight), in
  addition to `release-candidate.yml` (`verify-windows-install`). On a runner
  that has never started the product, the release build has no app-data
  redirect, so it creates the real product app-data and its library there. The
  real app-data guard (`installed-app-data-guard.ts`) therefore has two rules:
  the deterministic QA build must leave the real app-data untouched, and the
  release build may create the directory and its library folder, but nothing
  that existed may be removed and the library index must stay as it was. A
  release candidate built from a commit before this rule (0.10.0's `b0924a8`)
  fails `verify-windows-install` on every run; the checks run from the source
  commit, so the fix needs a new release-source commit.
- A pixel baseline must not contain values that depend on the build, such as
  download sizes, which differ between a local release build and the CI
  candidate (#497); check every compared screen for numbers that come from
  artifacts.
- The packaged speech acceptance stopped once (2026-12-14) in a 5 s probe of
  the page while the speech pack was being installed; the next run, without a
  screen recording and with fewer other programs open, went through. The cause is
  unknown, and no limit was changed.
