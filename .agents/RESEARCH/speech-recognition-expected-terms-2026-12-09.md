# Expected terms as the speech recognition prompt

2026-12-09. Measurement for Capture Runtime issue #544.

## Question

A host often knows which proper nouns a recording will contain: names of
people, companies, projects and system codes. TEA-ASR writes such words as the
same wrong near-homophone every time. The Qwen3-ASR processor in the pinned
Transformers 5.20.2 accepts `prompt=` in `apply_transcription_request`, and
places it as the system message. TEA-ASR 1.1 and 1.1-mini are fine-tuned from
Qwen3-ASR, so it was not known whether they still follow that system text.

The question has three parts:

1. Does a list of expected terms in the system message raise the share of
   those terms written correctly?
2. Does it insert listed terms that were not spoken, or damage the rest of the
   text?
3. What does it cost in recognition time as the list grows?

## Data

All audio is synthetic. The manifest
`packages/capture-runtime/scripts/speech_benchmark_expected_terms.json` holds
12 invented terms, 188 invented distractor terms, 30 positive sentences and 15
negative sentences. The 12 terms are three-character personal names with rare
characters (謝洺單, 溫宛橞, 方桉妤), two Latin names (Taybella, Sivenn), two
two-character names (璐荇, 昀衡) and one more (拓葵), two place-like project
names (霧柳洲, 潮梭匣) and two codes (QX47, VD82). Each term is spoken three
times, in 36 occurrences across the 30 positive sentences. The negative
sentences contain no term but are built as traps: each holds a common word
that sounds like a term (名單, 晚會, 方案於, 拓寬, 物流, 朝左, 路線, table,
section seven, Q 區四十七號, V 區八十二號).

`synthesize_speech_benchmark.ps1` reads every sentence with the offline
Windows OneCore zh-TW voices Hanhan, Yating and Zhiwei, in turn by manifest
position (15 clips each), resampled to 16 kHz mono. The 45 clips last 3.8 to
6.1 seconds, 199 seconds in all.

What this data cannot show:

- It is clean read speech from a speech synthesizer: no noise, no overlap, no
  hesitation, no room sound, three voices with a standard accent.
- The terms are invented. Several use rare characters that share a reading
  with a common word (謝洺單 and 謝名單 are read the same), so the audio alone
  cannot decide them; only the prompt can. Real names are sometimes easier.
- The synthesizer does not say every term as a person would: it reads
  Taybella as "table 了" or "tablea" and Sivenn as "Siven". Those two terms
  measure the synthesizer as much as the recognizer.
- Each clip is one short sentence. The product cuts recordings into windows
  of about 30 seconds; no clip here is that long.
- 36 term occurrences and 15 negative clips are a small sample. Each term
  occurs only three times, so the occurrences are not independent.

## Method

`packages/capture-runtime/scripts/speech_benchmark.py` runs the product
adapter `TeaAsrAdapter` unchanged: model loading, audio decoding, generation
with the same limits, and alignment. It only wraps the recognizer processor
the adapter loads, so that `apply_transcription_request` receives
`prompt=` in the prompted conditions and no `prompt` argument in the baseline.

Every clip is recognized under four conditions in one process: no prompt, and
prompts of 12, 50 and 200 terms. The 12-term list is exactly the expected
terms. The 50- and 200-term lists add 38 and 188 distractors, so most of
their terms do not occur in a given clip, as with a host's case vocabulary.
The lists are shuffled with a fixed seed and joined with `、`. The order of
the four conditions rotates from clip to clip, and one untimed recognition
runs first, so no condition absorbs model loading or device warm-up.
Decoding is greedy, so a run is deterministic: two separate `tea-asr-1.1`
runs produced identical baseline transcripts.

Scoring normalizes both texts (NFKC, case folded, spaces and punctuation
removed) and matches terms as exact substrings:

- Recall: correctly written term occurrences over the 36 spoken ones.
- Insertions: occurrences of any of the 200 corpus terms that the clip does
  not contain, counted separately on positive and negative clips.
- Extra repeats: occurrences of a clip's own term beyond the spoken count.
- Outside-term CER: the texts are aligned character by character, and only
  the edits outside the reference term spans count. Whatever the recognizer
  wrote in place of a term, including characters inserted next to it, is
  charged to the term, so recall does not move this number. It is reported
  for positive clips (353 characters outside terms) and for negative clips
  (232 characters, no terms) separately.
- Term-span CER: the edits the same alignment charges to the terms, over the
  129 term characters of the positive clips. It shows partial progress that
  exact recall misses (霧柳州 for 霧柳洲). The harness gained this column
  after the four runs; the figures below come from its scoring functions
  applied to the transcripts each run saved, and that re-scoring reproduced
  every other figure of the saved reports exactly.
- Warnings: clips whose recognition hit the generation limit. None did.
- Time: the adapter's transcription stage per clip (generation only, without
  model loading and alignment). The median is over 45 clips.

Runs, all on 2026-12-09 with torch 2.11.0+cu128 and Transformers 5.20.2, on
an NVIDIA GeForce RTX 4060 Laptop GPU (8 GiB) and its host CPU, against the
installed 0.12.0 `speech-recognition` model directory:

1. `tea-asr-1.1-mini` on `cuda`, CPU fallback refused.
2. `tea-asr-1.1` on `cuda`, CPU fallback refused.
3. `tea-asr-1.1-mini` on `cpu` (the `cpu` content).
4. `tea-asr-1.1` on `cuda` again, with the fixed lead-in
   `錄音中可能出現的專有名詞：` before the term list.

Every run reported the requested model and device; the harness refuses a run
that does not.

## The prompt reaches the model

Before measuring, the processor was loaded from each installed checkpoint
folder exactly as the adapter loads it (architecture folder for the
processor, checkpoint folder for the tokenizer), wrapped as in the
benchmark, and its `input_ids` were decoded. Both checkpoints use the same
chat template. Without a prompt the input has an empty system turn; with the
12-term prompt the system turn holds the list and nothing else changes:

```text
<|im_start|>system\n<|im_end|>\n<|im_start|>user\n<|audio_start|><|audio_pad|>×N<|audio_end|><|im_end|>\n<|im_start|>assistant\nlanguage Chinese<asr_text>
<|im_start|>system\n謝洺單、QX47、…、潮梭匣<|im_end|>\n<|im_start|>user\n…(same)
```

For one second of audio the input grows from 31 to 78 tokens. The term lists
cost 47, 275 and 1,187 tokens (54, 274 and 1,126 characters); the lead-in
adds 10. Audio is about 13 tokens a second, so a 4.5-second clip carries
about 60 audio tokens and a 30-second window about 390. In the runs the
transcripts also differ between conditions, so the system text is used.

## Results

Recall counts the 36 spoken term occurrences. Insertions are summed over the
30 positive and 15 negative clips.

`tea-asr-1.1` on `cuda`:

| Terms | Prompt chars | Recall | Insertions (pos / neg) | Extra repeats | Outside-term CER, positive | CER, negative | Term-span CER | Median ms |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 0 | 4/36 (11.1%) | 0 / 0 | 0 | 1.42% | 5.17% | 48.8% | 582 |
| 12 | 54 | 11/36 (30.6%) | 0 / 0 | 0 | 1.13% | 3.45% | 34.9% | 592 |
| 50 | 274 | 5/36 (13.9%) | 0 / 0 | 0 | 1.42% | 4.74% | 45.7% | 622 |
| 200 | 1,126 | 7/36 (19.4%) | 0 / 0 | 0 | 1.42% | 3.45% | 41.9% | 834 |

`tea-asr-1.1` on `cuda`, with the lead-in `錄音中可能出現的專有名詞：`:

| Terms | Prompt chars | Recall | Insertions (pos / neg) | Extra repeats | Outside-term CER, positive | CER, negative | Term-span CER | Median ms |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 0 | 4/36 (11.1%) | 0 / 0 | 0 | 1.42% | 5.17% | 48.8% | 479 |
| 12 | 67 | 18/36 (50.0%) | 0 / 0 | 0 | 1.13% | 3.02% | 25.6% | 506 |
| 50 | 287 | 5/36 (13.9%) | 0 / 0 | 0 | 1.13% | 4.31% | 45.0% | 520 |
| 200 | 1,139 | 7/36 (19.4%) | 0 / 0 | 0 | 1.13% | 3.45% | 41.9% | 750 |

`tea-asr-1.1-mini` on `cuda`:

| Terms | Prompt chars | Recall | Insertions (pos / neg) | Extra repeats | Outside-term CER, positive | CER, negative | Term-span CER | Median ms |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 0 | 1/36 (2.8%) | 0 / 0 | 0 | 2.55% | 5.60% | 62.8% | 639 |
| 12 | 54 | 13/36 (36.1%) | 0 / 0 | 0 | 2.83% | 6.03% | 38.8% | 687 |
| 50 | 274 | 5/36 (13.9%) | 0 / 0 | 0 | 2.55% | 6.03% | 56.6% | 704 |
| 200 | 1,126 | 6/36 (16.7%) | 0 / 0 | 0 | 2.83% | 6.03% | 53.5% | 913 |

`tea-asr-1.1-mini` on `cpu`:

| Terms | Prompt chars | Recall | Insertions (pos / neg) | Extra repeats | Outside-term CER, positive | CER, negative | Term-span CER | Median ms |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 0 | 1/36 (2.8%) | 0 / 0 | 0 | 2.83% | 6.03% | 63.6% | 2,096 |
| 12 | 54 | 12/36 (33.3%) | 0 / 0 | 0 | 2.83% | 6.03% | 41.1% | 2,329 |
| 50 | 274 | 6/36 (16.7%) | 0 / 0 | 0 | 2.27% | 6.03% | 55.8% | 3,037 |
| 200 | 1,126 | 4/36 (11.1%) | 0 / 0 | 0 | 3.12% | 6.03% | 58.1% | 6,250 |

No clip hit the generation limit in any run. The GPU memory peak, sampled
with `nvidia-smi` for the whole device every 0.5 s, was 5,064 MiB for the
mini run and 7,461 MiB for the `tea-asr-1.1` run (7,238 MiB with the
lead-in), out of 8,188 MiB, with about 700–800 MiB used by other processes
at rest. The sampling cannot attribute the peak to a condition.

What the numbers show:

- With the 12 expected terms alone, every run wrote more terms correctly, and
  no term got worse. Per term, 4 of 12 improved and none declined for
  `tea-asr-1.1` without the lead-in, 7 with the lead-in, 7 for mini on `cuda`
  and 6 for mini on `cpu`. The gain comes from a few terms (correct of 3,
  without → with the 12-term list). `tea-asr-1.1` without the lead-in: 拓葵
  0 → 3, VD82 1 → 3, 謝洺單 and 潮梭匣 0 → 1; QX47 was already 3 of 3. With
  the lead-in it also gained 霧柳洲 0 → 3, 溫宛橞 and Taybella 0 → 1, and
  reached 2 of 3 for 謝洺單 and 潮梭匣. Mini, on both devices: 拓葵 and 潮梭匣
  0 → 3, 霧柳洲 0 → 2, QX47 1 → 2, Taybella and 方桉妤 0 → 1, and on `cuda`
  also VD82 0 → 1.
  璐荇, 昀衡 and Sivenn were never written correctly, and 謝洺單 stayed 謝名單
  in most clips.
- The lead-in raised the 12-term recall of `tea-asr-1.1` from 11 to 18 of 36.
  That is one phrasing, measured once; it shows that the wording matters, not
  which wording is best.
- With 50 or 200 terms, where 38 or 188 of the listed terms are absent from
  the clip, most of the gain is gone: 4 to 7 of 36 on every model, against 1
  to 4 without a prompt. The lead-in did not change that. The distractors
  here are invented four-character names built from a few shared parts, so
  part of this loss may come from how alike they are; a real vocabulary may
  dilute less or more. The 12-term condition is the favourable case in which
  every listed term is spoken.
- No listed term was inserted where it was not spoken: 0 in every condition
  of every run, on the 15 trap clips and on the 30 positive clips, and no
  term was repeated. With 15 negative clips, zero insertions still allow a
  true insertion rate of up to about one clip in five (95% upper bound).
- The text around the terms did not get worse. On positive clips the
  outside-term CER moved by at most two edits in 353 characters. On negative
  clips the changes are formatting the prompt seems to shift: numbers as
  digits or Chinese numerals (47 against 四十七, 7 against seven), 区 against
  區. No word changed meaning.
- Time grows with the prompt. On `cuda` the median rose by 2–8% for 12 terms
  and by 43–57% for 200 terms; on `cpu` by 11% for 12 terms, 45% for 50 and
  198% (2.1 s to 6.3 s per short clip) for 200. These clips carry only about
  60 audio tokens, so the prompt is a large share of the input; on 30-second
  windows (about 390 audio tokens and more output) the relative cost should be
  smaller, but that was not measured. Between the two `tea-asr-1.1` runs the
  baseline median moved from 582 to 479 ms with identical transcripts, so
  compare times only within one run.

## Conclusion

The fine-tuned TEA-ASR checkpoints do follow the system text. On this
synthetic set a short list of expected terms raised exact term recall on
both models and both devices (`tea-asr-1.1` on `cuda` from 11% to 31%, or 50%
with a one-line Chinese lead-in; mini from 3% to 33–36%), inserted no term
that was not spoken, and did not worsen the other text.

The effect depends on the list being short and relevant. At 50 terms, most
of them absent from the clip, the gain on `tea-asr-1.1` was one occurrence in
36, and 200 terms added cost (three times the CPU recognition time on short
clips) without a matching gain.

So the `expectedTerms` field proposed in #544 is justified as an optional
field for both `tea-asr-1.1` (the default on `cuda`) and `tea-asr-1.1-mini`
(the `cpu` pack), with these limits:

- A small list limit. The evidence supports lists of about a dozen terms; 50
  already showed almost no benefit. The issue's proposal of 200 terms and
  2,000 characters is not supported. A limit in the low tens (for example 20
  terms, 64 characters each), documented as "pass the terms likely to occur
  in this recording, not a whole vocabulary", matches what was measured; the
  range between 12 and 50 terms was not measured.
- The runtime, not the host, should compose the system text, with a fixed
  lead-in before the list. One lead-in gave a clear further gain; the exact
  wording should be chosen with a short check of two or three phrasings
  before release.
- The benefit claimed must stay modest: half the terms or fewer written
  correctly, not all. Terms whose characters the audio cannot decide (rare
  characters read like common words) stayed wrong in most clips.

Not measured, and needed before the field is described as effective on real
recordings:

- natural conversational speech, several speakers, noise and accents;
- recordings longer than one sentence, recognized in 30-second windows,
  including the diarized path, and the time cost per window there;
- real host vocabularies (real names, English names spoken by Mandarin
  speakers), and term lists between 12 and 50;
- the lead-in on `tea-asr-1.1-mini`: it was measured on `tea-asr-1.1` / `cuda`
  only, so the recommendation of a fixed lead-in rests on one model;
- other lead-in phrasings, and whether the prompt changes number and script
  formatting in longer text;
- GPU memory per condition on long windows, where the `tea-asr-1.1` run
  already peaked near the 8 GiB of the test machine.

## Reproducing

From the worktree root, generate the audio, then run each model with a new
output directory (see `packages/capture-runtime/scripts/speech_benchmark.md`):

```powershell
./packages/capture-runtime/scripts/synthesize_speech_benchmark.ps1 `
  -Manifest packages/capture-runtime/scripts/speech_benchmark_expected_terms.json `
  -OutputDirectory tmp/speech-benchmark-audio
```

```powershell
pnpm nx run capture-runtime:speech-benchmark -- `
  --manifest scripts/speech_benchmark_expected_terms.json `
  --audio-dir ../../tmp/speech-benchmark-audio --model-dir "<installed model directory>" `
  --model tea-asr-1.1 --device cuda --output-dir ../../tmp/speech-benchmark-full-cuda
```

Add `--prompt-lead-in "錄音中可能出現的專有名詞："` for the lead-in run. The
manifest hash in the audio index ties the audio to the manifest.
