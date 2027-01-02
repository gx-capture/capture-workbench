# 通用語言（Ubiquitous Language）

狀態：**定案**（2026-10-26）。這張表是命名的依據：畫面、文件、程式、合約用同一個詞。新增或改名時，同一個 PR 更新這張表。

## 擷取

| 中文     | 程式名稱                          | 意思                                                       |
| -------- | --------------------------------- | ---------------------------------------------------------- |
| 來源     | `CaptureSource`                   | 送進 runtime 的一份 PDF、圖片或錄音，以 SHA-256 識別       |
| 匯入     | `Ingestion`、`IngestionChunk`                                    | 分塊上傳來源的過程，完成後才能開始擷取                     |
| 擷取作業 | `CaptureOperation`、`CaptureCompleted`、`PageLocator`、`TimeRange` | 對一份來源的一次擷取；狀態依 `CaptureStatus` 前進 |
| 依請求識別碼查詢 | `clientRequestId`、`X-Idempotency-Key` | 以啟動時的 `clientRequestId` 讀取或刪除仍保留的擷取作業；識別碼放在標頭，不放進網址 |
| 擷取事件 | `CaptureEvent`                    | 擷取作業的進度、片段、結束等事件，經 SSE 送給主機          |
| 原始擷取 | `RawCapture`                      | 引擎讀出的片段與出處，尚未結構化                           |
| 片段     | `RawCaptureSegment`               | 一段文字，帶頁碼或時間位置，語音的片段可帶說話者           |
| 擷取文件 | `CaptureDocument`、`CaptureBlock` | 結構化後交給主機的文件與它的區塊                           |

## 文件 OCR

| 中文       | 程式名稱                 | 意思                                                             |
| ---------- | ------------------------ | ---------------------------------------------------------------- |
| 運算計畫   | `compute plan`、`ComputePlanSelection`、`ComputePlanPolicy`      | 預檢後選定的 GPU（DirectML）或 CPU 執行方式                      |
| 執行證據   | `execution evidence`、`DirectMlExecutionEvidence`、`SessionDeviceProof` | DirectML 實際執行了模型節點的證據；不在合約裡                    |
| OCR 設定檔 | OCR profile              | 模型、字典、前處理與版本的組合，id 由 `pipeline.json` 的雜湊產生 |
| OCR 投影   | `CaptureOcrProjection`   | 每頁的文字、區塊、信心值與出處                                   |
| 閱讀順序   | `reading order`、`PageReadingOrder`、`PageRegion`、`BoundingBox`、`OcrPage` | 依版面決定區塊的先後，含直書與多欄                               |
| 直書閱讀器 | vertical reader          | 讀直書日文頁面的選用元件（NDLOCR-Lite）                          |
| 無字橫線   | `unwrittenLines`、`OcrUnwrittenLine`、`UnwrittenLine` | 頁面上印在文字旁、上面沒有字的橫線，例如填空的底線、表單欄位的線、註腳分隔線。只回報位置，不判斷用途，也不寫入文字 |
| 文字中的位置 | `textPosition`、`OcrTextPosition`、`TextPosition` | 某一頁的第幾個文字框，以及該框文字的第幾個字元之前 |

## 語音轉寫與說話者分離

| 中文       | 程式名稱                 | 意思                                                                                                   |
| ---------- | ------------------------ | ------------------------------------------------------------------------------------------------------ |
| 逐字稿     | `transcript`、`SpeechTranscript`、`SpeechTranscriptSegment`、`SpeechWord`、`RepetitionLoopPolicy` | 語音轉成的文字與時間                                                                                   |
| 未完成片段 | `UnfinishedChunk` | 對半切分再試後仍達到生成上限或陷入重複迴圈的辨識片段；語音辨識內部以停止原因與錄音中的起訖位置計算警告的片段數 |
| 分窗       | `window`、`AudioWindow`、`WindowSlicingPolicy`                                                     | 串流語音時每次送給模型的 120 秒音訊，前後重疊 30 秒                                                    |
| 封存片段 | `SealedSegment` | 串流語音時已經發布、文字不再變更的一句話，時間以錄音為準；後一個視窗重複聽到同一句時只延長時間 |
| 語音出處 | `SpeechProvenance` | 語音 worker 記錄辨識所用的模型、摘要、裝置、耗時與預期詞彙數；runtime 轉成合約的 `CaptureEngine` |
| 暖 worker  | warm worker              | 擷取結束後保留模型、供下一次擷取使用的 worker 行程                                                     |
| 語音模型   | speech recognition model | 轉寫用的 TEA-ASR 模型（`CAPTURE_SPEECH_RECOGNITION_MODEL`）：`auto` 在 `cuda` 套件且已安裝高準確度語音辨識單元時載入 TEA-ASR 1.1，否則載入 TEA-ASR 1.1 mini |
| 高準確度語音辨識 | `speech-recognition-high-accuracy` | 僅供 `cuda` 語音辨識使用的選用模型單元（TEA-ASR 1.1）；未安裝時 `auto` 改載入 TEA-ASR 1.1 mini |
| 預期詞彙   | expected terms、`expectedTerms` | 主機提供的中文錄音可能用詞，供語音辨識參考。擷取出處以 `expectedTermCount` 記錄使用的詞數。 |
| 語音辨識 GPU 要求 | `requireSpeechRecognitionGpu` | 單次擷取要求語音辨識以 GPU 執行、不改用 CPU。省略或 `false` 沿用 runtime 的偏好與後援。只作用於該次擷取的語音辨識，不約束說話者分離 |
| 可用認可記憶體 | free commit | 系統認可上限減去已認可總量（Windows）；常駐語音 worker 依此決定載入前是否釋放另一個模型 |
| 說話者片段 | `SpeakerTurn`、`SpeakerAssignment`、`SpeakerSegment`、`TimedWord`、`TurnTimeline` | 一位說話者連續發言的時間範圍、對齊結果與時間軸聚合                                                     |
| 說話者     | `CaptureSpeaker`、`SpeakerSample`                                                 | 擷取文件裡的一位說話者與試聽片段                                                                       |

## 結構化

| 中文           | 程式名稱                                                                                                                   | 意思                                              |
| -------------- | -------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------- |
| 結構化         | structuring                                                                                                                | 把原始擷取整理成擷取文件；可由 runtime 或主機負責 |
| 結構化工作階段 | `StructuringSession`、`StructuringBatch`、`StructuringSemanticBlock`、`BatchPlanningPolicy` | 主機負責結構化時，分批提交的過程與語意區塊聚合    |

## 引擎供應

| 中文       | 程式名稱                                                      | 意思                                                               |
| ---------- | ------------------------------------------------------------- | ------------------------------------------------------------------ |
| 需求       | `RuntimeRequirement`                                          | runtime 需要的一個元件，例如 `text-recognition`、`speech-recognition` |
| 安裝       | `InstallationJob`、`RuntimeInstallation`、`InstallationStatus` | 下載、驗證、啟用一個需求的過程與作業狀態機                         |
| 引擎       | engine、worker                                                | 另外打包、以 JSON-lines 協定與 runtime 溝通的程式                  |
| 引擎目錄   | `EngineCatalog`、`EngineRequirementDescriptor`                | 每個需求的 worker、模型檔、版本與雜湊                              |
| 模型來源鎖 | model source lock                                             | 發布時核可的模型來源、版本與雜湊                                   |
| 下載快取   | engine cache                                                  | 本機共用、以 SHA-256 為鍵的下載內容                                |
| 安裝方式   | `RuntimeInstallKind` (`installKind`)                          | 需求尚未就緒時區分全新安裝（`install`）、更新（`update`）與沿用（`reuse`） |
| 沿用       | `reuse`                                                       | 應用更新後已安裝內容雜湊不變，重驗磁碟檔案後直接沿用、不重新下載   |
| 更新       | `update`                                                      | 應用更新後內容雜湊改變，下載缺少的檔案並啟用新版本後移除舊目錄     |

## 執行環境合約

| 中文     | 程式名稱     | 意思                                                                                 |
| -------- | ------------ | ------------------------------------------------------------------------------------ |
| 合約集   | contract set | 所有公開型別、操作、問題代碼與失敗代碼；雜湊相同的 runtime 與 SDK 相容               |
| 問題代碼 | problem      | HTTP 錯誤回應的代碼（`problem_registry`，bundle 的 `problems`）                      |
| 失敗代碼 | failure code | 失敗的作業在 `error` 回報的代碼（`problem_registry`，bundle 的 `failureCodes`）      |

## 工作台主機

| 中文             | 程式名稱                                         | 意思                                                       |
| ---------------- | ------------------------------------------------ | ---------------------------------------------------------- |
| 文件庫           | `LibraryStore`、`LibraryIndex`、`StoredDocument` | 主機保存的來源檔與擷取結果；耐久資料由主機持有             |
| sidecar          | `SidecarConnection`                              | launcher 啟動的 runtime 行程，以及連它所需的端點與 token   |
| runtime manifest | `capture-runtime-manifest.json`                  | 隨產品發布的 runtime 版本與執行檔雜湊，啟動前先驗證        |

## W6 補正的引擎結果物件

| 中文 | 程式名稱 | 意義 |
| --- | --- | --- |
| 語音辨識結果 | `SpeechRecognitionResult` | Adapter 交回的逐字稿、裝置、模型與耗時；由轉寫用例轉成聚合。 |
| 分窗逐字稿 | `WindowTranscript` | 單一音訊窗的辨識片段、引擎與警告。 |
| 分窗逐字稿片段 | `WindowTranscriptSegment` | 音訊窗內一句的文字、時間範圍與詞。 |
| 說話者分離結果 | `DiarizationResult` | Worker 解碼後的說話者片段、裝置、模型與耗時。 |

## 領域錯誤與正式政策

| 中文 | 程式名稱 | 意義 |
| --- | --- | --- |
| 匯入轉換錯誤 | `IngestionTransitionError` | 分塊或來源狀態不允許所要求的操作。 |
| 來源大小超出限制 | `IngestionSourceSizeExceededError` | 來源大小超過該種類所允許的上限。 |
| 來源大小政策 | `SourceSizePolicy` | 依來源種類判定允許的位元組上限及錄音特徵檢查需求。 |
| 擷取轉換錯誤 | `CaptureTransitionError` | 擷取狀態不允許所要求的操作。 |
| 工作階段轉換錯誤 | `SessionTransitionError` | 批次順序或工作階段狀態不允許提交。 |
| 已退役的 profile 錯誤 | `RetiredStructuringProfileError` | 新開的工作階段帶有消費者前綴的舊 profile 識別碼；只有 0.10.x 存下的工作階段保留它。 |
| 結構化驗證錯誤 | `StructuringValidationError` | 語意輸出無法安全投影。 |
| 批次摘要衝突 | `StructuringSessionDigestConflictError` | 提交與已規劃的批次摘要不同。 |
| 運算候選 | `ComputeCandidate` | 已排名且帶有證據 assessment 的裝置候選。 |
| 區域介面 | `RegionLike` | 閱讀計畫所需的文字與幾何欄位。 |
| 頁面偏斜估計 | `SkewEstimate` | 閱讀順序分析的角度及一致性。 |
| 版面分析框 | `AnalysisBox` | 校正偏斜後用於判斷閱讀順序的文字框，保留來源位置。 |
| 文章計畫 | `ArticlePlan` | 多欄文章的來源區域與角色。 |
| 前置署名計畫 | `FrontMatterSignaturePlan` | 頁面前置署名的來源關係。 |
| 閱讀計畫 | `ReadingPlan` | 順序、振假名、來源位置與版面診斷。 |
| 模型安裝 | `ModelInstallation` | 結構化模型安裝作業的狀態聚合。 |
