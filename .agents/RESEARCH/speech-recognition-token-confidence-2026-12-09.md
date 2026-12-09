# Token probabilities as a speech recognition confidence

2026-12-09. Measurement for Capture Runtime issue #546.

## Question

Issue #546 asks for a confidence value on each speech result line, so that a
host can send the user to the places worth listening to. Its main concern is
the fluent mis-hearing: a phrase that reads naturally but differs from what
was said, such as a period word replaced by a near-homophone with another
meaning. Decoding is greedy, and Transformers can return the score of every
generated token, so a per-token probability is available at little cost.

The question is whether that probability points at recognition errors, and in
particular whether a fluent mis-hearing gets a low probability. Only if it
does is a `confidence` field on `RawCaptureSegment` worth adding.

## Data

The same 45 synthetic clips as the expected-terms measurement
([speech-recognition-expected-terms-2026-12-09.md](speech-recognition-expected-terms-2026-12-09.md)):
30 positive sentences holding 12 invented terms (rare-character personal
names, two Latin names, project names, two codes), each spoken three times,
and 15 negative sentences holding common words that sound like a term. Three
offline Windows zh-TW voices read them; the clips last 3.8 to 6.1 seconds,
199 seconds in all.

What this data cannot show:

- It is clean read speech from a speech synthesizer: no noise, no overlap, no
  hesitation, a standard accent.
- Most errors are in the invented names. Without a prompt, 53 of the 65 wrong
  characters of `tea-asr-1.1` and 70 of the 87 of mini lie inside the 12
  terms, and each term occurs three times, so errors repeat and are not
  independent. The recognizer has never seen these names, so their characters
  get lower probabilities whether they come out right or wrong.
- The few errors outside the terms (12 characters for `tea-asr-1.1`, 17 for
  mini) are mostly script and number formatting (帮 for 幫, 儘 for 盡, 区 for
  區, 47 for 四十七, 7 for seven). Only four are meaning-changing mis-hearings
  of ordinary words (時辰 for 時程, 對其 for 對齊, 以下 for 一下, 與 for 於).
  That is too few to estimate how often fluent mis-hearings are caught; it is
  enough to show that some are not.
- Each clip is one sentence. The product recognizes 30-second windows, where
  the model has more context and longer outputs.
- A name occurs about every 4.4 seconds here, far more often than in a real
  recording, so the error density and the flags per minute do not carry over.

## Method

`packages/capture-runtime/scripts/speech_benchmark.py --token-scores` runs the
product adapter `TeaAsrAdapter` as in the expected-terms measurement, and
additionally wraps the loaded recognizer's `generate`. The wrapper adds
`output_scores=True` and `return_dict_in_generate=True`, keeps the softmax
probability of each generated token, and returns `.sequences` as before, so
the adapter's code path is unchanged. Without the flag nothing is wrapped. The
checkpoints' generation configuration has no repetition penalty or other
score processor, so the scores are the model's logits.

Capture. The adapter may generate a chunk, find that it hit the generation
limit, and split and retry it; only the generations it keeps are decoded. The
harness records every `generate` call and commits the one whose token ids
`decode(..., return_format="parsed")` receives, so a discarded retry never
contributes. The untimed first recognition is recorded and dropped. A score
row whose argmax is not the generated token marks the generation as failed
rather than pairing a probability with another token.

Mapping. Each token's text is the suffix it adds when the token ids are
decoded one prefix at a time. A Chinese character can be split into byte
tokens: the first decodes to U+FFFD and the next rewrites it. Those tokens
are held together and the character takes their lowest probability. Each
kept generation's parsed transcription is located at the end of its own token
text (after the `language Chinese<asr_text>` prefix), a character spanning
several tokens takes the lowest of their probabilities, and the probabilities
are carried through the benchmark's normalization (NFKC, case folded, spaces
and punctuation removed). The normalized transcriptions must equal the
normalized hypothesis, or the clip is marked `mappingFailed`. In both runs
every clip in every condition mapped (180 of 180).

Labelling. The normalized reference and hypothesis are aligned character by
character with the same alignment and backtrace as the term scores. A
hypothesis character is wrong when it is a substitution or an insertion.
Deletions have no character and no probability; they are counted per clip (15
for `tea-asr-1.1`, 16 for mini, without a prompt). A character is in a term
span when the alignment charges it to a reference term.

Metrics, per prompt condition:

- Character ROC AUC: 1 minus the probability as a score for "wrong".
- Term errors against other text: wrong characters inside terms against
  correct characters outside every term.
- Within terms: wrong against correct characters inside the terms only. This
  asks whether the probability tells a mis-written name from a correctly
  written one.
- Clip ROC AUC: the negative mean log-probability, and 1 minus the minimum
  probability, against whether the clip has any substitution, insertion or
  deletion (32 of 45 clips for `tea-asr-1.1`, 34 for mini).
- Precision and recall of flagging characters below 0.5, 0.7 and 0.9, and how
  many characters that flags per minute of audio.

Runs, on 2026-12-09, on an NVIDIA GeForce RTX 4060 Laptop GPU (8 GiB) against
the installed 0.12.0 `speech-recognition` model directory:

1. `tea-asr-1.1-mini` on `cuda`, CPU fallback refused.
2. `tea-asr-1.1` on `cuda`, CPU fallback refused.

Each run reported the requested model and device. Term recall, both
outside-term CERs and the term-span CER of every condition equal those of the
expected-terms runs to the last digit, so recording the scores did not change
the transcripts. The recognition times are not comparable with those runs:
copying the scores to the CPU token by token adds time. A `cpu` run would have
taken over ten minutes and was not made.

## Results

Condition 0 is recognition without a prompt, as the product runs today.

| Model / device | Char AUC | Term errors vs other text | Within terms | Clip mean-log AUC | Clip min AUC |
| --- | ---: | ---: | ---: | ---: | ---: |
| `tea-asr-1.1` / `cuda` | 0.854 | 0.926 | 0.556 | 0.750 | 0.651 |
| `tea-asr-1.1-mini` / `cuda` | 0.817 | 0.874 | 0.356 | 0.864 | 0.832 |

Flagging characters below a probability, condition 0 (`tea-asr-1.1`: 700
characters, 65 wrong; mini: 703 characters, 87 wrong; 199 s of audio):

| Model | Below | Precision | Recall | Flagged | Per minute |
| --- | ---: | ---: | ---: | ---: | ---: |
| `tea-asr-1.1` | 0.5 | 46% | 20% | 28 | 8.4 |
| | 0.7 | 37% | 35% | 62 | 18.7 |
| | 0.9 | 32% | 75% | 155 | 46.7 |
| `tea-asr-1.1-mini` | 0.5 | 40% | 21% | 45 | 13.6 |
| | 0.7 | 38% | 44% | 99 | 29.9 |
| | 0.9 | 31% | 62% | 173 | 52.2 |

Probabilities, condition 0. The median correct character outside the terms has
0.99 on both models. Inside the terms, `tea-asr-1.1` gives correct and wrong
characters the same median, 0.77; mini gives correct term characters a median
of 0.53 and wrong ones 0.77. Of the wrong characters, 16 of 65 (`tea-asr-1.1`)
and 33 of 87 (mini) have a probability of 0.9 or more.

With a prompt the picture is the same. Over the 12-, 50- and 200-term
conditions the character AUC is 0.81–0.85 for `tea-asr-1.1` and 0.78–0.81
for mini, and the within-term AUC 0.53–0.60 and 0.38–0.54.

Examples from `tea-asr-1.1` without a prompt (probability of each written
character):

- 謝名單 for 謝洺單 (p13): 名 0.98, 單 0.98. In p01 the same name came out as
  謝明丹 with 0.63.
- 時辰 for 時程 (p10), an ordinary word changed into another: 辰 0.94.
- 錄信 for 璐荇 (p18): 0.94 and 0.87; 物流周 for 霧柳洲 (p21): 0.83, 0.83,
  0.62; 方案於 for 方桉妤 (p15): 0.78, 0.88.
- The low values sit where the output is an unusual string: 方安魚 0.23,
  潮縮峽 0.25, v1082 for VD82 0.17.
- Correct text is sometimes low too: 會 0.47 in 下午會再更新 (n09), d 0.24 in
  VD82 written correctly (p12).
- The trap sentences, which contain the common words that sound like the
  names, were written with high probability: 名單 1.00 in n01 and n14, 物流
  1.00, 拓寬 0.99. Over the 15 negative clips (65 s) one character of 227 was
  below 0.5 and seven below 0.7.

At the clip level, flagging a clip whose minimum is below 0.5 picks 17 clips
for `tea-asr-1.1`, 14 of them with an error, and misses 18 of the 32 clips
with an error; for mini it picks 21 clips, 20 with an error, and misses 14
of 34.

## Conclusion

Token probabilities rank wrong characters below ordinary correct text (AUC
0.82–0.85 without a prompt), but on this data they do so because they are low
on unfamiliar words, not because they detect errors. Inside the invented
names, a correctly written character is about as likely to be low as a wrong
one (within-term AUC 0.56 and 0.36). A probability is the model's certainty
about its own reading: low when the audio could be several unusual strings,
high when the audio fits a common word.

That is exactly why it misses the fluent mis-hearing. When the recognizer
writes a common word that fits the sound (謝名單, 時辰, 錄信, 物流周), it is
confident: a quarter of `tea-asr-1.1`'s wrong characters and over a third of
mini's have 0.9 or more. The four meaning-changing errors in ordinary text
have 0.63 to 0.94 on `tea-asr-1.1`, so a threshold of 0.5 catches none of
them; 0.7 catches three, but flags only 35% of all errors and 39 correct
characters with them; 0.9 flags three quarters of the errors together with
106 correct characters, about 47 flags a minute on this dense data, and still
misses 時辰.

For #546 this means:

- A `confidence` field presented as "where the recognition may be wrong" is
  not justified by this measurement. It would not detect the fluent
  mis-hearings that motivated the issue, and a host would be tempted to treat
  a high value as "checked".
- If the field is added for another reason (for example to point at
  unfamiliar names and garbled passages), it should be described as the
  recognizer's certainty, with the explicit limit that a fluent mis-hearing
  usually gets a high value. The useful aggregate for "where to listen" is a
  minimum over a word (aligned words already exist on the diarized path)
  rather than a mean over a line: a line mean dilutes one unsure word among
  confident ones. Between the line minimum and the line mean log-probability
  the clip AUCs disagree by model (0.65 against 0.75 for `tea-asr-1.1`, 0.83
  against 0.86 for mini), so this data does not choose between them.
- Calibration differs by model: mini gives correctly written rare characters
  much lower values than `tea-asr-1.1`, so one threshold would mean different
  things on the `cuda` and `cpu` packs.
- The structured, position-bound warnings of #546 (generation limit,
  repetition stop, fallback) do not depend on this result and can proceed.

Not measured, and needed before any confidence value is offered to hosts:

- natural conversational speech with references, including public corpora of
  Taiwan Mandarin with transcripts, where errors are not concentrated in a
  dozen invented names;
- real fluent mis-hearings in numbers large enough to estimate a catch rate,
  for example from transcripts that users have corrected;
- 30-second windows, where the model has more context, and the diarized path,
  which has word timestamps and could carry a per-word value;
- the cost of computing the values inside the worker (on the device, without
  the per-token copies this harness makes);
- `tea-asr-1.1-mini` on `cpu`.

## Reproducing

Generate the audio as described in
`packages/capture-runtime/scripts/speech_benchmark.md`, then run each model
with a new output directory and `--token-scores`:

```powershell
pnpm nx run capture-runtime:speech-benchmark -- `
  --manifest scripts/speech_benchmark_expected_terms.json `
  --audio-dir ../../tmp/speech-benchmark-audio --model-dir "<installed model directory>" `
  --model tea-asr-1.1 --device cuda --token-scores --output-dir ../../tmp/speech-token-scores-cuda
```

The report's "Token confidence" section holds the tables above; each clip in
the JSON carries its characters with probability, wrong and term-span labels.
