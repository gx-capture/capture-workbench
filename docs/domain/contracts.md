# 執行環境合約

## 負責什麼、不負責什麼

定義 runtime 對外公開的格式：型別、操作、問題代碼、失敗代碼、版本，以及把這些內容打包成一份可驗證的合約集。所有主機（工作台、Cert Prep、LAW）只經這份合約與 runtime 溝通。

合約不是領域模型。各上下文有自己的領域物件，在自己的 `application` 與 `api` 層和合約型別互轉。合約不包含業務規則，也不知道任何上下文。

## 用語

用語見 [glossary](../../.agents/PLANS/ddd-refactor/glossary.md) 的「執行環境合約」。單版型別不再帶 `V2` 或 `V3` 字尾；`/v2` 路由、payload `schemaVersion` 與 `capture-document-v2.schema.json` 保持不變。合約改名只發生在合約發布。

## 組成

| 部分 | 程式 | 內容 |
| --- | --- | --- |
| 合約型別 | `capture_runtime.contracts` | Pydantic 定義的請求、回應與事件，欄位對外用 camelCase |
| 問題代碼 | `problem_registry` 的 `DEFAULT_PROBLEM_REGISTRY`，bundle 的 `problems` | HTTP 錯誤回應的代碼，各帶狀態碼與分類；HTTP 層只能選用已登記的代碼，不能另創 |
| 失敗代碼 | `problem_registry` 的 `DEFAULT_FAILURE_CODE_REGISTRY`，bundle 的 `failureCodes` | 失敗的擷取、安裝與模型安裝在 `error` 裡回報的代碼。擷取失敗代碼的可重試與否（不改變輸入與環境，再試一次可能成功）也登記在這裡，只在 runtime 內使用，不寫進 bundle；`requirement_unavailable` 與安裝的代碼由每次失敗自己決定。失敗本身一律帶 `retryable`。主機自行回報的結構化失敗沿用主機選的代碼，不受這份清單限制 |
| 合約集 | `contract_set`、`_contract_set_bundle` | 把型別的 JSON Schema、操作、問題代碼與失敗代碼組成一份不可變的 bundle，以 UTF-8 正規 JSON 的 SHA-256 識別 |
| 文件格式與發布 | `release` | `CaptureDocument` 的 schema 與發布 manifest，產出固定的位元組 |
| 產生檔 | `assets/contract-set.json`、`contract-set.sha256` | 由 `capture-runtime:generate-contracts` 產生，並複製到兩種 SDK |

## 不變條件

- 合約集的雜湊就是相容性的依據：雜湊相同的 runtime 與 SDK 相容。版本號只固定格式，不參與比對，所以發新版不會改變雜湊。
- 重構維持對外合約不變；`capture-runtime:check-contracts` 只驗證產生檔可由目前原始碼重現（本身不判斷是否允許變更合約）。有意的合約變更須經發布的合約影響分類與消費端關卡（見 [release runbook 的 Workflow map](../../.agents/GUIDES/release-runbook.md#workflow-map)）。
- 合約的每個列舉值都對應到概念集 `vocabulary/capture-vocabulary-v1.json` 的一個概念（`tests/unit/test_ubiquitous_language.py`）。概念集不進合約集，不影響雜湊。

```mermaid
classDiagram
  ContractSet : sha256
  ContractSet : schemas
  ContractSet : operations
  ContractSet --> ProblemRegistry : problems
  ContractSet --> FailureCodeRegistry : failureCodes
  ContractSet --> CaptureDocumentSchema : documentSchema
  ProblemRegistry --> ProblemDefinition : codes
  FailureCodeRegistry --> FailureCodeDefinition : codes
```

## 主要流程

主機連上 runtime 後先做探索：握手確認 runtime 就緒，讀合約索引，再依雜湊下載 bundle，算出雜湊並與 SDK 允許的清單比對。雜湊不在清單裡就停下，不送任何業務請求。

```mermaid
sequenceDiagram
  participant SDK as SDK（TypeScript、Python）
  participant RT as runtime /meta/v2
  SDK->>RT: 握手（bearer token）
  SDK->>RT: GET /meta/v2/contracts
  RT-->>SDK: 索引（sha256、href）
  SDK->>RT: GET /meta/v2/contracts/sha256/{digest}
  RT-->>SDK: bundle 位元組
  SDK->>SDK: 計算 SHA-256，比對允許清單與索引
  SDK-->>SDK: 相容才開始呼叫業務操作
```

## 與其他上下文的關係

六個 runtime 上下文都使用合約的值型別，合約不引用任何上下文（import-linter 檢查）。工作台主機、Cert Prep 與 LAW 經 SDK 使用合約：TypeScript 的 `@gx-capture/capture-runtime-client`（`packages/capture-runtime-client`）與 Python 的 `capture-runtime-client`（`packages/capture-runtime-client-python`）。兩種 SDK 的型別由合約產生，不手寫。

## 規則與資料來源

- 改合約型別後執行 `capture-runtime:generate-contracts`，在同一個 PR 提交 runtime 與兩種 SDK 的產生檔。
- 改變合約集雜湊就是合約變更：要發新版，兩個消費端也要升級並跑 consumer gate（見 [release runbook](../../.agents/GUIDES/release-runbook.md)）。
- 操作的問題代碼清單屬於合約集：增減任一操作的問題代碼都會改變合約集雜湊，該次發布需經消費端關卡。
- 新的錯誤種類先登記到問題代碼，再在 HTTP 層使用；作業的新失敗原因先登記到失敗代碼。同一個代碼只有在 HTTP 回應與失敗的作業都會用到時，才同時列在兩份清單。
- 較舊 runtime（0.10.x、0.11.x）存下、已不在合約裡的失敗代碼（`storage.common.RETIRED_FAILURE_CODES`）在讀取時換成現行代碼，檔案位元組不變。
- 0.13.0 是一次次版合約變更。runtime 與所有主機一起升級。`runtimeApiVersion` 維持 `"2.0"`，合約集版本與文件 `schemaVersion` 維持 `"2"`。

## 中文錄音的預期詞彙

`StartCapture.expectedTerms` 可省略或為 null。提供時須符合[預期詞彙的限制](speech.md#預期詞彙)。非錄音來源或指定其他語言的錄音會以 `invalid_expected_terms` 失敗，`retryable` 為 false。語音擷取引擎的 `CaptureEngine.expectedTermCount` 記錄使用的詞數，最小值為 1，沒有提示時可省略或為 null。

## 擷取引擎的裝置出處

`CaptureEngine.device` 與 `CaptureEngine.deviceName` 都是可省略、可為 null 的非空字串。共用的 `device` 欄位記錄執行的後端，對 OCR、語音與主機自訂的值保持開放。runtime 自己啟動的 Windows Ollama 依觀察到的實際執行，記錄 `cuda`、`rocm`、`vulkan` 或 `cpu`；觀察到 GPU 時，把 GPU 的描述寫在 `deviceName`。`cpu`、無法確認執行裝置與外部 Ollama 的 `deviceName` 是 null；無法確認執行裝置與外部 Ollama 的 `device` 也是 null。舊文件的 `device` 為 `local` 或 `remote`，或兩個欄位都沒有，在 `schemaVersion` `"2"` 下仍可讀取。

## 無字橫線

`OcrPageProjection.unwrittenLines` 是最多 10,000 項的清單，省略時為空。每一項（`OcrUnwrittenLine`）是頁面上印在文字旁、上面沒有字的一條橫線：

| 欄位 | 內容 |
| --- | --- |
| `start`、`end` | 橫線的兩端，與文字框使用相同的頁面像素座標；`start` 是閱讀方向上先出現的一端 |
| `textPosition` | `{ boxIndex, offset }`，或 null（同一列沒有文字） |

`boxIndex` 是同一頁 `boxes` 的索引。`offset` 介於 0 與該文字框的字元數之間：橫線位於這個字元之前，等於字元數時位於文字之後。字元以 Unicode code point 計算；JavaScript 字串以 UTF-16 計算長度，遇到基本多文種平面以外的字（例如「𠮷」）時須以 `Array.from(text)` 換算。

清單依橫線在文字中的位置排列，沒有 `textPosition` 的排在最後。只有 `recognized` 的頁面會有內容。清單為空不代表頁面沒有橫線，橫線也不一定是空格；判斷的範圍見[文件 OCR](ocr.md#無字橫線)。文字與文字框不包含橫線。

這個欄位只在 OCR 投影中，`CaptureDocument` 與 `RawCapture` 不變。先前存下、沒有這個欄位的投影仍可讀取。

## 未完成的語音片段

`RawCapture` 與 `CaptureDocument` 的 `warnings` 提供[未完成語音片段的數量](speech.md#未完成的片段)。

## 單次擷取的語音辨識 GPU 要求

`StartCapture.requireSpeechRecognitionGpu` 是嚴格布林值，預設 `false`，不可為 null。省略與明確的 `false` 相同，都沿用 runtime 既有的裝置偏好與 CPU 後援，並且在冪等比對時視為同一個請求。`true` 只要求這一次擷取的語音辨識以 GPU 執行。結構正確的請求仍回答 HTTP 202 與 `CaptureOperation`；要求無法滿足時，作業轉為 `failed`，沿用既有的失敗事件與作業錯誤，不另開同步的裝置選擇 API。

這個欄位只適用於 `recording`，`identifySpeakers` 為 true 或 false 都可以。其他來源設為 `true` 時，作業以 `invalid_speech_recognition_gpu_requirement` 失敗。已安裝的語音內容無法使用 GPU、沒有可用的 GPU，或被歸類的 GPU 執行失敗若要繼續就得改走 CPU 時，作業以 `speech_recognition_gpu_unavailable` 失敗。兩者的階段都是 `extraction`，`retryable` 都是 false。模型、解碼、取消、逾時與其他 worker 錯誤仍用各自的代碼。成功時語音擷取引擎的 `device` 仍是既有的 `cuda`，沒有新的出處欄位。說話者分離的 `device` 仍只描述它自己的執行。既有、沒有這個欄位的啟動請求，讀取時為 `false`。

## 依請求識別碼讀取與刪除擷取

| 操作 ID | 方法與路徑 | 必要標頭 | 成功 |
| --- | --- | --- | --- |
| `v2.captures.getByClientRequestId` | `GET /v2/captures/by-client-request-id` | `X-Idempotency-Key` | 200 `CaptureOperation` |
| `v2.captures.deleteByClientRequestId` | `DELETE /v2/captures/by-client-request-id` | `X-Idempotency-Key` | 204，空本文 |

標頭是啟動時的 `clientRequestId`，長度 1 到 128 個字元，與啟動擷取使用同一個標頭限制。缺漏、空字串或長於 128 個字元回答 422 `validation_error`。沒有、已刪除或已到期的擷取回答 404 `capture_not_found`。這兩條字面路由登記在同方法的 `/captures/{capture_id}` 之前，並使用既有的驗證與共通問題代碼。

查詢對仍保留的每一種狀態都成立，包含 `failed`、`cancelled` 與 `completed`。回應是既有的作業投影，不含存下的啟動請求，也不含預期詞彙。刪除的取消、等待與清理和 `DELETE /v2/captures/{capture_id}` 相同。查詢不更新 `updated_at`，因此不延長保留期。

`POST /v2/captures` 的相等檢查維持不變：同一個 `clientRequestId` 與正規化後相同的請求回傳既有作業。正規化後只有 `ingestionId` 不同，而且新的匯入已就緒、與原擷取不是同一筆匯入，並與原來源的種類、摘要、大小、檔名和媒體類型相符時，回答 409 `capture_ingestion_mismatch`。來源證據不足，或其他欄位不同（含標頭與本文不一致），仍回答 409 `idempotency_conflict`。啟動操作公布的問題代碼包含這兩個 409。

## 結構化生成選項

`StructuringBatch.numCtx` 維持正整數的傳輸格式，每個工作階段固定為 8192（`DEFAULT_STRUCTURING_NUM_CTX`），所有批次使用相同值。
`numPredict` 仍依各批次調整。自有與外部 Ollama 介接器使用的值，與主機供應者的工作階段 API 相同。
