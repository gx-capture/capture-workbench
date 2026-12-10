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
  mini) are half script and number formatting (帮 for 幫, 儘 for 盡, 記錄 for
  紀錄, 区 for 區, 47 for 四十七, 7 for seven). The rest are ordinary words
  replaced by other words: four for `tea-asr-1.1` (時辰 for 時程, 對其 for
  對齊, 以下 for 一下, 與 for 於) and eight for mini (the same 時辰, 對其 and
  與, and 時成績 for 時程寄, 彙報 for 回報, 里程表 for 里程碑, 下一半 for
  下一版, 在 for 再). That is far too few to estimate how often such
  mis-hearings are caught.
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
decoded one prefix at a time, with special tokens such as the end-of-turn
marker decoding to nothing. A Chinese character can be split into byte
tokens: decoding up to the first of them ends in U+FFFD, and the next token
rewrites it. Text that is complete before U+FFFD keeps its own token's
probability; the split character takes the lowest probability of the tokens
carrying its bytes. Each kept generation's parsed transcription must sit at
the end of its own token text (after the `language Chinese<asr_text>`
prefix, followed only by whitespace), a character spanning several tokens
takes the lowest of their probabilities, and the probabilities are carried
through the benchmark's normalization (NFKC, case folded, spaces and
punctuation removed). The normalized transcriptions must equal the
normalized hypothesis, or the clip is marked `mappingFailed`. In both runs
every clip in every condition mapped (180 of 180).

The unit is the token, not the character. A token that covers several
characters gives all of them one probability: in 謝名單 for 謝洺單 (p13) the
token 名單 gives the wrong 名 and the correct 單 the same 0.98, and in 時辰
for 時程 (p10) the correct 時 shares 0.94 with the wrong 辰. Adjacent right
and wrong characters are therefore coupled, which pulls the character AUCs,
and especially the within-term AUC, towards 0.5.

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
the transcripts. Both runs were repeated after the special-token and
split-character handling above was corrected; every transcript and every
character probability came out identical. The recognition times are not comparable with those runs:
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

The ordinary words replaced by other words, without a prompt, taking the
lowest probability among each word's wrong characters:

| Model | Words | 0.9 or more | 0.7 to 0.9 | Below 0.7 |
| --- | ---: | ---: | ---: | ---: |
| `tea-asr-1.1` | 4 | 1 (時辰 0.94) | 0 | 3 (對其 0.69, 以下 0.68, 與 0.63) |
| `tea-asr-1.1-mini` | 8 | 2 (時成績 0.92, 時辰 0.92) | 3 (對其 0.82, 彙報 0.75, 下一半 0.72) | 3 (在 0.69, 與 0.54, 里程表 0.53) |

None of the twelve is below 0.5.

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

A confident wrong reading is common: 16 of `tea-asr-1.1`'s 65 wrong
characters and 33 of mini's 87 have 0.9 or more, among them names written as
common words (謝名單 0.98, 錄信 0.94). Of the ordinary words replaced by
other words, 1 of 4 (`tea-asr-1.1`) and 2 of 8 (mini) have 0.9 or more and
none is below 0.5. Twelve cases cannot say how often such mis-hearings get a
high value; they show that some do.

What decides the question is what a host could do with the value. On these
clips no threshold gives a useful operating point:

- Below 0.5, `tea-asr-1.1` flags 28 characters (8.4 a minute) and finds 20%
  of the errors, with 46% precision; mini flags 45 (13.6 a minute), finds 21%,
  with 40% precision. Neither catches any of the replaced ordinary words.
- Below 0.7, `tea-asr-1.1` finds 35% of the errors with 37% precision (62
  flags, 18.7 a minute); mini 44% with 38% (99 flags, 29.9 a minute).
- Below 0.9, `tea-asr-1.1` finds 75% of the errors, but flags 155 characters
  (46.7 a minute) of which 106 are correct; mini finds 62% with 173 flags (52.2
  a minute).

So a user would either be sent to a fifth of the errors, or be asked to
re-listen to most names and many correct words, and in every case more than
half of what is flagged (54% to 69%) is correct. These clips are much denser
in hard words than real recordings, so the flags per minute would be lower
there, but the recall and precision would not obviously be better.

For #546 this means:

- A `confidence` field presented as "where the recognition may be wrong" is
  not justified by this measurement, and a host would be tempted to treat a
  high value as "checked". Consistent with this, the next contract release
  adds the located recognition issues of #546 for generation limits and
  repetition stops. The runtime reports the execution device in provenance.
- If a confidence value is reconsidered later, it must be described as the
  recognizer's certainty about its own reading, with the measured limit that
  confident wrong readings exist (a quarter to a third of the wrong
  characters here). This data does not establish which aggregate to use.
  At the clip level the mean log-probability ranked error clips better than
  the minimum on both models (0.750 against 0.651 for `tea-asr-1.1`, 0.864
  against 0.832 for mini), but 11 to 13 clean clips is a small comparison, and
  a per-word aggregate on the aligned words was not measured.
- Calibration differs by model: mini gives correctly written rare characters
  much lower values than `tea-asr-1.1`, so one threshold would mean different
  things on the `cuda` and `cpu` packs.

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
