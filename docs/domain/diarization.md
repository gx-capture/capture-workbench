# 說話者分離

## 負責什麼、不負責什麼

辨識匿名說話者片段、對齊文字並挑選獨講樣本。不執行語音轉寫，也不替使用者猜測說話者姓名。

## 用語

用語與公開領域類別見 [glossary](../../.agents/PLANS/ddd-refactor/glossary.md)。概念 ID 與合約值映射以 `capture-vocabulary-v1.json` 為準。

## 用例

| 操作 | 程式名稱 | 說明 |
| --- | --- | --- |
| 對齊說話者 | `AlignSpeakerTurns` | 依重疊時間或詞的時間點指派說話者。 |
| 分離說話者 | `DiarizeAudio` | 執行有界 worker 請求並傳回領域結果。 |
| 挑選獨講樣本 | `ExtractSpeakerSamples` | 挑選符合長度及無重疊限制的命名樣本。 |

## 聚合與不變條件

`SpeakerTurn` 驗證非負且有序的時間與匿名標籤。`TurnTimeline` 驗證 exclusive turns 不重疊，並依詞的時間對齊文字。`DiarizationResult` 保留 worker 模型、裝置、摘要、警告與耗時。

```mermaid
classDiagram
  TurnTimeline *-- SpeakerTurn
  TurnTimeline --> SpeakerSegment : align_words
  DiarizationResult *-- SpeakerTurn
```

## 主要流程

```mermaid
sequenceDiagram
  participant Capture as 擷取
  participant Diarize as DiarizeAudio
  participant Worker as 分離 worker
  participant Align as AlignSpeakerTurns
  participant Samples as ExtractSpeakerSamples
  Capture->>Diarize: 音訊與取消訊號
  Diarize->>Worker: 有界請求
  Worker-->>Diarize: DiarizationResult
  Capture->>Align: 帶時間文字與說話者片段
  Align-->>Capture: SpeakerSegment
  Capture->>Samples: 已對齊片段
  Samples-->>Capture: 每位說話者的獨講樣本
```

## 與其他上下文的關係

由擷取組合語音轉寫與說話者分離結果；兩個 worker 互不依賴。

打包產品裡的說話者分離 worker 使用 CPU 版 PyTorch，在 CPU 上執行。它固定允許 CPU 後援。`StartCapture.requireSpeechRecognitionGpu` 只約束語音辨識，不改變說話者分離的裝置、偏好或後援。`DiarizationResult` 的裝置仍只描述說話者分離自己的執行。

## 規則與資料來源

原 worker frame 與公開輸出保持不變。無法明確指派或多位說話者同時發聲時，保留候選或重疊狀態；只有符合既有最長十秒規則的獨講片段才可作為命名樣本。

有長度的詞依 exclusive turns 的重疊時間指派說話者。起訖時間四捨五入到同一毫秒的詞，使用允許重疊的說話者片段，起點與終點都算涵蓋該時間點。
若有多個片段涵蓋該點，取前方最近一個已有說話者的詞的說話者，前提是該說話者也在涵蓋該點的片段中。否則取起點最晚的片段的說話者。
若無片段涵蓋該點，取前方最近一個已有說話者的詞的說話者。前方找不到時，改用後方最近一個已有說話者的詞。前後都找不到時，說話者為 `null`。

長度為零的詞以涵蓋該點的片段的說話者為候選。若其中兩位不同說話者的片段有正長度的交集，就標記為重疊，該行也不會成為獨講樣本。只在端點相接的片段仍提供候選，但不算重疊。

## 對話中短答的限制

短答與前一句重疊時，語音辨識可能在辨識片段內就漏掉短答。說話者分離只能為已辨識出的詞指派說話者，無法補回漏掉的文字。

短答也可能與下一位說話者的話連成一句。未啟用說話者分離時，兩人的話常合在同一行。啟用後，指派的說話者改變就會分行，但若短答的詞也指派給下一位說話者，兩人的話仍可能合在同一行。其他遺漏情形見[對話轉寫的已知限制](speech.md#對話轉寫的已知限制)。

[雙人對話量測報告](../../.agents/RESEARCH/speech-recognition-dialogue-turns-2026-12-09.md)的數字來自 #550 之前的指派規則。量測只用了兩個聲音差異明顯的合成語音，對說話者分離而言是最理想的情況，無法據此推估聲音相近或多人參與的實際會議中有多少短答會被指派給錯的說話者。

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
capture record or its last-reference ingestion. Cancellation is requested once;
worker cleanup remains joined even if cancellation is repeated. Deleting a
terminal capture's ingestion also waits for cleanup, while deleting an ingestion
used by a non-terminal capture retains the existing rejection. Disconnecting a
waiting DELETE request cancels only that wait and does not schedule deletion.
Pruning skips live tasks, including tasks whose capture is already cancelled.
