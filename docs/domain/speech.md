# 語音轉寫

整段與漸進式錄音沒有辨識出語音時，擷取仍會完成，文字為空、片段數為零；由主機應用程式判斷內容是否可用。

長時間的數位靜音可能讓辨識器漏掉整段對話（#570）。取樣值連續超過 500 毫秒都在 16 位元音訊的 ±1 以內時，辨識前只保留這段靜音頭尾各 250 毫秒。回傳的時間與進度都以原錄音為準，縮短後被併成一句的內容，若停頓超過 5 秒，或整句超過 35 秒，會在停頓處分開。停頓中仍有環境底噪的錄音維持原樣。縮短停頓能減少遺漏，但不能完全避免；停頓之後的切段位置會跟著移動，個別段落仍可能因此漏掉。整段錄音都是數位靜音時不載入模型，直接完成。

離麥克風較遠的人說話音量較小，辨識器可能漏掉其中的內容。辨識與時間對齊因此使用提高小音量後的音訊（#529）：整段錄音（分窗時為每個視窗）一次處理，不改變長度與時間；切段位置仍依原音量決定；達到生成上限而再分成兩半的片段，則依提高後的音量選擇切點。說話者分離仍使用原始錄音。長時間的數位靜音在此之前縮短。重新轉寫舊錄音時，文字可能與先前不同。

提高小音量是依 `tea-asr-1.1` 的結果採用的，兩個模型都適用。[量測](../../.agents/RESEARCH/speech-recognition-level-adjustment-2026-12-13.md)中，兩人音量差 20 分貝的 8 段對話，`tea-asr-1.1` 的字元錯誤率由 11.25% 降為 4.96%。`tea-asr-1.1-mini` 則可能變差：兩人音量相同的 13 段對話，字元錯誤率由 7.50% 升為 9.01%。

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

`AudioWindow` 有時間與容量上限；`WindowSlicingPolicy` 依目前保留游標計算完整視窗與結尾部分視窗。`SpeechTranscript` 驗證片段時間與總長度。辨識結果以 `SpeechRecognitionResult`、`WindowTranscript`、`WindowTranscriptSegment` 傳遞。`join_overlap` 接合相鄰視窗的文字，見[相鄰視窗的接合](#相鄰視窗的接合)。`RepetitionLoopPolicy` 決定 token 迴圈停止。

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

語音 worker 不含對外合約的模組（#681），只有自己的類別，以及與 runtime 之間的傳輸格式。分窗的事件在 worker 中是 `ProgressiveSessionEvent`，帶有 `SealedSegment` 與 `SpeechProvenance`；runtime 讀取後轉成 `ProgressiveCaptureEvent` 與合約型別，並在此時驗證。整段辨識的結果由 `parse_run_result` 驗證。因此合約變更不會改變 worker 的內容，已安裝的引擎可以沿用，見[引擎供應](provisioning.md#應用更新後的引擎沿用與更新)。

口說語言與預期詞彙的規則只由 runtime 在啟動 worker 之前依 `StartCapture` 檢查；worker 只檢查形式：語言代碼是短字串，詞彙是非空字串的清單且總長度有上限，有詞彙時語言須為中文。worker 回報的失敗代碼帶有自己的 `retryable`，與失敗代碼登錄的值相同，由測試核對；主機收到的仍是登錄的值。

時間對齊保留四捨五入到同一毫秒的詞及其起訖時間。啟用 `identifySpeakers` 時，這些詞依時間點與前後詞指派說話者。見[說話者分離](diarization.md#規則與資料來源)。

## 規則與資料來源

保留 TEA-ASR 的裝置、模型、摘要、警告、`elapsed_ms` 與 `stage_ms`。分窗從保留的重疊游標開始；沒有完整視窗時不提前提交，結束時才沖出剩餘部分。每個工作階段只組裝一次視窗轉寫用例。

## 相鄰視窗的接合

相鄰兩個視窗都會辨識重疊的 30 秒，但寫出的用字、標點與時間不同。視窗從一段話的中間開始時，最前面約 30 秒常常整段沒有標點，成為很長的一句。以整句決定由哪一個視窗發布，會遺漏或重複一整段話（#575），因此以詞接合：

1. 前一個視窗中延伸到重疊區後半的句子先保留，等下一個視窗辨識完成。其他句子立即發布；已發布的文字不再變更。
2. 如果只有一個視窗在重疊區辨識出文字，就保留該視窗在重疊區的文字。
3. 兩個視窗都辨識出文字時，從前一個視窗保留的詞與後一個視窗在重疊區的詞中，找出最長的一串相同的詞，不計標點與大小寫。兩邊的時間以錄音為準，後一個視窗的每個詞，起點最多比前一個視窗的同一個詞早 35 秒、晚 5 秒；超出時視為另一次發言。前一個視窗發布到這串詞的結尾，其後取自後一個視窗。接合處在兩個視窗中都是句子中間時，前後兩部分合為一句，並保留詞間空白。合併後超過 35 秒則維持兩句。
4. 找不到至少 8 個連續的相同詞時，以重疊區的中央為界，依各個詞的時間中點決定由哪一個視窗發布。

接合處由文字決定，時間只用來排除相隔太遠的相同詞：辨識器漏掉一段話之後，時間對齊可能把同一片段中後面的詞提早；實測的錄音中最多提早 24 秒（#590）。詞只會落在自己的辨識片段內，因此提早不超過最長的片段（35 秒）。同一段話在後一個視窗中晚出現的幅度，實測只有幾秒；晚超過一個切點範圍（5 秒）的相同詞，是重複說出的另一段話。後一個視窗的詞若早於接合處，時間會按順序往後移，最晚到該視窗的結尾。

接合時被截去的一側可能包含只有該視窗辨識出的文字。辨識片段的切點落在一段話中間時仍可能漏掉其後的內容，見[對話轉寫的已知限制](#對話轉寫的已知限制)。

## 預期詞彙

主機可在 `StartCapture.expectedTerms` 傳入這段錄音可能出現的詞彙。請只傳這段錄音可能出現的詞，避免傳入整份詞彙表。此欄位只接受中文錄音，`spokenLanguage` 可省略或設為 `zh`，量測也只涵蓋中文。

清單接受 1 到 20 個詞，每個詞須有 1 到 64 個字元，前後不得有空白，且不得有控制字元、換行或重複的詞。runtime 依送出的原樣檢查，不會去除空白，因此結構描述的長度與不重複限制和 runtime 的檢查相同；結構描述另以 `pattern` 排除控制字元與換行，但無法完整表達字元限制，實際以 runtime 的驗證為準。省略欄位或傳入 null 時沿用原本的辨識方式。runtime 依清單順序組成提示，在分窗與說話者分離兩條路徑都交給語音辨識。在[合成中文語音量測](../../.agents/RESEARCH/speech-recognition-expected-terms-2026-12-09.md#conclusion)中，提示帶來的改善有限，正確寫出的詞約一半或更少。

預期詞彙隨該次擷取的請求保存，擷取刪除或到期時一併移除。語音擷取出處僅記錄 `expectedTermCount`，逐字稿仍呈現模型辨識的內容。

## 未完成的片段

片段達到生成上限或陷入重複迴圈時，會對半切分再試。仍未完成的片段會保留已辨識的文字，並收合重複文字。兩條轉寫路徑都在 `warnings` 提供 `Speech recognition generation limit reached in N chunk(s).`，N 是兩類未完成片段的總數，最多 1,000。分窗轉寫依停止原因與原始錄音中的起訖位置去除重疊視窗重複計入的片段。

Runtime 不提供語音辨識的信心值。量測中有許多讀起來通順的誤聽，其 token 機率仍達 0.9 以上，因此低機率無法可靠地指出值得核對的錯誤。只有取得有逐字稿的自然語音資料後才會重新評估。見[信心值量測紀錄](../../.agents/RESEARCH/speech-recognition-token-confidence-2026-12-09.md)。

## 對話轉寫的已知限制

[雙人對話量測報告](../../.agents/RESEARCH/speech-recognition-dialogue-turns-2026-12-09.md)使用兩種合成語音，兩個語音辨識模型都在 CUDA 上執行。每句 8 到 13 字的快速問答只有一組，兩個模型在各種量測條件下都沒有漏掉整句。其他對話則有以下情形。

- 短答與前一句重疊時，語音辨識可能在同一個辨識片段內漏掉短答。啟用說話者分離時，21 次重疊的短答中，`tea-asr-1.1` 漏掉 7 次，`tea-asr-1.1-mini` 漏掉 9 次。
- 未啟用說話者分離時，短答與下一位說話者的話之間常缺少句末標點，兩人的話就連成一句。以 `tea-asr-1.1` 為例，辨識出的 58 次短答中，有 49 次與另一位說話者的話合在同一行。
- 辨識片段的切點落在同一位說話者的一段長話中間時，語音辨識有時會跳過切點後的內容，直到另一位說話者接話。啟用說話者分離的量測中，34 個落在說話中間的切點有 7 個（`tea-asr-1.1-mini`）與 1 個（`tea-asr-1.1`）發生這種情形：切點後 5 秒內的 17 至 20 個字少了 8 到 20 個，最嚴重時一直遺漏到另一位說話者的下一段長話。

## 已安裝的內容

發行目錄把語音需求分成 `cuda` 與 `cpu` 兩種內容，兩者皆包含 worker、`tea-asr-1.1-mini`（`mini`）與時間對齊模型（`aligner`）。有 NVIDIA 驅動的機器安裝 `cuda`，沒有的安裝 `cpu`；選擇規則見[引擎供應](provisioning.md#一個需求的多個內容)。0.9.0 以前的發行目錄只有單一交付，沒有 `contents`；那種舊安裝與 `cuda` 內容使用同一套模型與裝置規則。

高準確度語音模型（TEA-ASR-1.1）拆為獨立的選用單元 `speech-recognition-high-accuracy`（約 4.09 GB），僅供 `cuda` 內容在 GPU 上使用。使用 `cpu` 內容的電腦（已安裝 `cpu`，或無 NVIDIA 驅動、或設定 `CAPTURE_SPEECH_RECOGNITION_VARIANT=cpu`）不會提供此單元，狀態為 `unavailable`；若先前已安裝後才切換為 `cpu` 內容，單元維持 `ready`，但 `detail` 說明已安裝卻不會使用，也不會在 `cpu` 內容上載入 TEA-ASR-1.1。

狀態 `"2"` 的安裝把 `contentId` 交給語音 worker：一次擷取的執行選項是 `content`，串流工作階段的環境變數是 `CAPTURE_SESSION_SPEECH_CONTENT`。沒有內容 id 的引擎不送這兩項，行為與今日相同。這個 id 是安裝當下記下的值，啟動時不重新偵測顯示卡，也不依磁碟上有哪些模型資料夾來猜測。未知的內容 id 直接失敗，不會當成 `cuda`。

`cuda` 與舊安裝：`CAPTURE_SPEECH_RECOGNITION_MODEL=auto` 在已安裝 `speech-recognition-high-accuracy` 時載入 TEA-ASR-1.1（出處回報 `tea-asr-1.1`），未安裝時改為載入 `tea-asr-1.1-mini`（出處回報 `tea-asr-1.1-mini`）。偏好 GPU 且 CUDA 可用時使用 CUDA；被歸類的 CUDA 失敗以同一個檢查點在 CPU 重試。明確的 `tea-asr-1.1-mini` 維持 mini。明確指定 `tea-asr-1.1` 但未安裝 `speech-recognition-high-accuracy` 時，擷取在啟動或沿用 worker 前以 `requirement_unavailable`（階段 `extraction`、`retryable` 為 false）失敗，訊息說明該模型屬於未安裝的選用單元 `speech-recognition-high-accuracy`，請安裝該單元或將 `CAPTURE_SPEECH_RECOGNITION_MODEL` 設為 `auto` 或 `tea-asr-1.1-mini`；`GET /v2/runtime/requirements` 中已就緒的 `speech-recognition` 也以同一句話作為 `detail`。暖工作階段 worker 的鍵包含高準確度單元的模型路徑，因此安裝或移除 `speech-recognition-high-accuracy` 後會啟動新的 worker。`probe` 要求 mini、其架構目錄與 aligner。

`cpu` 內容沒有 GPU 路徑，一律在 CPU 上執行。`preferGpu` 與 `allowCpuFallback` 不改變裝置，也不會因為不允許 CPU 後援而回報 CUDA 裝置不存在。單次擷取若要求 GPU，則在內容 id 確定後、任何 worker 啟動前以 `speech_recognition_gpu_unavailable` 失敗；仍不重新偵測顯示卡，也不改載其他內容。`auto` 載入 TEA-ASR-1.1-mini，回報模型 `tea-asr-1.1-mini`、裝置 `cpu`。明確的 `tea-asr-1.1-mini` 同樣載入 mini。明確的 `tea-asr-1.1` 在任何 worker 啟動或沿用之前失敗，不會改載 mini。擷取以既有的 `requirement_unavailable` 失敗，階段是 `extraction`，`retryable` 為 false。訊息說明這個模型不在已安裝的 `cpu` 內容，並請把 `CAPTURE_SPEECH_RECOGNITION_MODEL` 設成 `auto` 或 `tea-asr-1.1-mini`，或是解除安裝 `speech-recognition` 後以 `CAPTURE_SPEECH_RECOGNITION_VARIANT=cuda` 重新安裝。`GET /v2/runtime/requirements` 仍是 `ready`（`auto` 與 mini 仍可執行），`detail` 是同一句話。worker 內部仍以 `model not installed` 拒絕，留作第二道檢查。`probe` 在 mini、它的架構目錄與 aligner 都存在時就緒，不要求 primary。

`CAPTURE_SPEECH_PREFER_GPU` 是 runtime 的 GPU 偏好，語音辨識與說話者分離都會讀到。`CAPTURE_SPEECH_RECOGNITION_ALLOW_CPU_FALLBACK` 控制語音辨識的 CPU 後援，預設開啟。桌面程式會從已儲存的偏好設定讀取前者，並獨立讀取後者。說話者分離固定允許 CPU 後援，而且不看下面的單次要求。

`StartCapture.requireSpeechRecognitionGpu` 預設 `false`。省略或 `false` 沿用上述偏好與後援，包含 `cpu` 內容的行為：`auto` 載入 mini，明確的 `tea-asr-1.1` 仍以 `requirement_unavailable` 失敗。`true` 只改這一次擷取的語音辨識，不改 runtime 的設定、環境變數或其他擷取：這一次改為偏好 GPU，並且不允許改用 CPU。分窗（不辨識說話者）與整段（`identifySpeakers` 為 true）兩條路徑使用同一組有效設定；行程內的辨識也套用同一規則，不能改在 CPU 上完成。允許改用 CPU 的暖 worker 不會拿來做這一次，因為 worker 的鍵包含這組有效設定。

`true` 且已安裝 `cuda` 內容時：GPU 可用就在 CUDA 上辨識，模型維持該次的設定，出處的 `device` 為 `cuda`；runtime 的 GPU 偏好即使關掉，這一次仍使用 GPU。沒有可用的 GPU，或 GPU 被隱藏時，在可用性檢查失敗，尚未在 CPU 上推論。載入或推論時被歸類的 GPU 失敗會結束這次擷取，不在 CPU 重試，也不改用另一個模型。這些情形，以及上面的 `cpu` 內容，失敗代碼都是 `speech_recognition_gpu_unavailable`，階段 `extraction`，`retryable` 為 false。`cpu` 內容上，GPU 的檢查先於已安裝模型的檢查，所以明確要求 `tea-asr-1.1` 也以 `speech_recognition_gpu_unavailable` 結束。語音需求沒有安裝時，仍用既有的 `requirement_unavailable`。非錄音來源把這個欄位設為 `true` 時，作業以 `invalid_speech_recognition_gpu_requirement` 失敗，階段與可否重試相同。說話者分離不受這項要求約束，見[說話者分離](diarization.md#與其他上下文的關係)。

## 語音辨識的記憶體需求

主機應為語音辨識預留足夠的系統認可記憶體，讓系統管理分頁檔或將分頁檔設得夠大。在 Windows 上，worker 在 GPU 上保留的記憶體也計入它的認可記憶體。

整段辨識（`identifySpeakers` 為 true）的 worker 辨識一次就結束，同時只保留一個模型：辨識完成後先釋放語音辨識模型，再載入時間對齊模型。以 `tea-asr-1.1`、`cuda` 內容辨識 5 分鐘錄音，worker 的私有認可記憶體峰值約 7.8 GiB，出現在辨識時；兩個模型同時保留時約 9.5 GiB，出現在對齊時。文字、段落與單字時間都相同，耗時不變。`cpu` 內容（`tea-asr-1.1-mini`）辨識 1 分鐘錄音時，峰值由約 10.2 GiB 降為約 6.9 GiB，輸出同樣不變。

分窗辨識（不辨識說話者）的 worker 仍為下一個窗保留兩個模型。另一個模型常駐時要載入模型之前，worker 讀取系統的可用認可記憶體（認可上限減去已認可總量，Windows 由 `GetPerformanceInfo` 取得），低於要載入的模型所需的保留量時才先釋放另一個模型：時間對齊模型 2.5 GiB（`ALIGNER_LOAD_COMMIT_RESERVE_BYTES`，權重 1.71 GiB 在開檔時與在 GPU 上各計入一次，對齊約再需 0.5 GiB），語音辨識模型 4.5 GiB（`RECOGNIZER_LOAD_COMMIT_RESERVE_BYTES`，在時間對齊模型常駐時重新載入約需 3.9 GiB，含 3.85 GiB 的權重）。記憶體充裕時，常駐行為與耗時都不變；非 Windows 環境不讀取可用認可記憶體（GPU 記憶體不計入程序的認可記憶體），行為維持不變。整段辨識的 worker 同時只保留一個模型。以 `tea-asr-1.1`、`cuda` 內容分 4 個窗辨識 5 分鐘錄音（2026-12-20）：記憶體充裕時峰值約 9.7 GiB，文字、段落時間與耗時（約 49 秒）都與原本相同；在每個程序 8.5 GiB 的認可記憶體上限下，以該上限計算可用認可記憶體時，worker 每次載入前都釋放另一個模型，峰值約 7.9 GiB，文字與段落時間相同，耗時約 80 秒；未釋放時，載入時間對齊模型以錯誤代碼 1455 失敗，擷取回報 `speech_recognition_memory_exhausted`。

2026-11-27 重現 #493 時使用 `cuda` 內容，在實體記憶體為 32 GB 的機器上，32 筆擷取中有 2 筆因 worker 以 `OSError` 結束而失敗，當時全系統認可記憶體用量為 45 至 52 GB，顯示記憶體仍有餘裕。2026-12-20 以每個程序 8.5 GiB 的認可記憶體上限重現同一失敗：兩個模型同時保留時，載入時間對齊模型的檔案失敗，作業系統錯誤代碼為 1455（`ERROR_COMMITMENT_LIMIT`，分頁檔太小）；同時只保留一個模型的 worker 在同一上限下完成。全系統的失敗推測是分頁檔還來不及擴大，系統認可記憶體用量就已達上限。

無論是否啟用說話者分離（整段辨識或分窗辨識），語音辨識 worker 無法取得所需記憶體時，兩條路徑一律回報 `speech_recognition_memory_exhausted`（階段 `extraction`，`retryable=true`）。涵蓋的原因：作業系統錯誤代碼表示無法認可記憶體（Windows 1455 `ERROR_COMMITMENT_LIMIT`，即達到認可上限、分頁檔太小，以及 Windows 8、14；其他系統為 `ENOMEM`；Rust 程式庫的錯誤只在訊息結尾的 `(os error N)` 帶有代碼，也一併判讀）、Python `MemoryError`，以及 CPU 後援未處理的 GPU（CUDA）記憶體不足（停用 CPU 後援時）。要求只用 GPU 時，GPU 記憶體不足仍回報 `speech_recognition_gpu_unavailable`。診斷記錄照舊記下原本例外的類型與作業系統錯誤代碼。其他 worker 失敗仍維持 `speech_recognition_worker_failed`（`retryable=false`）與 `session_failed`（`retryable=true`）。worker 失敗即結束該筆擷取，runtime 不會在同一筆擷取內重試；主機可提供讓使用者重新開始擷取的選項。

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
