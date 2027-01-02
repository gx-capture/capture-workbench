# Installed engines across application updates (issue #579, step 3)

All three steps have shipped: step 1 (the real download size) in 0.14.1; step 2 (worker archives without the release version, so an unchanged worker builds byte-identical) and step 3 (reuse by content identity, the contract change) in 0.15.0. The current behaviour is described in `docs/domain/provisioning.md`; this file keeps the reasons and the owner decisions. Epic #584 still has the shared verification with published installers open.

## 1. Before step 3 (0.14.1)

- **Installed check.** `_read_verified_active_engine` (`provisioning/infrastructure/engine_installation.py`) returns no engine when `active.json`'s `artifactVersion` differs from the catalog delivery's, or when `activatedArtifacts` (worker archive SHA-256 plus model `manifestSha256`) differ. Every release sets `artifactVersion` to the release version (`scripts/generate_engine_catalog.py`, the model-source lock), and `manifestSha256` hashes a manifest that contains `artifactVersion`. So every update shows every engine as `installable`, whatever changed.
- **Disk.** `requirements/<id>/versions/<artifactVersion>/{worker,model}` plus `verified-files.json`; `active.json` (`stateVersion` `"1"`, or `"2"` with `contentId`) points at it. Install writes a new version directory, switches `active.json`, then removes the other version directories.
- **What really differs between releases** (0.13.0 to 0.14.0, issue text): every worker archive (fixed by step 2 from the release after step 2 ships), two small first-party text-recognition model files (`model/pipeline.json` and `provenance/text-recognition.json`, which carried `releaseVersion` until the 0.15.0 snapshot dropped it from both (D6); `pipeline.json` is also packaged by the OCR worker), nothing else. Model bytes come back from the shared download cache, but the worker is downloaded again (unless still cached) and extracted again.
- **After step 2 alone.** An unchanged worker has the same SHA-256 in the next catalog, so the step-1 size already deducts it when the archive is still in the download cache (seven-day prune of unlinked files). The engine still shows as `installable`, and installing still extracts and verifies everything.

## 2. Identity that replaces `artifactVersion`

The installed check compares **content identity**, not the release:

`contentSha256 = sha256(canonical JSON of {requirementId, contentId, worker: {sha256, bytes, entryPoint}, model: {entryPoint, files: [{path, bytes, sha256}] sorted by path}})`

- Derived by the runtime from the catalog descriptor; the catalog format does not change. URLs, revisions, licence metadata and `artifactVersion` are not part of it: they do not change what runs.
- A model-only unit (`vertical-japanese-reader`) has no worker part.
- `artifactVersion` stays in the catalog and the lock as "the release that published this delivery" (the release tools keep checking it); it no longer decides whether an engine is installed.

`active.json` gets `stateVersion` `"3"`: today's fields plus `contentSha256` and `installDirectory` (the version directory name, which no longer has to equal `artifactVersion`).

## 3. Reuse when the content is identical

On a catalog whose delivery differs from the record only in `artifactVersion`:

1. Compute the new `contentSha256`. If it differs from the record's (a `"1"`/`"2"` record has none: compute it from the files, step 2 below), go to section 4.
2. Hash every installed worker and model file in full (not `verified-files.json`: issue #579 requires a fresh SHA-256 even when size and times match) against the new descriptors.
3. All match: write the new `active.json` atomically (new `artifactVersion`, same `installDirectory`) and rewrite `verified-files.json` for the new record. No download, no extraction, no file moves.
4. Any mismatch: the engine is not ready; the normal install (section 4) repairs it.

Interruption: the only write is the final atomic `active.json` replace, so an interrupted reuse leaves the old record, which the next start retries. Downgrade: an older runtime reads a `"3"` record as unknown and reports `installable`; it must not delete the newer directory before its own install completes (today it removes other version directories only after activation, which is correct). Cost: full hashing is about one minute for the 7.5 GB `cuda` speech models on an SSD; when it runs is D2.

Migration of `"1"`/`"2"` records needs no separate step: step 2 of the reuse path computes identity from the files themselves. The first update after step 2 ships (0.14.x to 0.15.0) still replaces every worker, because the 0.14.x archives were built with the version inside; reuse applies from 0.15.0 to the next release on.

What a worker contains decides how often this applies. Until 0.15.0 the speech recognition worker contained `capture_runtime.contracts`, and both audio workers the failure code registry and the requirement ids, so a contract change replaced engines that did the same as before. From 0.16.0 the speech recognition and diarization workers contain none of them (#681, guarded by `tests/unit/test_contract_free_workers.py`); the runtime converts the worker's frames into contract types. The text recognition worker still contains the contract types.

## 4. Update versus install

When the content differs and a record exists, the requirement is an **update**: the old directory stays usable as files on disk until the new version activates; the new version is downloaded into a new `installDirectory`; activation switches `active.json`; the old directory is removed afterwards (today's order). Partial changes (one model file, one part of a parted archive, the `cuda`/`cpu` switch) take this path; the download cache already avoids downloading unchanged files, and `downloadBytes` already reports only what is missing.

Whether the old engine may still run while an update is pending is D3; the recommendation keeps today's rule (not ready until updated).

Offline: identical content is reused without the network (section 3 is local). A changed engine cannot update offline; the requirement stays an update with its download size, and the host says that a connection is needed (D4).

## 5. Contract changes (0.15.0)

| Surface | Change |
| --- | --- |
| `RuntimeRequirement` | New optional `installKind`: `install` (nothing installed) or `update` (an earlier delivery of this requirement is on disk). Present only when `status` is `installable`. `status` values do not change. |
| `RuntimeInstallation` | The same optional `installKind`, so the progress line can say "updating". |
| `downloadBytes` | Unchanged meaning: what this computer still downloads. For a reusable engine the requirement is `ready`, so it is absent. |
| `active.json` | `stateVersion` `"3"` (internal, not a contract). |
| Engine catalog, model-source lock | No format change. |

Both clients are strict, so `installKind` needs the 0.15.0 clients; the 0.x policy already requires hosts on the same minor. LAW Prep and Cert Prep then show the same field.

Release tooling: no change to the `artifactVersion` checks. `docs/domain/provisioning.md` gains the behaviour after an update (issue #579 completion list).

## 6. Workbench UI

- Engine card and settings: an `update` requirement shows the update wording and size (D1); an `install` keeps today's.
- The first-use install card is for `install` only; an update never brings it back (D7).
- A reuse in progress (D2) shows on the card, not as an error.

## 7. Owner decisions

| # | Decision | Options | Recommendation |
| --- | --- | --- | --- |
| D1 | Wording for a changed engine after an app update | (a) Button 更新, line 「有新版本，需下載約 3 GB」; (b) button 安裝 with a note 「更新」 | (a): the user sees that it was installed before and what the update costs |
| D2 | When identical engines are re-verified and reused | (a) In the background at runtime start, card shows 「正在確認引擎」 until done; (b) at the first capture that needs the engine; (c) only when the user presses a button | (a): no extra step for the user, at most about a minute after an update |
| D3 | May the old engine run while its update is pending? | (a) No (today); (b) yes when the worker protocol is unchanged | (a): a worker from another release is not verified against this runtime; (b) only with a protocol-compatibility check, later |
| D4 | Offline after an update that changed an engine | (a) Card says the update needs a connection, engine unavailable; (b) as D3 (b) | (a), together with D3 (a) |
| D5 | Keep the previous version directory after an update? | (a) Remove after activation (today); (b) keep one for downgrade | (a): downgrades are rare and the speech pack is about 10 GB |
| D6 | Drop `releaseVersion` from the text-recognition provenance record | (a) Yes, in the next model-source snapshot: the OCR model files then stay identical and a version bump no longer needs a new snapshot; (b) keep it, OCR always updates two small files | (a) |
| D7 | First-use install card after an update | (a) Never for updates; (b) as today | (a) |

## 8. Tests the implementation needs

Identical catalog except `artifactVersion`: ready without download or extraction, record rewritten. A modified file with the same size and times: not reused. Interruption before the record write: old record intact, retry succeeds. `"1"`/`"2"` record migration. A `"3"` record read by the previous runtime: `installable`, newer directory not removed. One model file changed, one archive part changed, `cuda` to `cpu`: update path, size equals the missing bytes. Offline with identical content: ready. Then one update with the published installers (epic #584 shared verification).
