# 語音轉寫

整段與漸進式錄音沒有辨識出語音時，擷取仍會完成，文字為空、片段數為零；由主機應用程式判斷內容是否可用。

## 負責什麼、不負責什麼

負責語音辨識、分窗、重疊與重複迴圈停止。不管理擷取任務或耐久的主機文件。

## 用語

用語與公開領域類別見 [glossary](../../.agents/PLANS/ddd-refactor/glossary.md)。概念 ID 與合約值映射以 `capture-vocabulary-v1.json` 為準。

## 用例

| 操作 | 程式名稱 | 說明 |
| --- | --- | --- |
| 偵測重複迴圈 | `DetectRepetitionLoop` | 對 token 尾端套用停止政策。 |
| 切分音訊串流 | `SliceAudioStream` | 依保留游標與重疊政策計算完整視窗。 |
| 轉寫完整來源 | `TranscribeAudio` | 傳入明確選項並保留模型、裝置及耗時。 |
| 轉寫視窗 | `TranscribeAudioWindow` | 辨識一個有界的音訊窗。 |

## 聚合與不變條件

`AudioWindow` 有時間與容量上限；`WindowSlicingPolicy` 依目前保留游標計算完整視窗與結尾部分視窗。`SpeechTranscript` 驗證片段時間與總長度。辨識結果以 `SpeechRecognitionResult`、`WindowTranscript`、`WindowTranscriptSegment` 傳遞。`RepetitionLoopPolicy` 決定 token 迴圈停止。

```mermaid
classDiagram
  WindowSlicingPolicy --> AudioWindow
  SpeechTranscript *-- SpeechTranscriptSegment
  SpeechTranscriptSegment *-- SpeechWord
  RepetitionLoopPolicy : is_repeating_sequence(tokens)
```

## 主要流程

```mermaid
sequenceDiagram
  participant Capture as 擷取
  participant File as TranscribeAudio
  participant Decoder as 漸進式解碼器
  participant Slice as SliceAudioStream
  participant Window as TranscribeAudioWindow
  participant Adapter as 語音 adapter
  participant Stop as DetectRepetitionLoop
  Capture->>File: 完整來源
  File->>Adapter: 轉寫與明確的選項
  Decoder->>Slice: 已解碼長度與保留游標
  Slice-->>Decoder: 可消耗的完整視窗
  Decoder->>Window: AudioWindow
  Window->>Adapter: 辨識視窗
  Adapter->>Stop: token 序列
  Adapter-->>Capture: 領域片段、模型、裝置與耗時
```

## 與其他上下文的關係

擷取使用語音的公開用例；說話者分離只讀取時間對齊結果。模型與 worker 的供應由引擎供應上下文負責。

時間對齊保留四捨五入到同一毫秒的詞及其起訖時間。啟用 `identifySpeakers` 時，這些詞依時間點與前後詞指派說話者。見[說話者分離](diarization.md#規則與資料來源)。

## 規則與資料來源

保留 TEA-ASR 的裝置、模型、摘要、警告、`elapsed_ms` 與 `stage_ms`。分窗從保留的重疊游標開始；沒有完整視窗時不提前提交，結束時才沖出剩餘部分。每個工作階段只組裝一次視窗轉寫用例。

## 預期詞彙

主機可在 `StartCapture.expectedTerms` 傳入這段錄音可能出現的詞彙。請只傳這段錄音可能出現的詞，避免傳入整份詞彙表。此欄位只接受中文錄音，`spokenLanguage` 可省略或設為 `zh`，量測也只涵蓋中文。

清單接受 1 到 20 個詞，每個詞須有 1 到 64 個字元，前後不得有空白，且不得有控制字元、換行或重複的詞。runtime 依送出的原樣檢查，不會去除空白，因此結構描述的長度與不重複限制和 runtime 的檢查相同；結構描述另以 `pattern` 排除控制字元與換行，但無法完整表達字元限制，實際以 runtime 的驗證為準。省略欄位或傳入 null 時沿用原本的辨識方式。runtime 依清單順序組成提示，在分窗與說話者分離兩條路徑都交給語音辨識。在[合成中文語音量測](../../.agents/RESEARCH/speech-recognition-expected-terms-2026-12-09.md#conclusion)中，提示帶來的改善有限，正確寫出的詞約一半或更少。

預期詞彙隨該次擷取的請求保存，擷取刪除或到期時一併移除。語音擷取出處僅記錄 `expectedTermCount`，逐字稿仍呈現模型辨識的內容。

## 辨識問題

`RawCapture` 與 `CaptureDocument` 提供相同的 `recognitionIssues` 清單，預設為空，最多保留 1,000 項。每項的 `locator` 是片段在錄音中的毫秒起訖位置，只有無法得知範圍時才是 `null`。主機可以在這個位置提供試聽，讓使用者核對原音。

- `generation_limit_reached` 表示片段達到生成上限，末尾可能缺字。
- `repetition_stopped` 表示偵測到重複迴圈，生成已停止，重複文字已收合。

兩條轉寫路徑都記錄切分重試後仍有問題的片段。分窗路徑以問題代碼和錄音位置去除重複項目。`warnings` 仍提供可直接閱讀的摘要。既有的 `Speech recognition generation limit reached in N chunk(s).` 摘要統計保留的兩類未完成片段。

Runtime 不提供語音辨識的信心值。量測中有許多讀起來通順的誤聽，其 token 機率仍達 0.9 以上，因此低機率無法可靠地指出值得核對的錯誤。只有取得有逐字稿的自然語音資料後才會重新評估。見[信心值量測紀錄](../../.agents/RESEARCH/speech-recognition-token-confidence-2026-12-09.md)。

## 已安裝的內容

發行目錄把語音需求分成 `cuda` 與 `cpu` 兩種內容。有 NVIDIA 驅動的機器安裝 `cuda`，沒有的安裝 `cpu`；選擇規則見[引擎供應](provisioning.md#一個需求的多個內容)。0.9.0 以前的發行目錄只有單一交付，沒有 `contents`；那種舊安裝與 `cuda` 內容使用同一套模型與裝置規則。

狀態 `"2"` 的安裝把 `contentId` 交給語音 worker：一次擷取的執行選項是 `content`，串流工作階段的環境變數是 `CAPTURE_SESSION_SPEECH_CONTENT`。沒有內容 id 的引擎不送這兩項，行為與今日相同。這個 id 是安裝當下記下的值，啟動時不重新偵測顯示卡，也不依磁碟上有哪些模型資料夾來猜測。未知的內容 id 直接失敗，不會當成 `cuda`。

`cuda` 與舊安裝：`auto` 與 `tea-asr-1.1` 載入 `primary`，回報模型 `tea-asr-1.1`。偏好 GPU 且 CUDA 可用時使用 CUDA；被歸類的 CUDA 失敗以同一個檢查點在 CPU 重試。明確的 `tea-asr-1.1-mini` 維持 mini。`probe` 要求 primary、mini、兩邊的架構目錄與 aligner。

`cpu` 內容沒有 GPU 路徑，一律在 CPU 上執行。`preferGpu` 與 `allowCpuFallback` 不改變裝置，也不會因為不允許 CPU 後援而回報 CUDA 裝置不存在。單次擷取若要求 GPU，則在內容 id 確定後、任何 worker 啟動前以 `speech_recognition_gpu_unavailable` 失敗；仍不重新偵測顯示卡，也不改載其他內容。`auto` 載入 TEA-ASR-1.1-mini，回報模型 `tea-asr-1.1-mini`、裝置 `cpu`。明確的 `tea-asr-1.1-mini` 同樣載入 mini。明確的 `tea-asr-1.1` 在任何 worker 啟動或沿用之前失敗，不會改載 mini。擷取以既有的 `requirement_unavailable` 失敗，階段是 `extraction`，`retryable` 為 false。訊息說明這個模型不在已安裝的 `cpu` 內容，並請把 `CAPTURE_SPEECH_RECOGNITION_MODEL` 設成 `auto` 或 `tea-asr-1.1-mini`，或是解除安裝 `speech-recognition` 後以 `CAPTURE_SPEECH_RECOGNITION_VARIANT=cuda` 重新安裝。`GET /v2/runtime/requirements` 仍是 `ready`（`auto` 與 mini 仍可執行），`detail` 是同一句話。worker 內部仍以 `model not installed` 拒絕，留作第二道檢查。`probe` 在 mini、它的架構目錄與 aligner 都存在時就緒，不要求 primary。

`CAPTURE_SPEECH_PREFER_GPU` 是 runtime 的 GPU 偏好，語音辨識與說話者分離都會讀到。`CAPTURE_SPEECH_RECOGNITION_ALLOW_CPU_FALLBACK` 控制語音辨識的 CPU 後援，預設開啟。桌面程式會從已儲存的偏好設定讀取前者，並獨立讀取後者。說話者分離固定允許 CPU 後援，而且不看下面的單次要求。

`StartCapture.requireSpeechRecognitionGpu` 預設 `false`。省略或 `false` 沿用上述偏好與後援，包含 `cpu` 內容的行為：`auto` 載入 mini，明確的 `tea-asr-1.1` 仍以 `requirement_unavailable` 失敗。`true` 只改這一次擷取的語音辨識，不改 runtime 的設定、環境變數或其他擷取：這一次改為偏好 GPU，並且不允許改用 CPU。分窗（不辨識說話者）與整段（`identifySpeakers` 為 true）兩條路徑使用同一組有效設定；行程內的辨識也套用同一規則，不能改在 CPU 上完成。允許改用 CPU 的暖 worker 不會拿來做這一次，因為 worker 的鍵包含這組有效設定。

`true` 且已安裝 `cuda` 內容時：GPU 可用就在 CUDA 上辨識，模型維持該次的設定，出處的 `device` 為 `cuda`；runtime 的 GPU 偏好即使關掉，這一次仍使用 GPU。沒有可用的 GPU，或 GPU 被隱藏時，在可用性檢查失敗，尚未在 CPU 上推論。載入或推論時被歸類的 GPU 失敗會結束這次擷取，不在 CPU 重試，也不改用另一個模型。這些情形，以及上面的 `cpu` 內容，失敗代碼都是 `speech_recognition_gpu_unavailable`，階段 `extraction`，`retryable` 為 false。`cpu` 內容上，GPU 的檢查先於已安裝模型的檢查，所以明確要求 `tea-asr-1.1` 也以 `speech_recognition_gpu_unavailable` 結束。語音需求沒有安裝時，仍用既有的 `requirement_unavailable`。非錄音來源把這個欄位設為 `true` 時，作業以 `invalid_speech_recognition_gpu_requirement` 失敗，階段與可否重試相同。說話者分離不受這項要求約束，見[說話者分離](diarization.md#與其他上下文的關係)。

## Finalized recording decoding

Without speaker identification, `PyAVFileDecoder.windows()` opens the finalized
ingestion directly once, probes duration on that container, and decodes its audio
track forward. It resamples to mono signed 16-bit PCM at 16 kHz and flushes the
resampler at EOF. Windows span 120 seconds with 30 seconds of overlap and a
4 MiB payload ceiling, including a final partial window. The iterator waits for
each worker input acknowledgement before advancing; there is no compressed
spool copy. Exact decoded sample counts enforce `max_audio_duration_ms`
independently of metadata. Overflow fails with `worker_failed`, stage
`extraction`, retryable `false`: the same recording is too long again. Cancellation
signals the decoder, joins the active decode thread despite repeated task
cancellation, then closes the iterator/container and worker exactly once.
Probed duration remains a progress estimate. Window boundaries use cumulative
decoded sample counts, never summed rounded frame durations. PCM slices use
absolute sample positions; the final window includes every remaining sample,
with its integer-millisecond end truncated by less than 1 ms. Transcript offsets
are relative to each window's true start. Pulling waits for the preceding worker
acknowledgement, which bounds backpressure without a push input buffer.

Startup also removes `progressive-*.spool` left by crashed older runtimes.
Retain this migration cleanup until no supported upgrade path starts from a
runtime that wrote spools (versions up to 0.9.x); unrelated staging files remain.

## Recording path and memory

Speaker identification passes the finalized ingestion path directly to the speech and
diarization workers. The runtime sniffs only the first 200 bytes and probes timeout
duration from that path; it neither buffers the compressed recording nor writes
worker-source copies. Active captures protect the ingestion from deletion and expiry.
Both recording workers accept nonempty sources up to 2 GiB; PDF/image remain at 50 MiB.
Diarization consumes decoded frames lazily into one mono 16 kHz int16 PCM buffer,
stopping at the configured duration budget (default 90 minutes). Float32 conversion
normalizes in place and releases PCM before inference. Waveform and model memory
still grow with duration; this is not a fixed-memory inference path.

Capture deletion waits for the task and its worker cleanup before removing the
capture record or its last-reference ingestion. Each speech recognition session
worker writes its window files to its own temporary directory, which is removed
when the worker closes (including after a cancel or delete), or at the next
runtime startup if a crash left it behind. Cancellation is requested once;
worker cleanup remains joined even if cancellation is repeated. Deleting a
terminal capture's ingestion also waits for cleanup, while deleting an ingestion
used by a non-terminal capture retains the existing rejection. Disconnecting a
waiting DELETE request cancels only that wait and does not schedule deletion.
Pruning skips live tasks, including tasks whose capture is already cancelled.
