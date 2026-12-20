# 擷取

## 負責什麼、不負責什麼

管理來源匯入、擷取作業、事件與取消；依媒體呼叫引擎。模型推論、結構化與下載由各自上下文負責。

## 用語

用語與公開領域類別見 [glossary](../../.agents/PLANS/ddd-refactor/glossary.md)。概念 ID 與合約值映射以 `capture-vocabulary-v1.json` 為準。

擷取來源種類為 `pdf`、`image` 與 `recording`。`recording` 涵蓋音訊及含音軌的影片。開啟匯入必須帶 `kind`；匯入、作業與事件的回應也都帶 `kind`。0.10.x 存下、沒有 `kind` 的紀錄以當時的預設（錄音）讀取，不寫回。擷取診斷和結果透過 `suggestedRequirementIds` 列出建議安裝的需求 ID。

## 用例

| 操作 | 程式名稱 | 說明 |
| --- | --- | --- |
| 追加分塊 | `AppendChunk` | 校驗順序及摘要，成功追加後通知相關擷取作業。 |
| 取消擷取 | `CancelCapture` | 先發出取消訊號，再持久化取消狀態。 |
| 提交主機結果 | `CommitHostStructuring` | 驗證來源出處與提交冪等性，再完成擷取。 |
| 完成匯入 | `FinalizeIngestion` | 確認完整來源後喚醒等待中的作業。 |
| 開啟匯入 | `OpenIngestion` | 建立可冪等重送的來源匯入。 |
| 讀取事件 | `PollCaptureEvents` | 從序號游標讀取有界的事件重播。 |
| 啟動擷取 | `StartCapture` | 建立作業，來源就緒時才排程。 |

`POST /v2/captures/{id}/cancel` 只請求停止，記下 `cancelled` 後立即回覆；worker 可能還要一段時間才結束，因此 `cancelled` 不表示 worker 已結束。新的擷取在啟動擷取引擎前，由 runtime 等候已請求取消的擷取結束工作並釋放 worker，最多等 15 秒。逾時會記錄診斷訊息並繼續啟動引擎。`DELETE /v2/captures/{id}` 仍會等該擷取的工作與其 worker 行程都結束後，才移除擷取並回覆。呼叫端也可以刪除擷取並等待回覆，再啟動下一筆。

`GET` 與 `DELETE /v2/captures/by-client-request-id` 用標頭 `X-Idempotency-Key` 帶啟動時的 `clientRequestId`（1 到 128 個字元），不把識別碼放進網址。查詢對仍保留的作業都成立，包含已失敗、已取消與已完成，回傳作業投影，不含存下的啟動請求。查詢不更新 `updated_at`。依請求識別碼刪除時，runtime 在等待 worker 之前就解析好擷取 ID，之後不再解析；等待期間這個識別碼若被釋放並另開一筆，刪除的仍是原來那一筆，不會刪到後開的擷取。明示刪除會取消進行中的工作、等到 worker 結束、移除擷取目錄與這個識別碼，並在這是最後一筆引用時移除匯入。斷線的 DELETE 等待只取消該次等待，不另外排程刪除。

取消或刪除執行中的擷取時，runtime 先對 worker 送出 `cancel` 再關閉其 stdin，兩者都不等待 worker 讀取。文字辨識的 worker 完成進行中的載入或目前這一頁後自行結束並清除暫存檔，不再處理後續頁面；3 秒內沒有結束的 worker 由 runtime 強制終止。單獨關閉 stdin 的意義不變：persistent worker 完成這一次執行後結束。探測與運算裝置預檢沒有可取消的執行，直接終止。

## 聚合與不變條件

擷取沒有辨識出文字仍會完成，不是失敗。文字辨識每一頁都沒有文字時，每頁狀態為 `empty`；文字擷取的結果為空文字及零個片段。整段與漸進式錄音沒有辨識出語音時，也以空文字及零個片段完成。來源內容是否符合使用目的，由主機應用程式判斷。

沒有片段時，主機與 runtime 結構化模式都直接完成擷取，不進入 `awaiting_structuring`，也不呼叫結構化供應者。完成結果仍有 `schemaVersion: "2"` 的文件：`rawSegments` 與 `blocks` 都是空陣列，`sourceText` 與 `targetText` 都是空字串，`structuringEngine` 為 `null`。有片段的文件仍須有非空文字與結構化引擎；兩個陣列逐一對應。Workbench 在文件或圖片的空結果顯示「沒有辨識到文字。」，錄音則顯示「沒有辨識到語音。」。

Runtime 在 App 資料目錄下的 `logs/runtime-diagnostics.log` 寫入 UTF-8 診斷紀錄。單檔以 1 MiB 為輪替門檻，保留目前檔案及最多三份備份。每行記錄 UTC 時間與允許的欄位，涵蓋 runtime 啟動、worker 失敗、擷取終態，以及等候已請求取消的擷取結束時逾時（`cancelled-capture-wait-expired`）。擷取耗時自建立起算，至失敗或進入終態為止，以毫秒計。紀錄不包含權杖、個別擷取或來源的 ID、檔名、路徑、網址或來源內容。worker 失敗若是作業系統錯誤，該行最後另記 `workerErrorType`（`OSError` 或其內建子類別的名稱）與 `osErrorNumber`（作業系統的錯誤碼；在 Windows 上錯誤帶有 Win32 錯誤碼時記該碼，否則記 `errno`；兩者皆無時，例如 safetensors 等 Rust 程式庫引發的錯誤，記其訊息結尾 `(os error N)` 中的數字，訊息的其他部分不讀取）。其他錯誤，以及早於這兩個欄位的 worker，兩欄皆記 `none`；runtime 無法驗證的值一律捨棄，錯誤訊息本身不記錄。

`Ingestion` 以 `append` 與 `finalize` 守住分塊順序、重送一致性、大小與摘要。`CaptureOperation` 管理合法轉換、主機提交與拉取結構化前置條件及終態事件。相同狀態可冪等重入，終態不可轉回活動狀態；非同步完成與取消的重播由 repository 在鎖內處理。唯一的回頭轉換是 `structuring` 回到 `awaiting_structuring`（`release_structuring`）：runtime 結構化供應者無法接受工作、回傳的結果通不過驗證，或這次呼叫以其他錯誤結束時，作業回到呼叫前的等待狀態，同一 `POST /v2/captures/{id}/structure` 可以重試，作業不會被記成失敗。取消不走這條回頭轉換，作業停在 `cancelled`。`CaptureCompleted` 保留完整完成時間，作為終止事件的時間來源。

當機後的修復只在 runtime 取得 App 資料目錄的獨佔鎖之後、於啟動時進行，請求不會執行這些修復。刪除採保守原則：暫時無法讀取（鎖定、權限或 I/O 錯誤）不是可刪除的證明；只要有任何擷取無法載入，就不刪除任何損毀的 ingestion 目錄。只有無法解析或遺失 metadata 且沒有擷取引用的 ingestion 目錄（以正規化 UUID 比對，忽略大小寫），以及位於 runtime app data 暫存目錄內的 worker 暫存檔（`capture-worker-source-`、`capture-workbench-speech-`、`capture-progressive-window-`）及語音工作階段暫存目錄（`capture-speech-session-` 開頭的目錄及其內容）會在啟動時移除；外部共用暫存目錄不動。`open` 的 ingestion 若來源比已接受的位移長，截回該位移；來源不見或比已接受的位移短，記為 `failed` 並立即到期：仍在等候輸入的擷取以 `ingestion_source_unavailable` 失敗並寫下終止的失敗事件，緊接著的到期清理就移除該 ingestion 目錄。引用它的擷取若不在等候輸入、也還沒進入終態（例如 `extracting`），或工作仍在執行，就仍保護它，來源留著。啟動時把 ingestion 或擷取記為失敗的 metadata 若寫不進磁碟，記憶體還原為寫入前的狀態，與磁碟一致；解析路徑或讀取來源發生 I/O 錯誤時同樣不改動。這些延後處理的 ingestion 在這個行程內不被任何到期清理刪除，只記一則不含路徑與內容的警告，下次啟動再試。

到期清理與啟動修復不同：它在啟動修復之後執行一次，之後每個通過 Host 與 Origin 檢查的請求（包括之後驗證失敗的）在處理前都先執行一次。擷取在最後一次更新超過保留期後到期，工作仍在執行時不會；ingestion 在到期時間已過，或種類與大小已超出現行上限時到期。引用它的擷取還沒進入終態或工作仍在執行時，ingestion 不會被刪除；啟動時延後處理的 ingestion 與引用它的擷取也不會。

重送的分塊與事件不會錯位或重複序號：分塊先截掉已接受位移之後的尾端，寫入並同步後才更新 metadata，事件序號以記錄中最後一筆完整事件為準。終止狀態已寫入但終止事件尚未寫入的擷取，除了啟動時補寫，也會在之後讀取擷取或讀取事件時重試補寫。各類尾端截斷、損毀事件列與錯誤注入案例的具體修復行為見 `packages/capture-runtime/tests/unit/test_streaming_repository.py`。

分塊的 `Content-Range` 結尾必須小於總長，否則回答 422 `invalid_chunk_headers`；大小超過上限仍是 413 `chunk_too_large`。新的擷取從 `extracting`（來源已就緒）或 `waiting_input` 開始。部分結果的 `coveredUntilMs` 只屬於錄音：文件不帶，整段轉錄的錄音在 worker 量得長度時（辨識說話者時，說話者辨識 worker 解碼整段錄音）才帶；沒有值時回應與 `partial.json` 都不寫這個鍵，不寫 null；0.10.x 文件部分結果存下的 0 讀成沒有。錄音沒有 OCR 投影：`GET /v2/captures/{id}/ocr` 對錄音回答 409 `ocr_unavailable`，不寫任何檔案，0.10.x 為失敗錄音寫下的 `ocr.json` 留在原處。

失敗的擷取以功能命名失敗代碼：一般的擷取失敗是 `extraction_failed`，被中斷的擷取是 `capture_interrupted`，擷取輸出通不過驗證是 `extraction_output_invalid`，匯入的來源讀不到是 `ingestion_source_unavailable`，runtime 沒有這種來源的擷取器是 `extraction_runtime_unavailable`（不可重試）。整段轉錄或辨識說話者時，語音辨識 worker 或說話者辨識 worker 執行失敗分別回報 `speech_recognition_worker_failed`、`speaker_identification_worker_failed`，階段 `extraction`，不可重試；語音辨識 worker 因記憶體不足失敗時（不論是否辨識說話者）改回報可重試的 `speech_recognition_memory_exhausted`；worker 的失敗類別與 allowlist 內的階段名稱只寫進 runtime 記錄，不放進失敗內容，也不記路徑、原文或 token。引擎在期限內未完成驗證時，漸進式與整段轉錄（包括說話者辨識）都回報 `requirement_unavailable`，存下的訊息是「Runtime requirement <id> could not be resolved within the bounded timeout.」。0.10.x 存下的舊失敗代碼（`progressive_*`、來源不可用）讀取時換成現行代碼；0.10.x 與 0.11.x 因為沒有讀到或聽到文字而存下的失敗，讀成 `extraction_failed`，保留原本的訊息與階段。metadata、事件與 OCR 投影的位元組都不變；主機回報的失敗代碼由主機決定，即使與舊代碼相同也原樣保留，即時事件與重啟後都不換。

失敗的 `retryable` 表示：不改變輸入與環境，再試一次同一個擷取可能成功。只有原因本質上是暫時的才是 `true`：資源忙碌或被中斷（`capture_interrupted`、`session_backpressure`、`session_cancelled`）、其他程式暫時佔用記憶體導致語音辨識記憶體不足（`speech_recognition_memory_exhausted`）、平常會回應的對象逾時（`ocr_worker_timeout`、`progressive_stall`、引擎在期限內未完成驗證的 `requirement_unavailable`）。相同輸入必定再失敗（輸出通不過驗證、來源不支援或讀不到、頁數上限、錄音解碼失敗、結構化模型以溫度 0 產生的無效結果），或從程式看不出原因（一般的 `extraction_failed`、`structuring_failed`、worker 失敗或結束）時是 `false`：不重試的主機損失較少，依 `retryable` 自動重送的主機不會無限重複同一個失敗。每個代碼的值與理由登記在失敗代碼清單（`problem_registry` 的 `DEFAULT_FAILURE_CODE_REGISTRY`），擷取各處由清單取值；只有 `requirement_unavailable` 依原因而定：引擎驗證逾時是 `true`，引擎或語音模型未安裝就緒，以及結構化供應者不可用時是 `false`。OCR 擷取的引擎原因（引擎未安裝就緒、運算計畫不可用或已失效、引擎驗證逾時、引擎執行錯誤）一律回報 `ocr_runtime_unavailable`，看不出原因，是 `false`。語音辨識因記憶體不足失敗回報 `speech_recognition_memory_exhausted`（`true`）；其他 worker 失敗仍維持 `speech_recognition_worker_failed`（`false`）與 `session_failed`（`true`）。runtime 內部不重試：worker 失敗即結束該筆擷取，`retryable` 只是回報給主機的判斷。

```mermaid
classDiagram
  Ingestion : append(chunk)
  Ingestion : finalize(source)
  CaptureOperation : transition(status)
  CaptureOperation : require_host_structuring(mode)
  CaptureOperation : require_pull_structuring(mode)
  CaptureOperation --> CaptureCompleted : completed_event
```

## 主要流程

```mermaid
sequenceDiagram
  participant API as 擷取 API
  participant UC as 業務用例
  participant Repo as StreamingRepository
  participant Domain as Ingestion / CaptureOperation
  participant Tasks as 任務生命週期
  API->>UC: 開啟、追加、完成上傳、啟動或取消
  UC->>Repo: 讀取或更新作業
  Repo->>Domain: 檢查順序、摘要與狀態
  Domain-->>Repo: 新狀態或領域錯誤
  Repo-->>UC: 持久化 checkpoint
  UC->>Tasks: 經注入的回呼排程或發出取消訊號
  UC-->>API: 合約結果
```

## 與其他上下文的關係

下游使用 OCR、語音轉寫與說話者分離的結果；原始擷取交給結構化。主機持有耐久的領域資料。

## 規則與資料來源

用例只接收 repository port、時鐘、驗證器及必要回呼，不讀取服務的私有欄位。Repository 保留既有鎖、JSON/JSONL 格式、idempotency 與事件序號；完成與主機提交共用完成寫入流程。

同一個 `clientRequestId` 與正規化後相同的啟動請求回傳既有作業，包含該作業已經失敗、取消或完成之後。`requireSpeechRecognitionGpu` 省略與 `false` 視為相同。原匯入已經刪除時，重送若仍帶原來的匯入 ID，也回傳該作業；終態擷取在明示刪除或到期清理之前都留著，即使匯入已經不在。重送若改帶另一筆匯入，只有正規化後的請求僅 `ingestionId` 不同，而且新匯入已就緒、不是原來那一筆，並與原來源的種類、摘要、大小、檔名和媒體類型相符，runtime 才回答 409 `capture_ingestion_mismatch`。來源證據不足，或還有其他欄位不同，回答 409 `idempotency_conflict`。主機可以接著以同一個請求識別碼查詢或刪除原擷取。

已知限制：runtime 回答 `capture_ingestion_mismatch` 之後、主機查到作業之前，若原擷取已被刪除或到期，這個請求識別碼可以再被另一筆啟動使用。查詢可能因此看到別筆擷取；採用之前要比對來源。

保留期仍是 `CAPTURE_RETENTION_HOURS`，預設 24 小時。到期清理依 `updated_at` 執行，不是準時刪除；進行中的工作會跳過。查詢不重置這段時間。

終止狀態先寫入 metadata，再追加事件。啟動時會檢查每個終止擷取的 `events.jsonl`；讀取 operation／事件時，僅重試先前因 I/O 錯誤而待修復的擷取；若缺少對應終止事件，以保存的狀態、進度及失敗錯誤補上一筆，序號接續修復後的記錄，並同步 metadata。已有對應終止事件不會重複追加。啟動修復遇到 I/O 錯誤會保留資料，只記錄不含路徑或內容的警告，留待後續讀取或下次啟動重試。
