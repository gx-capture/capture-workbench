# Where short turns are lost in two-speaker dialogue

2026-12-09. Measurement for Capture Runtime issue #545. The measurements of
2026-12-13 for two of its candidates, issues #556 and #557, and for the effect of
digital silence, issue #570, follow the candidates.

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
speakers. A short or mid turn is **absorbed** when its text is present (not
missing) and every row covering at least half of it is merged, so absorbed and
missing never count the same turn. Word speaker accuracy maps the diarizer's
labels onto A and B and counts every word with one reference speaker; a word
whose aligned start equals its end belongs to the utterance its moment lies in,
and counts as wrong when the capture gave it no speaker. For A and D, each turn
also records how much of it the diarization turns give to its speaker, and
whether one recognized sentence holds its words together with another
speaker's words. For each chunk cut (A, D; for B also window edges and overlap
midpoints) the report counts the reference characters timed in the 5 s after
it, each placed at its share of its utterance's time, and calls the cut a drop
when at least 40% of them are lost.

The benchmark reaches into private members of the runtime, and these are the
places where it could differ from a capture: `_speaker_capture_segments` (the
capture's row builder, called as is); `_worker_payloads` (the speech worker's
result is rebuilt from the adapter's result in the shape the worker returns,
without the JSON round trip); `_split_audio` (called again only to record the
cuts; cuts added when a chunk that hits the generation limit is halved would be
missing, and no chunk hit it); `diarization_main._run` (the worker's run
function, without the worker process and the offline settings its `prepare`
applies; the model directory is local either way); and, in B, the session's
`_segments` and `_warnings` after `finish` (the final rows, including rows a
later window widened in place, which segment events do not report again).

Both models ran on `cuda` (RTX 4060 Laptop GPU, PyTorch 2.11.0+cu128,
Transformers 5.20.2) without CPU fallback, and the reports record the device
each adapter returned. The issue asked for mini on `cpu`; development runs use
mini on `cuda` (AGENTS.md), so mini's numbers here are from `cuda`. A full
run of all conditions took 11 minutes with `tea-asr-1.1-mini` and 12 minutes
with `tea-asr-1.1`. No run reported a generation limit or repetition loop.

## Results

Every number below is in the saved reports (`speech-dialogue.md` and
`speech-dialogue.json` of each run).

| Model | Condition | Missing turns | Short missing | Characters lost | Merged rows | Short turns absorbed | Word speaker accuracy |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `tea-asr-1.1` | A | 7 | 7 of 65 | 182 of 5362 | 2 | 2 | 97.4% |
| `tea-asr-1.1` | B | 7 | 7 | 253 | 38 | 49 | — |
| `tea-asr-1.1` | C | 0 | 0 | 130 | — | — | — |
| `tea-asr-1.1` | D | 7 | 7 | 182 | 3 | 2 | 97.4% |
| `tea-asr-1.1-mini` | A | 13 | 12 of 65 | 402 of 5362 | 2 | 3 | 96.7% |
| `tea-asr-1.1-mini` | B | 17 | 16 | 550 | 30 | 26 | — |
| `tea-asr-1.1-mini` | C | 1 | 1 | 217 | — | — | — |
| `tea-asr-1.1-mini` | D | 13 | 12 | 402 | 0 | 0 | 96.6% |

A turn is either missing (its text is absent) or absorbed (its text is
present, but only inside rows that also hold another speaker), never both.
Word speaker accuracy counts the zero-length words described below as wrong,
because the capture gives them no speaker: 134 of 5300 scored words
(`tea-asr-1.1`) and 169 of 5161 (mini). Without them it is 99.9% for both
models. A and D share the recognized text by construction (D only replaces the
turns), so their missing turns and lost characters are equal and say nothing
about diarization; only their rows, absorbed turns and speaker accuracy
differ.

C's lost characters are mostly variant spellings that the score counts as
errors (瞭解 for 了解, 籤 for 簽) and, for mini, one mis-hearing (難懂 for 南棟);
C leaves out no turn except that one.

Short turns missing in A, by planned gap:

| Model | Overlap (21) | 0–299 ms (37) | 300–799 ms (5) | 800 ms and more (2) |
| --- | ---: | ---: | ---: | ---: |
| `tea-asr-1.1` | 7 | 0 | 0 | 0 |
| `tea-asr-1.1-mini` | 9 | 1 | 1 | 1 |
| `tea-asr-1.1` / mini, C | 0 / 1 | 0 | 0 | 0 |

No mid or long turn is missing with `tea-asr-1.1`. The quick questions and
answers of eight to thirteen characters (`d13`) lose no turn in any condition
with either model.

Losses at chunk cuts. 34 of the 46 chunk cuts in A fall inside a turn, because
a 16 s turn often spans the whole 10 s search window. A cut is counted as a
drop when at least 40% of the reference characters timed in the 5 s after it
are lost. In A, 7 of the 34 cuts inside a turn are drops with mini and 1 with
`tea-asr-1.1`, and none of the 12 cuts between turns: after a drop the
recognizer writes almost nothing for the rest of that turn (8 to 20 of the 17
to 20 characters after the cut lost), in the worst case up to the other
speaker's next long turn. In `d02` with mini, the long turn cut at 53.85 s
keeps 18% of its characters and the two replies after it are missing.
Two of mini's three missing short turns that do not overlap are the first
speech after a cut between turns (500 and 800 ms after it), and the third lies
in the `d02` drop. In B the windows add their own edges and overlap midpoints
(61 cut points): 12 drops after cuts inside a turn and 1 between turns with
mini, 4 and 2 with `tea-asr-1.1`.

Apart from those, missing short turns lie no closer to a cut than kept ones.
Short turns missing more than 2 s from every cut in A: 7 with `tea-asr-1.1`
(median distance 9.2 s) and 10 with mini (8.3 s); kept short turns: median
9.0 s and 9.1 s.

Diarization and sentences, short turns in A:

| Model | Diarization gives the turn's speaker under half of it | Turn shares a recognized sentence with another speaker | Absorbed | Absorbed, under half diarized | Absorbed, sharing a sentence |
| --- | ---: | ---: | ---: | ---: | ---: |
| `tea-asr-1.1` | 6 | 52 | 2 | 1 | 2 |
| `tea-asr-1.1-mini` | 6 | 43 | 3 | 2 | 3 |

Five of the six turns that diarization covers poorly overlap the previous
turn; the sixth is a 259 ms 嗯 with no gap. The one absorbed turn that
diarization covers fully (可以, no gap) is absorbed because its words are
timed into the neighbouring turn. The recognizer often writes a reply and the
next turn as one sentence without punctuation, for example
對後補名單留兩個名字就好 or 可以廣播每節開始前提醒一次.

Rows in A are fragmented. The 13 dialogues give 541 (`tea-asr-1.1`) and 552
(mini) rows for 222 and 218 recognized sentences; 217 and 235 rows hold at
most two characters. 122 and 140 rows consist only of zero-length words (134
and 169 words whose aligned start and end are the same millisecond): such a
word overlaps no turn, so the capture gives it no speaker, and it splits the
row it belongs to into three, as in 對， / 對 / 方堅持要延長。 in `d13`. D has
as many, so this is not a diarization error.

## Cause analysis

1. **The recognizer leaves out short turns within a chunk: supported, for
   overlapped replies.** Every short turn that `tea-asr-1.1` loses overlaps
   the previous turn, 7 of 21, while each of them is recognized alone (C).
   Short replies in a gap, even a gap of 0 to 50 ms, are kept by `tea-asr-1.1`
   (44 of 44). Mini loses two more overlapped replies than `tea-asr-1.1`.
2. **Chunk cuts: supported, but not as a cause of short-turn loss.** Apart
   from the replies right after a cut, missing short turns are as far from
   cuts as kept ones. A different loss happens at cuts: when a cut falls
   inside a turn, the recognizer sometimes skips what follows it, up to the
   other speaker's next turn (7 of 34 such cuts with mini, 1 with
   `tea-asr-1.1`). This is the one mechanism here that makes a large stretch
   of one speaker's speech vanish, which is how the issue's missing sentences
   read, but it removes the rest of a long turn, not a short turn.
3. **Diarization misses short turns: rare on this data.** Apart from the
   zero-length words, words are on the right speaker 99.9% of the time, and
   replacing diarization by the reference turns (D) changes merged rows from 2
   to 0 (mini) and from 2 to 3 (`tea-asr-1.1`). The two synthetic voices
   differ in sex and never change during a turn, so this says nothing about
   how often diarization misses a short turn of a similar voice in a real
   meeting.
4. **Missing sentence-final punctuation: a precondition, decisive only without
   speaker rows.** In A, rows are split wherever the assigned speaker changes,
   so a reply glued into another speaker's sentence still gets its own row
   unless its words are also assigned to the other speaker; every absorbed
   turn in A shares a sentence. Without speakers (B), rows are recognized
   sentences, and a reply that is present is usually glued into a sentence
   with the other speaker: 49 of the 58 short turns present in B with
   `tea-asr-1.1`, 26 of 49 with mini.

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

Not decided unless noted; each needs its own issue and measurement.

- **Chunk cuts.** Prefer a cut in a pause between turns over a pause inside
  a turn, for instance by requiring a minimum silence and widening the
  search window when none is found, or, when speakers are identified, by
  diarizing first and cutting at turn boundaries. This benchmark's drop count
  after cuts measures the effect. Measured for #556 below: a minimum silence
  does not help.
- **Detect a skipped stretch.** After alignment, a stretch of several seconds
  with speech and no aligned word (as after the drops above) could be reported,
  so that a host can send the user to listen. Measured for #557 below; it will
  not be built.
- **Zero-length words.** Give a word whose start equals its end the speaker of
  the turn at that moment, or of its neighbours, instead of none; this alone
  would remove 122 to 140 of A's 541 to 552 rows and the speaker errors they
  carry.
- **Overlapped replies.** Recognizing diarization turns that hold no word
  separately might recover some of them; on clean audio the gain is at most the
  7 to 9 overlapped replies here. Otherwise this is a limitation to document
  for `identifySpeakers: true`, together with the gluing of replies into
  sentences when speakers are not identified.

## Why a pause rule does not keep cuts out of turns

2026-12-13. Measurement for issue #556, on the same 13 dialogues. Only the
positions of the cuts were measured; no speech model ran.

The first candidate above was to require a minimum silence for a chunk cut and
to search further back when the normal window has none. A prototype told speech
and pause apart by the energy of 20 ms frames relative to the recording's own
noise floor and speech level, cut in the middle of the longest pause of at
least 200, 300, 400 or 600 ms within 5 s of the 30 s mark, searched up to 15 s
back when there was none, and otherwise used today's quietest 100 ms. The
prototype was not kept.

Cuts inside a turn, of all cuts:

| Audio | Today | 200 ms | 300 ms | 400 ms | 600 ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| Clean | 34 of 46 | 34 of 40 | 36 of 40 | 33 of 48 | 31 of 46 |
| Noise, 20 dB SNR | 33 of 39 | 34 of 40 | 36 of 40 | 32 of 45 | 31 of 41 |
| Noise, 10 dB SNR | 33 of 40 | 31 of 39 | 33 of 39 | 34 of 46 | 31 of 42 |

The rules make different numbers of cuts, so compare shares, not counts. Today's
rule makes 46 cuts on clean audio and 39 or 40 with noise: the gaps between these
synthetic turns are exact silence, the first of several equally quiet points wins,
and the chunks become shorter.

No minimum clearly lowers the cuts inside turns. Other energy thresholds and a
normal window of 15 s did not either: the best of 40 combinations gave 30 of 46
on clean audio. There are two reasons.

- **Today's cuts already lie in pauses.** With noise 40 dB below the speech,
  all 39 cuts of today's rule fall in a pause of at least 200 ms. A long turn
  consists of sentences, and the quietest point of a 10 s window is nearly
  always the pause between two of them. The losses described above therefore
  follow cuts in a pause inside a turn, not cuts through a word.
- **Energy does not tell a sentence pause from a change of speaker.** Of the
  pauses of at least 200 ms, 597 lie inside a turn and 82 between turns, and
  both groups have a median of 300 ms. No pause inside a turn exceeds 420 ms,
  but only 12 between turns reach 600 ms, too few for the 10 s windows.

The longest pause is also a riskier choice than the quietest point. With the
second speaker 15 dB quieter than the first, the 300 ms rule took that
speaker's speech for a pause and cut inside it in 5 of 40 cuts, and the 400 and
600 ms rules in 16 of 46 and 13 of 44. Today's rule did so in none of 40.

Known turns would help. Cutting at the gap between reference turns nearest the
30 s mark leaves 15 of 38 cuts inside a turn with today's 5 s search, and none
of 51 when the search reaches 15 s back. This is an upper bound. It makes
"diarize first and cut at turn boundaries" the remaining candidate for choosing
the cut, for captures that identify speakers only; see below.

The dialogues are clean synthetic speech with planned gaps. Real meetings may
hold longer silences between speakers, where a pause rule could do better.

That candidate was measured the same day: diarization first, then cuts between
its turns, from 15 s before to 5 s after the 30 s mark. Condition A, both models
on `cuda`:

| Model | Cuts | Inside a turn | Characters lost of 5,362 | Drops after a cut | Short turns missing of 65 | Long turns missing of 79 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| `tea-asr-1.1` | today | 34 of 46 | 182 | 1 | 7 | 0 |
| `tea-asr-1.1` | between turns | 7 of 52 | 261 | 3 | 8 | 2 |
| `tea-asr-1.1-mini` | today | 34 of 46 | 402 | 7 | 12 | 1 |
| `tea-asr-1.1-mini` | between turns | 7 of 52 | 235 | 1 | 18 | 0 |

Fewer cuts fall inside turns, but the loss does not fall with them. The default
model loses more. Mini loses fewer long stretches but more short replies, which
now often stand at the start or the end of a chunk. Reference turns give the same
picture (265 and 239 characters), so better diarization would not change it. The
order stays as it is: recognition, then speaker separation, then labels. The
owner closed #556 on 2026-12-13; the prototype was not kept.

## Can a skipped stretch be found afterwards?

2026-12-13. Measurement for issue #557, on the same 13 dialogues and the saved
reports of both models. Two detectors looked for a stretch of at least 2 s
without a recognized word: one for sound energy in it, the other for speech in
any speaker's diarization turns, which exist only with `identifySpeakers: true`.

In A, energy found 4 of mini's 9 losses of at least 1 s and the turns found 3;
both found the only loss of `tea-asr-1.1`. Neither raised a false alarm on the
clean dialogues. On inserted sounds that are not speech, energy fired on all 46
samples of a hum, a tone and noise bursts. The turns fired on none of the 184
sounds without a voice, but on 38 of 46 synthetic laughs and on all 46 samples
of babble.

The owner decided on 2026-12-13 not to build a detector: how often such a
warning is right in a real recording cannot be measured, so it would confuse
more than it helps. The script was removed; commit `1c15bd59` has it and the
full results.

## Does digital silence between turns cost turns?

2026-12-13. Measurement for issue #570. The gaps in these dialogues are exact
silence: every sample is zero. Real rooms never are, but recordings of calls that
send nothing while nobody speaks, edited recordings and listening exams hold such
stretches: each exam measured has 120 to 196 of at least 1.5 s, two
real meeting recordings have none. The question was whether the silence itself makes
the recognizer leave out turns, and whether the runtime should shorten it.

**The silence does it.** A dialogue of six turns was mixed with gaps of 200 ms to
5 s, once as exact silence and once with noise 50 dB below the speech
(`tea-asr-1.1`, `cuda`). With noise no turn was missing in any of the seven mixes.
With exact silence none was missing up to 1 s, and one or two in each mix from 1.5 s.
The words are already absent from the recognizer's raw text, so no later step
drops them.

**What the runtime does now.** Before recognition it shortens every stretch of
digital silence longer than 500 ms to 500 ms, for both models, and maps all times
back to the recording. "Shortened" below is this product code.

**The results above stay.** At the planned gaps of the 13 dialogues (at most 2 s,
most below 800 ms) the recognizer keeps 96.6 % of the characters and misses 7 turns,
with the silence as it is and with it shortened. With every gap set to 2 s it is
different:

| 13 dialogues, all gaps 2 s, `tea-asr-1.1` | Characters kept | Missing turns of 149 |
| --- | ---: | ---: |
| Silence as it is | 92.4 % | 7 |
| Shortened to 0.5 s | 97.5 % | 2 |
| Chunks end at silences of 1 s or more | 97.5 % | 1 |

With mini, shortening moved it from 86.7 % to 88.8 % (22 to 14 missing turns).

**On real exams more lines are found, but not everywhere.** Two published listening
exams (Japanese), `tea-asr-1.1`. A script line counts when at least one run of that
part heard half of it or more, 466 lines in all; it is missing when a run has less than a
fifth of it. The runs are these two and those of issue #529 on the same recordings. The
second parts were run after the first parts had shown no gain:

| | Lines | Mean recall, as it is -> shortened | Missing lines |
| --- | ---: | ---: | ---: |
| Exam 1, minutes 0 to 25 | 144 | 0.915 -> 0.897 | 0 -> 2 |
| Exam 1, the rest | 102 | 0.838 -> 0.847 | 0 -> 0 |
| Exam 2, minutes 0 to 25 | 126 | 0.886 -> 0.891 | 1 -> 0 |
| Exam 2, the rest | 94 | 0.796 -> 0.846 | 7 -> 2 |
| Together | 466 | 0.866 -> 0.874 | 8 -> 4 |

Whole pieces move in both directions: the text with shortened silence lacks seven pieces of 30 characters or more that the original run had (474
characters) and gains six (319). An earlier version of the same idea, which also
shortened very quiet stretches that are not exact silence, gave 0.921 on the first part
of exam 1 instead of 0.897. Shortening moves the chunk cuts and the content of every
later chunk, and which stretch gets lost reacts to that as much as to the silence.

Two other treatments were refuted:

- **Filling the silence with quiet noise.** In the same mixes and two finished recordings the
  original had 8 missing turns. Noise from -50 to -90 dBFS left 3 to 8, and one mix of
  500 ms lost a turn it had kept before.
- **Ending chunks at the silences.** Good on the dialogues, but on the first part of exam 1 the mean
  recall fell to 0.907 with two missing lines, and 8 chunks reached the generation
  limit.

**Adopted, for both models.** The decision rests on `tea-asr-1.1`, the model a machine
with a suitable GPU uses: the gain on dialogues with long gaps is clear, and over both
exams fewer lines are missing. It has a price: one of the four exam parts got worse,
and the characters in the longer pieces that are lost outnumber those won. What could
be tried if a real recording shows this harm: treat only chunks that mostly consist of
silence, so that other recordings keep their cuts. Real calls with such silence and
known words were not at hand.

## Reproducing

Synthesize and mix with `synthesize_speech_benchmark.ps1`, diarize with
`capture-runtime:speech-dialogue-diarization`, and run
`capture-runtime:speech-dialogue-benchmark`; the commands are in
`packages/capture-runtime/scripts/speech_benchmark.md`. The reports hold every
row, every turn's recall and characters, the words of A and D with their
assigned speakers, each cut's losses, and the aggregates quoted above.

The runtime now also raises quiet speech (issue #529). Every result above is without that
step: pass `--original-level`, and `--exact-silence` for the silence as it is. For gaps of
2 s, set every `gapBeforeMs` after the first of a dialogue to 2000 in a copy of the
manifest. `speech_lost_turns.py` mixes the dialogue of six turns.

The measurement for #557 ran with `speech_unrecognized_stretches.py`; the script
and its commands are in commit `1c15bd59`.
