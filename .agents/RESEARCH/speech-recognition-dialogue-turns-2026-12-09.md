# Where short turns are lost in two-speaker dialogue

2026-12-09. Measurement for Capture Runtime issue #545.

## Question

Issue #545 reports that in a fast exchange (`identifySpeakers: true`,
`tea-asr-1.1` / `cuda`, diarization on `cpu`) one person's whole sentence can
be missing from the transcript, and the sentences before and after it are joined
into one row with one speaker. The question is which part of the pipeline does
this:

1. the recognizer leaves out a short turn inside a 30 s chunk;
2. a chunk cut falls near the short turn;
3. diarization does not give the short turn its own speaker turn;
4. without sentence-final punctuation, the words of two speakers land in one
   recognized sentence.

## Data

13 invented two-speaker dialogues, 149 utterances, 24.1 minutes of audio
(`packages/capture-runtime/scripts/speech_dialogue_manifest.json`). Two
offline Windows zh-TW voices read them (Zhiwei, a male voice, for A; Yating, a
female voice, for B). Each utterance is synthesized alone, its silence is
trimmed, and the mixer places it at the planned gap after the previous
utterance's end, from 300 ms of overlap to 800 ms of silence; one control
dialogue has only long turns and gaps of 1 to 2 s. The mixer records each
utterance's actual start and end; on every dialogue the gaps between the
recorded times equal the planned gaps within 1 ms.

- 79 long turns (12.9 to 21.3 s), 5 mid turns (2.0 to 2.8 s) and 65 short
  turns (0.22 to 1.9 s). 59 short turns are replies of one to five characters
  (對, 好, 嗯, 了解, 可以, 收到, 沒問題, 哪一間？, 三月五號 and the like). One
  dialogue (`d13-quick-questions`) is a quick exchange of questions and
  answers of eight to thirteen characters, closer to the lost sentences the
  issue describes; six of its turns measure under 2 s and five over.
- Gap buckets of the short turns: 21 overlap the previous turn by 50 to 300
  ms, 37 follow within 0 to 299 ms, 5 within 300 to 799 ms, 2 after 800 ms.
- Eleven dialogues last 58 to 93 s. Two (192 s and 316 s) cross the 120 s
  recognition windows of the path without speakers.

What this data cannot show:

- It is clean synthetic speech with the same synthesizer prosody throughout: no
  noise, no room, no hesitation, no laughter, no real interruption. An overlap
  here is two finished sentences summed, not someone cutting in.
- There are only two voices, and they differ in sex. Diarization of two
  similar voices, or of three to seven people as in the issue's recordings, is
  certainly harder than here, so the diarization numbers below are a best case.
- Most short turns are one or two characters; quick sentences of eight or more
  characters occur in one dialogue only (11 turns).
- With 149 utterances, each cell of the tables holds a handful of turns. The
  counts say which mechanisms exist and roughly how large they are on this
  material, not their rate in real meetings.

## Method

`packages/capture-runtime/scripts/speech_dialogue_benchmark.py` runs four
conditions on every dialogue and calls the runtime's code for each:

- **A** (`identifySpeakers: true`): `TeaAsrAdapter.transcribe` on the whole
  mix with word timestamps (30 s chunks cut at the quietest 100 ms within 5 s
  of each 30 s mark), then the capture's own function that turns a transcript
  and diarization turns into speaker rows. Diarization ran beforehand in the
  diarization environment through the diarization worker's own run function
  with a capture's options (`speech_dialogue_diarize.py`), and the benchmark
  reads its payloads through the runtime's result parser. That environment has
  a CPU build of PyTorch, so diarization ran on `cpu`, as in the issue.
- **B** (`identifySpeakers: false`): the 120 s windows of `PyAVFileDecoder`
  (30 s overlap) through `ProgressiveAudioSession` and
  `SpeechRecognitionWindowTranscriber`. Each window is itself recognized in 30 s
  chunks. Rows have no speaker. For the eleven dialogues shorter than one
  window, B recognizes exactly the chunks A does, so B's text equals A's and
  only the rows differ.
- **C**: each trimmed utterance recognized alone, the upper bound.
- **D**: A's words, with the reference turns in place of diarization. Where two
  reference utterances overlap, the speaker who started earlier keeps the
  overlap.

Scoring (`speech_dialogue_score.py`): the normalized reference utterances in
time order are aligned with the normalized rows in time order in one character
alignment per dialogue, and each utterance's recall is the share of its
characters that alignment keeps. A turn is **missing** below 0.2. A row is
**merged** when its words (A, D) belong to two reference speakers, or (B, no
words) when it covers 400 ms or half of exclusive reference spans of two
speakers. A short or mid turn is **absorbed** when every row covering at least
half of it is merged. For A and D, each turn also records how much of it the
diarization turns give to its speaker, and whether one recognized sentence
holds its words together with another speaker's words.

Both models ran on `cuda` (RTX 4060 Laptop GPU, PyTorch 2.11.0+cu128,
Transformers 5.20.2) without CPU fallback, and the reports record the device
each adapter returned. A full run of all conditions took 14 minutes with
`tea-asr-1.1-mini` and 16 minutes with `tea-asr-1.1`. No run reported a
generation limit or repetition loop.

## Results

| Model | Condition | Missing turns | Short missing | Characters lost | Merged rows | Short turns absorbed | Words on the right speaker |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `tea-asr-1.1` | A | 7 | 7 of 65 | 182 of 5362 | 2 | 3 | 99.9% |
| `tea-asr-1.1` | B | 7 | 7 | 253 | 38 | 50 | — |
| `tea-asr-1.1` | C | 0 | 0 | 130 | — | — | — |
| `tea-asr-1.1` | D | 7 | 7 | 182 | 3 | 2 | 99.9% |
| `tea-asr-1.1-mini` | A | 13 | 12 of 65 | 402 of 5362 | 2 | 3 | 99.9% |
| `tea-asr-1.1-mini` | B | 17 | 16 | 550 | 30 | 32 | — |
| `tea-asr-1.1-mini` | C | 1 | 1 | 217 | — | — | — |
| `tea-asr-1.1-mini` | D | 13 | 12 | 402 | 0 | 0 | 99.9% |

C's lost characters are mostly variant spellings that the score counts as
errors (瞭解 for 了解, 籤 for 簽) and, for mini, one mis-hearing (難懂 for 南棟);
C leaves out no turn except that one.

Short turns missing in A, by planned gap:

| Model | Overlap (21) | 0–299 ms (37) | 300–799 ms (5) | 800 ms and more (2) |
| --- | ---: | ---: | ---: | ---: |
| `tea-asr-1.1` | 7 | 0 | 0 | 0 |
| `tea-asr-1.1-mini` | 9 | 1 | 1 | 1 |
| either model, C | 0–1 | 0 | 0 | 0 |

No mid or long turn is missing with `tea-asr-1.1`. The quick questions and
answers of eight to thirteen characters (`d13`) lose no turn in any condition
with either model.

Losses at chunk cuts. 34 of the 46 chunk cuts in A fall inside a turn,
because a 16 s turn often spans the whole 10 s search window. After 7
of those 34 cuts with mini, and after 1 with `tea-asr-1.1`, the recognizer
writes nothing for most of the first 5 s of the new chunk (8 to 20 of 17 to 20
characters), and in mini's worst cases nothing until the other speaker's next
long turn: 6 to 53 consecutive characters of a long turn, and in one dialogue
two short replies after it, are gone. None of the 12 cuts that fall in a pause
between turns loses more than 3 characters, but two of those characters are
whole replies: two of mini's three missing non-overlapping short turns are the
first speech after such a cut (500 and 800 ms after it), and the third lies in
a stretch dropped after a cut inside a turn. Apart from these, missing short turns
are far from any cut: the median distance is 7.1 s (mini) and 9.2 s
(`tea-asr-1.1`), against 2.3 s for the turns that were kept.

Diarization and sentences, short turns in A:

| Model | Diarization gives the turn's speaker under half of it | Turn shares a recognized sentence with another speaker | Absorbed | Absorbed, under half diarized | Absorbed, sharing a sentence |
| --- | ---: | ---: | ---: | ---: | ---: |
| `tea-asr-1.1` | 6 | 52 | 3 | 2 | 3 |
| `tea-asr-1.1-mini` | 6 | 40 | 3 | 2 | 3 |

Five of the six turns that diarization covers poorly overlap the previous
turn; the sixth is a 259 ms 嗯 with no gap. The one absorbed turn that
diarization covers fully (可以, no gap) is absorbed because its words are timed
into the neighbouring turn. The
recognizer often writes a reply and the next turn as one sentence without
punctuation, for example 對後補名單留兩個名字就好 or 可以廣播每節開始前提醒一次.

Rows in A are fragmented. The 13 dialogues give 541 (`tea-asr-1.1`) and 552
(mini) rows for 217 and 234 recognized sentences; 217 and 235 rows hold at
most two characters. 118 and 133 rows are a single word whose aligned start
and end are the same millisecond: such a word overlaps no turn, so it gets no
speaker and splits the row it belongs to into three. D has as many, so this is
not a diarization error.

## Cause analysis

1. **The recognizer leaves out short turns within a chunk: supported, for
   overlapped replies.** Every short turn that `tea-asr-1.1` loses overlaps
   the previous turn, 7 of 21, while each of them is recognized alone (C). A
   and D lose exactly the same turns, so speaker assignment plays no part.
   Short replies in a gap, even a gap of 0 to 50 ms, are kept by `tea-asr-1.1`
   (44 of 44). Mini loses two more overlapped replies than `tea-asr-1.1`.
2. **Chunk cuts: supported, but not as a cause of short-turn loss.** Lost
   short turns are not near cuts. A different loss happens at cuts: when a cut
   falls inside a turn, the recognizer sometimes skips what follows it, up to
   the other speaker's next turn. With mini this removed 6 to 53 characters
   of a long turn after 7 of 34 such cuts, and twice the first reply after a
   cut in a pause was lost; with `tea-asr-1.1` it happened after 1 cut
   (46 characters). This is the one
   mechanism here that makes a large stretch of one speaker's speech vanish,
   which is how the issue's missing sentences read, but it removes the middle
   of a turn, not a short turn.
3. **Diarization misses short turns: rare on this data.** Words are on the
   right speaker 99.9% of the time, and replacing diarization by the reference
   turns (D) changes merged rows from 2 to 0 (mini) and from 2 to 3
   (`tea-asr-1.1`). The two synthetic voices differ in sex and never change
   during a turn, so this says nothing about how often diarization misses a
   short turn of a similar voice in a real meeting.
4. **Missing sentence-final punctuation: a precondition, decisive only without
   speaker rows.** In A, rows are split wherever the assigned speaker changes,
   so a reply glued into another speaker's sentence still gets its own row
   unless diarization also misses it; the 3 absorbed turns in A are exactly
   such cases. Without speakers (B), rows are recognized sentences, and the
   reply glued to the next sentence is the rule: 50 of 65 short turns
   (`tea-asr-1.1`) are absorbed.

The issue's pattern, "a whole sentence missing and the two sentences around it
joined as one speaker", needs both a lost turn and a merged row. On this data
the two come from different mechanisms and rarely coincide: the turns lost to
(1) and (2) are simply absent, and the rows around them are split correctly by
speaker. The loss of eight-character sentences in quick question and answer
was not reproduced. What the data does show is that a long stretch can vanish
after a chunk cut inside a turn, and that overlapped replies vanish within a
chunk; on real audio with similar voices, diarization would then decide
whether the neighbouring sentences are also joined.

## Candidates for a runtime change

Not decided; each needs its own issue and measurement.

- **Chunk cuts.** Prefer a cut in a pause between turns over a pause inside
  a turn, for instance by requiring a minimum silence and widening the
  search window when none is found, or, when speakers are identified, by
  diarizing first and cutting at turn boundaries. A measurement would repeat
  this benchmark and count characters lost in the first seconds after cuts.
- **Detect a skipped stretch.** After alignment, a stretch of several seconds
  with speech energy and no aligned word (as after the seven cuts above) could
  be reported as a timed recognition problem, which the next contract adds for
  generation limits and repetition loops, so that a host can send the user to
  listen. Recognizing such a stretch again would change the runtime's rule of
  not retrying inside a capture and needs its own decision.
- **Zero-length words.** Give a word whose start equals its end the speaker of
  the turn at that moment, or of its neighbours, instead of none; this alone
  would remove about a fifth of A's rows.
- **Overlapped replies.** Recognizing diarization turns that hold no word
  separately might recover some of them; on clean audio the gain is at most the
  7 to 9 overlapped replies here. Otherwise this is a limitation to document
  for `identifySpeakers: true`, together with the gluing of replies into
  sentences when speakers are not identified.

## Reproducing

Synthesize and mix with `synthesize_speech_benchmark.ps1`, diarize with
`capture-runtime:speech-dialogue-diarization`, and run
`capture-runtime:speech-dialogue-benchmark`; the commands are in
`packages/capture-runtime/scripts/speech_benchmark.md`. The reports
(`speech-dialogue.json`, `speech-dialogue.md`) hold every row, every turn's
recall and the chunk cuts.
