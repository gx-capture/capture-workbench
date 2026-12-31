# 文件 OCR

## 負責什麼、不負責什麼

選擇運算計畫、讀取文件頁面、保留來源與版面證據，並依完整版面演算法決定閱讀順序。不持有擷取任務或下載生命週期。

## 用語

用語與公開領域類別見 [glossary](../../.agents/PLANS/ddd-refactor/glossary.md)。概念 ID 與合約值映射以 `capture-vocabulary-v1.json` 為準。

文字辨識的需求 ID 與出處 `engine` 都是 `text-recognition`。模型是 `pp-ocrv6-medium`，裝置為 `directml` 或 `cpu`。運算計畫透過 `gpu` 或 `cpu-fallback` 回報所選模式。

## 用例

| 操作 | 程式名稱 | 說明 |
| --- | --- | --- |
| 擷取頁面文字 | `ExtractPageText` | 辨識頁面並建立投影實際使用的領域頁面。 |
| 規劃閱讀順序 | `OrderPageRegions` | 保留來源位置、版面角色與振假名關係。 |
| 選擇運算計畫 | `SelectComputePlan` | 依排名與可觀測證據選擇裝置或保持未定。 |
| 驗證執行證據 | `VerifyExecutionEvidence` | 確認實際執行了 DML 工作。 |

## 聚合與不變條件

`ComputePlanPolicy` 依既有排名及逐顯卡 assessment 選擇裝置；較高順位證據不明時不退回較低順位或 CPU。`OcrPage` 與 `PageRegion` 保留頁面文字與幾何。`PageReadingOrder` 使用完整的 `ReadingPlan` 演算法，含直書、多欄、振假名與不完整幾何的保守退路。`DirectMlExecutionEvidence` 與 `SessionDeviceProof` 驗證實際節點與裝置證據。

橫排頁面優先處理振假名。若校正偏斜後，垂直空白寬於 1.5 個行高且延伸超過區域高度的一半，兩側又有至少三列長文字相對、分布超過空白長度的四分之一，就由左至右逐一讀完各面板或各欄。上下橫跨的標題列與工具列仍在原位。單一對話、時間欄、短標籤與局部卡片維持原順序。同一列若有三個以上上下緣對齊、彼此相隔超過 1.5 個行高的長格（選項列、表單欄位、表格列），這一列不算面板的證據，因此這類格狀版面與三欄以上各行對齊的頁面也維持原順序。表格或表單若恰有兩欄長文字符合相同條件，仍會按欄讀取。面板已經依序排列時，計畫維持未套用。

若一欄的段落之間夾有表格，格子裡的短字串可能不足以判斷分欄，格子間的空白也可能比欄間更寬。尋找欄界時，將同列的格子暫視為一行，寬度參考上下跨過首尾格中心的文字行。至少要有三列符合條件，每列至少三格、兩處間隔寬於 1.5 個行高，且至少一格寬度不超過四個行高。寬於八個行高的文字另行判斷，避免把鄰欄的內文算進表格。表格以外也須有至少一對長文字分列欄界兩側，避免把表內的長備註當成另一欄。這些範圍只用來判斷欄界，輸出保留各格原有的文字、位置與欄內順序。

這項判斷有兩種已知限制。欄內的表格若每列只有兩格，或上方或下方沒有同欄的內文，左右兩欄仍可能逐列交錯。表格每列的最後一格若是長備註，上下又各有一行與前幾格同寬的文字，備註可能被當成另一欄；這種情形只見於隨機產生的版面，189 頁真實文件中沒有出現。

```mermaid
classDiagram
  ComputePlanPolicy --> ComputePlanSelection
  PageReadingOrder --> ReadingPlan
  OcrPage *-- PageRegion
  DirectMlExecutionEvidence *-- SessionDeviceProof
```

## 主要流程

```mermaid
sequenceDiagram
  participant Preflight as 硬體預檢
  participant Select as SelectComputePlan
  participant Extract as ExtractPageText
  participant Adapter as ONNX OCR adapter
  participant Order as OrderPageRegions
  participant Verify as VerifyExecutionEvidence
  participant Projection as OCR 投影
  Preflight->>Select: 已排名的顯卡 assessment
  Select-->>Preflight: GPU、CPU 或證據不明
  Extract->>Adapter: 讀取頁面
  Adapter->>Verify: 驗證實際 DML 執行
  Adapter->>Order: 完整版面閱讀計畫
  Adapter-->>Extract: 文字、區域與 audit metadata
  Extract->>Projection: 領域頁面與原始 metadata
```

## 與其他上下文的關係

擷取上下文呼叫 OCR 用例；引擎供應提供已安裝的 worker 與模型。Worker JSON frame、公開 provenance 及投影格式維持原有合約。

## 規則與資料來源

公開 port 以結構型別定義。投影讀取 `ExtractedPage` 的領域頁面欄位，adapter-only audit metadata 則保留於原結果。閱讀順序純演算法位於 domain；舊 infrastructure 匯入仍供已知呼叫端使用。執行證據沿用既有規則：必須觀察到 DML 節點，CPU bookkeeping 節點本身不代表 GPU 執行失敗。

OCR pipeline 的生命週期（建立、接手同一 worker 前一次執行交付的 pipeline、釋放）由 `OcrPipelineSession` 負責，它不處理執行證據。執行證據的準備、確認與清理由 OCR adapter 依序進行：建立前後各檢查一次所選顯示卡在顯示卡對照中的身分，之後才準備證據。任何一步失敗時，先在 pipeline 仍開啟時結束證據，清理成功後才釋放 pipeline；清理失敗則保留 pipeline，下一頁先重試清理。只有證據已確認、且所選顯示卡仍在原對照中的 pipeline 才會交給下一次執行；需要執行證明的執行一律建立自己的 pipeline。

執行證據分成兩部分。`OcrOwnedProfileFiles` 管理一次執行擁有的 ONNX Runtime profile 檔：結束每個 session 的 profile、把帶時間戳記的檔案移到各 session 專屬的路徑（Windows 仍開著檔案時改為複製，原檔稍後刪除）、找出未正常結束的 session 留下的檔案、全部刪除，並確認沒有殘留；它不解析 profile 內容。`PaddleOcrExecutionEvidenceAdapter` 決定 profile 證明了什麼：完成推論後讀取每個 profile 的 DML 與 CPU 節點數，有指定顯示卡時並要求每個執行過的 session 都有 DML 節點；推論未完成而中止時不讀取任何 profile，只刪除並確認沒有殘留，清理失敗時保留 session 以便重試。

選用的直書閱讀器自行建立三個文字辨識 session。使用 DirectML 時，`prove_directml_session` 以相同規則在建立 session 的當下取得證據：停用 ONNX Runtime 的回退、確認 provider 順序，並從 ONNX Runtime 記錄的節點分配確認至少一個節點分給 DirectML，且只有 DirectML 與 CPU 參與；建立前後也各檢查一次所選顯示卡在顯示卡對照中的身分。證據不等到推論後才讀取，因為一頁可能沒有某個長度的文字行，該 session 就不會執行。任一 session 沒有證據時，該頁以執行證據失敗處理，不改用 CPU。閱讀器的行偵測固定在 CPU 執行，不需要此證據。

## 橫放與倒放的頁面

辨識前先判斷整頁是否橫放或倒放，確定時將影像轉正再辨識。「轉動」一律指頁面順時針轉動的度數（90、180、270）。

- **分類模型提出，文字行確認。** 方向分類模型（`PP-LCNet_x1_0_doc_ori`）要求轉動時，才以頁面上的文字行另外得出一個方向；兩者相同才轉正，否則維持原狀。只依分類模型會把正放的直書頁當成橫放，提高信心值門檻也無法避免。PaddleOCR 內建的方向開關（`ocr-profile.json` 的 `orientation`）維持關閉，因為它只依分類模型，且回傳的位置是轉正後影像的座標。
- **文字行的規則**（`ocr_page_orientation.py`）。長度達高度 1.5 倍的文字框，同一走向者至少為另一走向者的 4 倍，且至少要有一個這樣的文字框；相對於高度最長的 8 行，順讀與上下顛倒的平均信心值相差至少 0.2；把該行切成單字、逐字轉正後的平均信心值達 0.6，即視為直書，改用直書時的方向；順讀較佳的橫向文字行一律不轉。走向依文字框的角點順序判斷，不看寬高，因為歪斜頁面的文字框可能從另一個角開始。這些值與模型檔都記在 OCR 設定檔內。
- **維持原狀的頁面**：正向的頁面、無法確認的頁面（例如幾乎空白、只有圖片）、同時含有不同方向內容的頁面，以及轉動 270 度的直書頁。結果與不判斷方向時相同。
- **位置。** 辨識、閱讀順序、直書閱讀器與信心值都以轉正後的影像處理；結果離開 OCR adapter 前，文字位置、頁面寬高與版面證據一律轉回原始頁面的座標（`ocr_page_turning.py`），主程式與合約不需處理方向。文字框的角點仍從該行文字的左上角開始，因此在轉動的頁面上，第一個角點不是框在頁面上的左上角。主程式若依位置自行重排文字行，會打亂轉動頁面的順序。
- **裝置。** 分類模型一律在 CPU 執行，不列入 DirectML 執行證據；文字行以頁面辨識所用的同一組偵測與辨識 session 讀取。維持原狀的頁面沿用確認時的偵測結果，不重複偵測。

## 文字偵測輸入上限

CPU（含 CPU 回退）與專用顯示記憶體至少 7 GiB 的 DirectML 獨立顯示卡，偵測輸入長邊上限為 2560 像素。其餘 DirectML 裝置（含整合式顯示卡及記憶體容量不明者）為 2048 像素。預設的 4000 像素在 8 GB RTX 4060 上會耗盡顯示記憶體，偶爾導致裝置移除。實測從 2560 降至 2048 時，GPU 記憶體用量從約 5.9 GB 降至 3.4 GB，CPU 評測的一般頁面整行正確率同為 97.88%，小字（14–24 像素）字元錯誤率則從 0.39% 升至 0.78%。

## 品質評測

`capture-runtime:ocr-screenshot-eval`（`packages/capture-runtime/scripts/ocr_screenshot_eval.py`）是選用的本機研究工具，不改變任何產品設定。`synthesize` 產生含真值的合成截圖與文件（繁中、英文、日文；多種對話與郵件版面、文件、深淺色、倍率、長截圖）；`run` 以產品的影像正規化與 OCR adapter 執行，每個候選只改一項處理，並檢查實際執行的裝置；`score` 計算偵測、辨識、閱讀順序與片段比對的指標，逐件與基準比較，並重播其他閱讀順序。報表只含數字與案例代號。私人影像的清單直接以 Python 執行該腳本，不經 Nx，且不提交。語言模型的候選方案另需在本機啟動 `llama-server`，只接受本機位址。結論與數字見 [對話截圖的研究](../../.agents/RESEARCH/text-recognition-chat-screenshots-2026-12-16.md)。

合成真值另含三件直書案例，皆為上下兩段的版面：多欄日文、多欄繁體中文，以及正文與振假名分列的日文。閱讀順序為上段由右至左，其後下段由右至左；繁體中文直書沒有假名，仍由一般管線辨識，因為該閱讀器只用於日文。候選 `vertical-reader` 載入直書閱讀器，並記錄每頁實際由哪個閱讀器讀取；`--model-dir` 須使用不含直書模型的資料夾，否則其他候選也會用到該閱讀器，工具會拒絕執行。手寫以留在本機的私人樣本評測，比對整頁文字並計算整頁字元錯誤率，以及不計順序的字元多重集錯誤率（漏字與多字各計一次，用以區分認錯字與順序錯誤）；不製作合成手寫樣本，因為合成字跡無法反映真實辨識錯誤。

合成真值另含整面螢幕頁面。桌面畫面含視窗標題列、工具列圖示（包括選單、加號、箭頭等近似文字的圖示）、帶頭像的側邊名單、對話氣泡、輸入列與工作列，視窗旁留有桌面圖示及其說明；手機畫面含狀態列、標題列、氣泡與輸入列。文字與圖形依裝置的顯示比例放大。各有淺色與深色，語種沿用對話案例。圖示、頭像、按鈕與插圖以繪圖指令畫成，不使用既有產品的標誌，其範圍記入真值。頭像中的字母是真值的一行，但與振假名一樣不計入漏列；中心落在該字母上的辨識行不計為多餘的行，也不計為圖形。`graphic_lines` 計未對上任何真值行、且行框中心落在某個圖形範圍內的辨識行（邊緣留有消除鋸齒的少量容差），`graphic_characters` 為這些行的字數；兩者仍屬多餘的行。報表按案例與彙總列出此數，並以頁上圖形的數量為分母計算占比。真值未附圖形清單的案例不新增此欄；整份報表都沒有時標明不適用。此數與基準候選並陳，不改變候選的排序。

印刷文件的頁面由 `synthesize-documents` 另行產生，與上述截圖分開：生僻字（人名、地名、公文用語、異體字、臺灣台語與客語用字、日文，以及由 Big5 次常用字、擴充 A 與 B、JIS 第二至第四水準抽樣的字）與含表格的頁面（有框線、無框線、合併儲存格、表單、整頁表格、雙欄）。每頁有三種條件：200 dpi 清晰，以及模擬掃描的 200 與 150 dpi。系統字型沒有字形的字不會成為案例。候選 `vlm-page` 把整頁交給語言模型，`vlm-blocks` 以真值的區塊取代版面模型，逐一送出；生僻字頁面的真值以一行為一個區塊，因此在這些頁面上是逐行辨識。`vlm-pipeline` 是 PaddleOCR 發布的整頁流程：版面模型（`--layout-model-dir`，在 CPU 執行）找出區塊與順序，再逐塊交給語言模型；只有與模型伺服器連線的部分換成本工具自己的，仍只接受本機位址。`score` 除整頁字元錯誤率外，另計生僻字讀對的比例、漏列與增補的行、儲存格的位置與文字，以及直到長度上限仍未結束的回答（三個候選一致：該區塊不計任何文字，該頁計為失敗；整頁送出時，整頁即為一個區塊）；頁面真值含一個以上的表格時，拒絕計分；`--dictionary` 指定辨識模型的字典，計算其中收錄的生僻字比例。結論與數字見 [生僻字與表格文件的研究](../../.agents/RESEARCH/text-recognition-rare-characters-and-tables-2026-12-27.md)。

頁面方向另以 `packages/capture-runtime/scripts/ocr_orientation.py` 量測。分類、讀取文字行、規則與座標轉換都使用產品的模組，腳本沒有自己的一份。`synthesize` 產生正向的頁面（內文、橫向紙張、較大歪斜、表格、直書、直書與橫書並存、幾乎空白、只有圖片或印章）；`turn` 把清單中的頁面各轉成 0、90、180、270 度，供 `ocr_screenshot_eval.py run` 辨識；`detect` 記錄 PaddleOCR 文件方向分類模型的分數，以及抽樣文字行以各種方向辨識的信心值；`published` 執行 PaddleOCR 內建的方向開關，保留它回傳的位置；共同評測的 `run` 會記錄每頁被轉正的度數，候選 `as-given` 則一律不轉。`report` 讀取這兩者與上述結果，彙整產品實際回傳的內容（`--product`），並比較各種判斷規則的正確率、正向頁面被誤轉的件數、字元錯誤率、讀對的數字與位置。方向一律指頁面順時針轉動的度數。結論與數字見 [頁面方向的研究](../../.agents/RESEARCH/text-recognition-page-orientation-2026-12-28.md)。

印在頁面上的空格底線目前不會輸出。`packages/capture-runtime/scripts/ocr_printed_blanks_eval.py` 量測能否補回：`synthesize` 產生含空格、表單與陷阱（詞語底線、表格、分隔線等）的虛構頁面及其正確答案；`run` 以產品的 OCR adapter 辨識，再以腳本自己的規則尋找空格與漏掉的「★」，計算找到、遺漏與誤判的件數，並確認原有的文字、位置與順序不變。規則尚未納入產品。結論與數字見 [印在頁面上的空格](../../.agents/RESEARCH/printed-blanks-2026-12-31.md)。
