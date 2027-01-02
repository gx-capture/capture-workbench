# 引擎供應

## 負責什麼、不負責什麼

引擎供應負責 runtime 所需引擎與模型的目錄、下載快取、安裝、驗證、啟用及移除，並透過 runtime API 提供需求與安裝作業資訊。它不執行 OCR、語音轉寫或說話者分離，也不保存主機應用的來源與領域資料。

## 用語

需求、安裝、安裝方式（`installKind`：安裝、更新、沿用）、引擎、引擎目錄、模型來源鎖與下載快取的定義見 [glossary 的引擎供應段落](../../.agents/PLANS/ddd-refactor/glossary.md#引擎供應)。程式、文件與公開合約沿用相同用語。

## 聚合與不變條件

引擎供應上下文依聚合分子套件（W6 定案）：
1. **安裝作業 (`installation`)**：`InstallationJob` 聚合根守住安裝狀態機（`InstallationStatus`）與不變條件。只有非終態能推進，終態不可再變更進度或下載位元組；進度介於 0.0 與 1.0；已下載位元組不大於總位元組，一旦增加就不再減少。第一次回報的正數總量就此凍結，之後的回報不能把它改大。
2. **需求 (`requirement`)**：`RuntimeRequirement` 實體描述需求識別碼、顯示名稱與就緒狀態。
3. **引擎目錄 (`catalog`)**：`EngineCatalog` 與 `EngineRequirementDescriptor` 描述需求的檔案規格與校驗雜湊。

一般安裝（`POST /v2/runtime/installations`）不接受結構化模型：它由結構化模型安裝選擇與安裝，請求寫 `structuring-model` 是驗證錯誤並指向模型安裝；查詢與結果仍用完整的需求識別碼。安裝作業的檔案錯誤分成逾時 `installation_timeout` 與其他 I/O 錯誤 `installation_io_failed`（先判斷逾時，因為逾時也是 I/O 錯誤）。下載連線失敗、讀取被中斷、網路逾時，或 HTTP 5xx、408、429，而整段網路中斷等待都沒有新進展時，同樣是 `installation_io_failed`，不是 `installation_unexpected`。0.10.x 存下、分不出是否逾時的舊檔案錯誤代碼讀成一般的 `installation_failed`；0.11.0 以前在下載重試用盡時存下的舊代碼讀成 `installation_io_failed`。兩者都保留原本的訊息與可重試旗標，檔案不改寫。模型安裝只在另一次嘗試可能成功時標為可重試：選項不在發布目錄、目錄的 profile 位元組不符，或拉下的模型摘要或大小與目錄不符時不可重試。卸載時，另一個行程正在安裝或檔案仍被開啟回答 409 `requirement_in_use`，其他失敗回答 500 `uninstall_failed`，訊息不含路徑。422 `requirement_disabled`（訊息「Structuring model management is not available in this runtime's structuring mode.」）的條件依路由而定。一般安裝與卸載只在主機（`host`）與外部 Ollama（`external-ollama`）模式下，對 `structuring-runtime` 與 `structuring-model` 回答它；一般安裝的請求先經過驗證，寫 `structuring-model` 在任何模式都是 422 `validation_error`，所以一般安裝實際只對 `structuring-runtime` 回答 `requirement_disabled`。模型選項（`GET /v2/runtime/structuring-model-options`）與開始模型安裝（`POST /v2/runtime/structuring-model-installations`）在內建 Ollama（`ollama`）以外的每個模式（主機、外部 Ollama、假供應者 `fake`）都回答它；讀取或取消既有的模型安裝作業不看模式。假供應者模式下，一般安裝與卸載照常交給安裝器。

```mermaid
classDiagram
  class InstallationJob {
    +str installation_id
    +str requirement_id
    +InstallationStatus status
    +float progress
    +int download_bytes
    +int downloaded_bytes
    +bool is_terminal
    +mark_running(now)
    +update_progress(value, now)
    +update_download(downloaded, total, now)
    +mark_completed(now)
    +mark_failed(code, message, retryable, now)
    +mark_cancelled(now)
  }
  class RuntimeRequirement {
    +str requirement_id
    +str display_name
    +str status
    +str error
  }
  class EngineCatalog {
    +get(requirement_id)
  }
  class EngineRequirementDescriptor {
    +str requirement_id
    +str display_name
    +tuple artifacts
    +tuple model_files
  }
  EngineCatalog --> EngineRequirementDescriptor : describes
```

## 主要流程

```mermaid
sequenceDiagram
  participant Host as 主機
  participant API as Runtime API
  participant UseCase as InstallRequirement / CancelInstallation
  participant Service as InstallationService
  participant Repo as InstallationRepository
  Host->>API: 提交安裝需求
  API->>UseCase: execute
  UseCase->>Service: create / cancel
  Service->>Repo: 建立或更新 InstallationJob
  Host->>API: 查詢安裝狀態
  API->>UseCase: GetInstallation / ListInstallations
  UseCase->>Repo: 讀取 InstallationJob
```

## 用例

| 中文 | 用例（程式名稱） | 說明 |
| :--- | :--- | :--- |
| 安裝需求 | `InstallRequirement` | 建立或取回安裝作業，並非同步執行下載、驗證與啟用 |
| 取消安裝 | `CancelInstallation` | 取消進行中或等待中的安裝作業 |
| 取得安裝作業 | `GetInstallation` | 依識別碼查詢單一安裝作業狀態 |
| 列出安裝作業 | `ListInstallations` | 列出目前所有已記錄的安裝作業 |
| 卸載需求 | `UninstallRequirement` | 在無進行中擷取與安裝時，釋放暖 worker 並移除安裝之引擎 |
| 查詢需求清單 | `ListRequirements` | 查詢可用的執行環境需求與當前安裝狀態 |

桌面應用的設定 › 辨識功能在使用者確認引擎名稱與大小之後，才透過 `runtime_uninstall_requirement` 呼叫卸載需求。已經做好的文件與逐字稿留在主機，不會跟著引擎刪除。

## 與其他上下文的關係

文件 OCR、語音轉寫與說話者分離使用本上下文供應的引擎與模型；結構化使用供應的 Ollama runtime。worker 的推論與結果解析由各引擎上下文負責。

引擎供應定義 `RequirementInstaller`、`StructuringRequirementInstaller` 與 `ManualActionRequiredError`。`SystemRequirementInstaller` 依目錄列出並安裝引擎，並透過 `StructuringRequirementInstaller` 委派結構化需求的查詢與安裝。

## 規則與資料來源

領域模型位於 `capture_runtime.provisioning.domain`。用例位於 `capture_runtime.provisioning.application.use_cases`。目錄載入、檔案下載、快取與安裝儲存庫位於 `capture_runtime.provisioning.infrastructure`。HTTP 就緒檢查、需求及需求安裝路由位於 `capture_runtime.provisioning.api.runtime`。公開型別由 `capture_runtime.contracts` 定義，在 API 與 application 邊界與領域物件互轉。

## 一個需求的多個內容

一個需求可以是單一交付（`artifacts`、`modelFiles`、`unavailableReason`），也可以改為 `contents`。每個內容的 `id` 是 `cuda` 或 `cpu`，並各自遵守同一套完整性規則。發行目錄的 `speech-recognition` 一定同時提供 `cuda` 與 `cpu`，只有其中一種的發行會被發行工具擋下。沒有 `contents` 的需求（OCR、說話者分離、直書日文閱讀器，以及 0.9.0 以前發行目錄裡的語音）在每台機器上的行為與單一交付相同；`CAPTURE_SPEECH_RECOGNITION_VARIANT` 不影響它。這個變數套用在任何帶有 `contents` 的需求上；目前只有 `speech-recognition` 有 `contents`。

`CAPTURE_SPEECH_RECOGNITION_VARIANT` 為 `auto`（未設定時的預設）、`cuda` 或 `cpu`，在程序啟動時驗證，其他值會使程序無法啟動。`auto` 在 Windows 且 `%SystemRoot%\System32\nvcuda.dll` 是檔案時偏好 `cuda`，否則偏好 `cpu`。非 Windows、沒有 `SystemRoot`，或該路徑不是檔案，都視為沒有驅動。目錄有偏好的內容就用它。`auto` 而目錄沒有該內容時，改用目錄裡現有的內容（先用偵測到的，否則就是唯一的那一個）。因此目錄只有 `cuda`、變數是 `auto`、機器沒有驅動時，需求仍可安裝，大小是 `cuda` 內容扣掉這台電腦下載快取之後還要下載的大小。`cuda` 與 `cpu` 強制該內容，不看驅動。被強制的內容不在目錄裡時，需求狀態是 `unavailable`，`downloadBytes` 為 null。列出需求與安裝由同一個函式決定內容。

內容在取得安裝鎖、且確認尚未安裝之後選定一次，寫入 `active.json`（`stateVersion` `"3"`；有 `contents` 的需求另記 `contentId`）。就緒與啟動讀這筆記錄，不再偵測驅動。卸載不讀這筆記錄：它刪掉該需求的整個目錄，並釋放每個內容的快取下載；另一個需求識別碼仍使用的摘要則保留。已就緒時再次安裝是空操作，不會下載另一個內容。要換內容須先卸載再安裝。

安裝及啟用完成後，版本目錄（`versions/<產物版本>/`，只有模型的單元也一樣）會以原子寫入保存 `verified-files.json`，放在 `worker/`、`model/` 之外；它隨版本目錄一起移除，卸載後才完成的驗證不會把它寫回。驗證紀錄綁定紀錄格式版本、需求識別碼、產物版本、內容識別碼（若有）、已啟用的工作程序封存檔與模型清單摘要，以及每個檔案的相對路徑、大小、修改時間，以及 Windows 上的建立時間（奈秒）。重新啟動時，只有這些資料與目前的檔案快照完全一致才沿用驗證結果，同樣大小的改寫若還原修改時間便不會被偵測，其信任範圍與程序內的驗證快取相同。安裝時、任何檔案 stat 改變時，或紀錄缺少、無法讀取及無效時，都會執行完整 SHA-256 驗證；成功後重寫紀錄，失敗則不再信任舊紀錄。卸載、重新安裝與移除非使用中版本時，紀錄隨對應檔案移除。

尚未安裝時，`GET /v2/runtime/requirements` 的 `downloadBytes` 是這台機器預計還要下載的位元組數。依選定內容的 worker 與模型各自使用的下載器扣掉快取裡已有的檔案。同一個快取中，相同摘要只算一次；不使用快取的下載器逐檔計算。快取是否算數，用的是還原快取時、計算摘要之前的那個檢查：路徑是該檔的 SHA-256，而且是預期大小的普通檔案，不計算摘要。大小不符、符號連結，或快取讀不到（權限、路徑壞掉），都不扣，讀不到時回完整大小，不把列出需求變成錯誤。續傳紀錄裡已經收到的位元組不扣：那個檢查不看 `.part` 側錄，而打開續傳計畫可能刪掉對不上的紀錄，所以列出需求不讀它。全部都在快取裡時，合約不允許 0，欄位就省略。只有 `installable` 且 `installStrategy` 為 `runtime-catalog` 時，省略才表示不需下載。其他安裝方式（如 `winget`）省略時，大小未知。已安裝時狀態是 `ready`，大小仍是已安裝內容的大小，也就是移除時會釋出的大小，不看快取，即使之後驅動或覆寫改變也一樣。

安裝作業開始時，用相同檢查凍結預計下載的檔案與 `downloadBytes` 總量。快取還原要等整個檔案的摘要驗證通過才回報一次進度。若其他程序在安裝開始後才補齊預計下載的檔案，驗證通過後才把該檔計入 `downloadedBytes`。驗證失敗時，從網路重新下載，仍只計入開始時列為要下載的檔案。`downloadedBytes` 不超過凍結的總量，已下載量和安裝進度 `progress` 都不倒退。預計下載量為零時，兩個位元組欄位都省略，畫面顯示「正在安裝」與整體進度，完成時 `progress` 為 1。語音需求的每個內容都讓公開的 `artifact` 保持 null，主機不會在部分機器上自行開始下載 worker。

結構化模型的大小來自模型目錄，不走這個下載快取，列出與安裝都不扣快取。只有模型的引擎單元走同一條下載，跟 worker 一樣扣快取。

## 共用下載快取

下載快取以 SHA-256 為鍵。列出尚未安裝的需求，以及安裝開始時凍結的網路總量，用的是還原之前的那個便宜檢查（摘要路徑、普通檔案、大小相符），不算摘要，也不讀續傳側錄。快取未命中時，以 `<root>/.locks/<sha256>.lock` 的跨程序排他鎖序列化同一內容的下載，持鎖至發布與儲存完成；同程序的並行安裝也使用這把鎖。取得鎖後再次驗證快取，重用其他安裝完成的內容。等待可取消，沒有總逾時；持有程序終止後由作業系統釋放鎖，後續下載可續傳留下的部分檔案。鎖檔保留，閒置清理排除 `.locks`。

## 應用更新後的引擎沿用與更新

應用程式更新後，引擎目錄裡同一需求的新版本可能與這台電腦已安裝的內容完全相同，也可能已有變動。判斷是否相同依賴內容雜湊（`contentSha256`），只計入 worker 封存檔的 SHA-256、位元組大小與進入點，以及模型的進入點和每個檔案的相對路徑、位元組大小與 SHA-256；下載 URL、修訂號、授權資料與 `artifactVersion` 不計入內容識別。

語音辨識與說話者分離的 worker 不含對外合約的模組（#681）：合約型別、失敗代碼登錄、需求識別碼與 API 版本都不在封存檔內，所以只改合約的版本不會讓這些引擎重新下載。`test_contract_free_workers.py` 依 PyInstaller 的方式追蹤匯入並擋下再次納入。文字辨識的 worker 仍包含合約型別，合約變更時其內容會改變。

`RuntimeRequirement.installKind` 只在 `status` 為 `installable`、且屬於 runtime 目錄供應的引擎（`text-recognition`、`speech-recognition`、`speech-recognition-high-accuracy`、`speaker-diarization`、`vertical-japanese-reader`）時出現，結構化需求不帶這個欄位：

- `install`：這台電腦上尚未安裝該需求的任何交付。
- `update`：這台電腦已有較早的交付，且新版內容與之不同。`downloadBytes` 仍代表這台電腦還需要下載的位元組數（共用下載快取已有的檔案不重複計算）。安裝時把缺少的檔案下載到新目錄、啟用新版本後，再移除舊目錄。
- `reuse`：這台電腦已有內容識別相同的較早交付（只有發布它的版本不同）。`downloadBytes` 省略、不下載檔案；安裝時只對已安裝的每個檔案完整重新計算 SHA-256，全部符合就記錄新版本。

`RuntimeInstallation.installKind` 在安裝作業開始時固定為當下需求的 `installKind`（結構化安裝不帶這個欄位）。整個機制不新增任何失敗代碼、需求狀態或安裝狀態。

runtime 啟動時會主動為每個 `installKind` 為 `reuse` 的需求建立一筆 `installKind: "reuse"` 的安裝作業，透過一般安裝佇列每次執行一筆，並在 `GET /v2/runtime/installations` 回報 `progress`（已雜湊位元組的比例），不帶 `downloadBytes`。背景重驗進行期間，需求仍維持 `installable` 與 `installKind: "reuse"`，不算就緒；驗證完成後才轉為 `ready`。若有任一檔案雜湊不符，安裝以既有的 `installation_failed`（可重試）失敗，需求轉為 `installable`、`installKind: "update"` 並帶上應下載大小。主機自行對 `reuse` 需求送出安裝請求時，作業同樣是 `reuse`：只做相同的重驗，絕不下載，失敗時同樣讓需求轉為 `update`，由主機先顯示下載大小再請使用者決定。背景重驗進行中時，同一需求的安裝請求直接回應那筆進行中的 `reuse` 作業，不另建作業；請求的冪等金鑰綁定到那筆作業，重送同一請求仍得到它，金鑰用於其他請求則是 409 `idempotency_conflict`。`reuse` 作業取得安裝鎖後再判斷一次：若等待期間需求已被移除，作業結束且不做任何事，不算失敗。安裝作業與需求清單的 `installKind` 由同一個函式決定。因此 `installKind` 為 `reuse` 的需求與安裝作業都不帶 `downloadBytes`，合約與兩個客戶端都拒絕兩者同時出現。已就緒的引擎再送安裝請求時，作業不帶 `installKind`。

離線時，`reuse` 不需要網路連線即可完成；內容已改變的引擎則維持 `installable` / `update` 與其下載大小，在沒有連線時執行安裝會以 `installation_io_failed` 失敗。不論是哪一種更換，舊目錄都在新版本啟用後才移除。

內部的 `active.json` 在 `stateVersion` `"3"` 新增 `contentSha256` 與 `installDirectory` 欄位；只有模型的單元（`speech-recognition-high-accuracy`、`vertical-japanese-reader`）的 `active-model.json` 在 `stateVersion` `"2"` 新增相同的兩個欄位，它的內容識別不含 worker。沿用只改寫這份紀錄：`artifactVersion` 改為新版本，`installDirectory` 仍指向原本的目錄，檔案不搬動；中途中斷時舊紀錄不變，下次啟動再試一次。`"1"` 與 `"2"` 紀錄仍可讀取，它們沒有內容識別，沿用時由完整重新計算的雜湊決定。較舊的 runtime 讀到 `"3"` 紀錄會視為尚未安裝，並安裝到自己的目錄中，待自己的版本啟用後才移除較新的目錄。

從較早的 `cuda` 語音辨識安裝拆出 `speech-recognition-high-accuracy` 時，runtime 不重新下載，而是把舊目錄中的模型檔案納管為這個單元：啟動時以一個 `reuse` 安裝作業進行；`speech-recognition` 的安裝或更新開始前若尚未納管，也在同一個作業中先納管。做法是先以硬連結把檔案放到單元的暫存目錄（硬連結失敗時改為複製，但磁碟剩餘空間須至少為這些檔案的大小加上 512 MiB），依新版引擎目錄對每個檔案計算完整 SHA-256，移入版本目錄並以單次原子寫入 `active-model.json` 啟用；啟用後才從舊的 `speech-recognition` 目錄刪除只屬於該單元的檔案（兩者共用的授權等檔案保留），因此解除安裝這個單元後不會再被納管。納管失敗時不會刪除任何舊檔案。檔案雜湊不符時，該單元轉為 `update` 並帶上下載大小，由使用者決定是否下載；磁碟空間不足以複製時，作業以 `installation_io_failed` 失敗，單元仍為 `reuse`，之後再試。中斷於啟用前而留在版本目錄的檔案，會在下次納管前先移除。`speech-recognition` 更新時會保留仍存有該單元檔案的舊版本目錄；若更新使用與舊目錄相同的 `artifactVersion`，舊目錄先改名保留，不在替換時刪除。這些目錄直到 `speech-recognition-high-accuracy` 安裝完成後的下一次 `speech-recognition` 更新，或解除安裝 `speech-recognition` 時才移除。已安裝的單元在改用 `cpu` 內容後，即使紀錄屬於較早的版本，仍列為 `ready` 並註明不使用，可以解除安裝。

## 下載的網路中斷

引擎產物（整份 worker 封存，以及 `.zip.001` 這類分段）和直接模型檔共用 `NetworkOutageRetry`。要不要重試看失敗從哪裡來，不看例外型別。會重試的是 HTTP 層的失敗：送出請求與收到回應標頭、讀取本體、關閉回應時的連線失敗、讀取中斷與網路逾時，以及 HTTP 5xx、408 與 429。HTTP 層丟出的裸 `OSError`（Windows 可能這樣回報被中止的連線）在那個邊界就當成傳輸失敗，不靠錯誤號碼判斷。在 Windows 上實測，伺服器關閉連線時 httpx 回報 `RemoteProtocolError`，連線被重設時回報 `ReadError`；兩者都是傳輸失敗。大型產物分段下載前會先探測一個位元組的 Range：探測遇到傳輸失敗或暫時性狀態碼一樣交給這個重試，等待後再探測一次；其他錯誤狀態碼（例如 404）照原樣失敗，只送一次請求；只有 200，或不是所探測範圍的 206、416，才改用單一串流。其他 4xx、摘要或大小不符、取消都不重試。

本機的工作失敗不重試，原本的錯誤立刻往上傳：配置與開啟部分檔、寫入、落盤、計算摘要。磁碟已滿或權限不足的失敗代碼是 `installation_io_failed`，本機逾時是 `installation_timeout`。存寫續傳紀錄失敗則不中止下載：紀錄只標成過期，留在磁碟上的舊紀錄記載的位元組比實際少，下一個檢查點再存一次。唯一立刻停下的紀錄失敗是倒回重下時刪不掉過期的續傳紀錄：舊紀錄此時記載的位元組比即將重寫的多，所以下載停下，部分檔與續傳紀錄都保留，之後的嘗試不會覆寫紀錄仍然記載的位元組。

等待序列是 `NETWORK_OUTAGE_BACKOFF_SECONDS`：1、2、4、8、16、32 秒，合計 63 秒，大約一分鐘，用來撐過短暫斷線（例如切換 Wi-Fi）。只有沒有新進展的嘗試才沿著這個序列往下等。進展是指已存的位元組超過這次下載曾經存過的最多位元組：某次嘗試超過時，序列從頭再來，所以一直有進展的下載不會因為稍早的中斷而放棄；不理會 Range、每次從頭給一小段就斷線的伺服器只是把同樣的位元組重寫一遍，不算進展，等待照樣會用完。每次嘗試都從已經收到的位元組續傳，Range 與完整性檢查維持不變。取消若發生在等待期間，下載立刻停下，不把剩餘的秒數睡完；已取消的模型下載不會先計算磁碟上部分檔的摘要。

63 秒只算等待，不含嘗試本身。每次嘗試都卡到 120 秒的讀取逾時時，七次嘗試大約 15 分鐘後才回報失敗。總經過時間不設上限（2026-12-02 決定，#509）。

重試用盡時安裝作業的失敗代碼是 `installation_io_failed`。部分檔與續傳紀錄留在磁碟上，使用者再試一次會從那些位元組接著下載。
