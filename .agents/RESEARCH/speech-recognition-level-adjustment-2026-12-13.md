# Does levelling the audio recover a quiet speaker?

2026-12-13. Measurement for Capture Runtime issue #529.

## Question

When one speaker is close to the microphone and another is far away, part of the
quiet speech is missing from the transcript. On one real recording FFmpeg's
`dynaudnorm` behind an 80 Hz high-pass gave 14 to 17 % more characters. More
characters are not more correct characters, so the question is measured on speech
with known words: is there a treatment that makes quiet speech recognizable
without making anything worse, and should it run always, only when the levels
differ, or not at all?

## Answer

- **Treating the whole recording: no.** This is what the first measurement on the
  real recording did. Words of the quiet speaker come back, but the loud speaker
  can lose a whole turn, also when both speakers are equally loud.
- **`speechnorm`, with the chunk cuts of the untreated recording: yes, always on.**
  With `tea-asr-1.1` a run with criteria fixed before it found clearly fewer character
  errors at -20 and -35 dB and no harm at equal levels, on dialogues not used before and
  with an echo and louder noise. See [Confirmation](#confirmation).
- **The small model pays for it.** With `tea-asr-1.1-mini` the same step raises the
  errors of the ordinary dialogues from 7.5 % to 9.0 %, over the limit fixed before that
  run. The decision rests on the default model alone, and the step runs for both models:
  who chooses the small one accepts this. See [Regression](#regression).

## Data

The invented two-speaker dialogues of
[dialogue turns](speech-recognition-dialogue-turns-2026-12-09.md), read by two
synthetic voices. Speaker A stays at -22 dBFS. Speaker B is 0, 20, 30 or 35 dB
quieter. Three kinds of recording:

- **Close turns, quiet room**: the planned gaps of the dialogue, noise 50 dB below
  A, with B at 0, -20 and -35 dB. Small model: `d05`, `d06`, `d13`. Default model:
  these, `d10`, and `d09` where stated.
- **Close turns, distant voice**: B also has the echo of a room (0.5 s, as much
  echo as direct sound), and the noise is 40 dB below A. `d05`, `d06`, `d09`,
  `d10`, `d13`, with B at -20 and -30 dB. Small model only.
- **Long gaps**: 20 s of noise between all turns. `d06` and `d13`, with B at 0,
  -20 and -35 dB. Small model only.

Every recording has a noise floor from the first sample to the last, also in the
pauses (about 8 units of 16-bit PCM in the quiet room, 25 with the distant voice).
No pause is digital silence. The losses below are therefore not those of issue
#570, where a long digital silence makes the recognizer leave out turns, and no
treatment can win here only because it fills such a silence.

## Method

`packages/capture-runtime/scripts/speech_level_benchmark.py` applies a treatment
and gives the result to the runtime's own adapter.

| Treatment | What it does | Time for 90 s of audio |
| --- | --- | ---: |
| `dynaudnorm` | 80 Hz high-pass, then FFmpeg's dynamic normalizer, gain up to 26 dB | 0.06 s |
| `speechnorm` | FFmpeg's speech normalizer, gain up to 26 dB | 0.08 s |
| `loudnorm` | FFmpeg's EBU R128 normalizer in one pass | 2.4 s |
| `gain` | own gain per 1 s window up to 24 dB, none where only noise is present | 0.05 s |

There are two places to apply a treatment:

- **Before the cut.** The whole recording is treated, and the runtime cuts the
  treated audio into chunks at the quietest 100 ms near each 30 s mark. A treatment
  changes which point is the quietest, so it also moves the cuts.
- **After the cut.** The chunks keep the cuts of the untreated audio
  (`--untreated-cuts`). The benchmark still filters the recording in one pass, and
  so does the runtime. Filtering each chunk alone was not measured. It is not the
  same: the gain depends on the sound before, so up to the first 4 s of a chunk come
  out differently, by up to 6 dB.

The first rounds ran with `tea-asr-1.1-mini`, the later ones with the default model
`tea-asr-1.1`, all on `cuda` (RTX 4060 Laptop GPU) without CPU fallback. The model
and device the adapter reports were checked for every recording. Speaker separation
ran on `cpu`.

The instrument was checked before any model ran. An impulse stays on its sample
with every treatment. Correlating each turn before and after a treatment shows no
shift (at most 8 samples, 0.5 ms, from the phase of the high-pass). The untreated
levels are what they say within 0.2 dB. With B at -20 dB in long gaps, B comes out
at -17 (`dynaudnorm`), -16 (`speechnorm`), -29 (`loudnorm`) and -23 dBFS (`gain`).
`dynaudnorm` and `speechnorm` raise the noise in the gaps from -72 to -46 dBFS,
`loudnorm` to -60, `gain` not at all. All four raise a short quiet reply right
beside the loud voice much less than a long quiet turn.

## Results

### Default model

Character error rate. Before the cut four dialogues were measured, after the cut
five (`d09` added), so compare each treatment with the untreated column of its own
block:

| B against A | Before the cut: untreated | `dynaudnorm` | After the cut: untreated | `dynaudnorm` | `speechnorm` |
| --- | ---: | ---: | ---: | ---: | ---: |
| 0 dB | 2.5 % | 8.1 % | 2.1 % | 5.9 % | 2.1 % |
| -20 dB | 6.1 % | 7.9 % | 5.1 % | 6.0 % | 2.3 % |
| -35 dB | 16.8 % | 5.9 % | 14.8 % | 9.9 % | 8.1 % |

After the cut, -20 and -35 dB together (10 recordings, 3,100 characters, 1,256 of
them B's):

| | Untreated | `dynaudnorm` | `speechnorm` |
| --- | ---: | ---: | ---: |
| Lost characters of B (quiet) | 248 | 148 | 119 |
| Lost characters of A (loud) | 59 | 98 | 41 |
| Recordings better / same / worse | | 5/4/1 | 7/3/0 |

- `dynaudnorm` costs the loud speaker a whole turn of 60 characters in `d10`, at
  equal levels and at -20 dB, in both places. It is out.
- `speechnorm` has no such loss. At equal levels three of five texts are identical,
  and the other two have one more wrong character in total.
- Its gain at -20 dB is almost one event: a turn of B in `d06` that loses 42 of 63
  characters untreated and 1 treated. At -35 dB all five recordings improve, most
  of all the quick questions of `d13`.
- `speechnorm` before the cut, `gain` and `loudnorm` did not run with this model.

### Small model

16 recordings with close turns and B quieter (6 in the quiet room, 10 with the
distant voice), 4,864 characters, 1,908 of them B's:

| Before the cut | Untreated | `gain` | `dynaudnorm` | `speechnorm` | `loudnorm` |
| --- | ---: | ---: | ---: | ---: | ---: |
| Character error rate | 14.9 % | 18.3 % | 17.9 % | 19.1 % | 18.1 % |
| Lost characters of B | 407 | 269 | 264 | 347 | 277 |
| Lost characters of A | 319 | 622 | 603 | 581 | 603 |
| Recordings better / same / worse | | 6/0/10 | 5/3/8 | 7/1/8 | 8/2/6 |

| After the cut | Untreated | `gain` | `dynaudnorm` | `loudnorm` |
| --- | ---: | ---: | ---: | ---: |
| Character error rate | 14.9 % | 15.0 % | 14.4 % | 15.0 % |
| Lost characters of B | 407 | 325 | 375 | 408 |
| Lost characters of A | 319 | 400 | 325 | 323 |
| Recordings better / same / worse | | 3/5/8 | 5/4/7 | 2/8/6 |

Before the cut every treatment is worse in total. Most lost characters belong to
whole turns that the recognizer leaves out, and which turn it leaves out depends on
the cuts: the runtime is known to leave out speech after a cut inside a turn.

After the cut the treatments change little. With the distant voice, the more
realistic kind, `dynaudnorm` and `loudnorm` then differ from the untreated audio by
0.1 percentage points. `speechnorm` ran after the cut on the six quiet-room
recordings only: 14.6 % against 17.7 %, better in three and worse in one, nearly all
of it from two turns at -20 dB.

### Long gaps

Small model. With 20 s between the turns the untreated recognizer reads the quiet
voice well. At -20 dB it loses 6 of B's 193 characters, as many as at equal levels,
and at -35 dB 24. Level alone is not what makes quiet speech disappear; a quiet turn
close to a loud one is what gets lost.

No treatment made the recognizer invent text in the 20 s stretches, also not where
the noise was raised by 26 dB: no recording has an inserted character. The noise is
steady.

### Speaker separation

The separation did not need a treatment. With the default model and B at -35 dB, the
turns of the untreated audio put 1 of 1,052 words on the wrong speaker. For the words
recognized after `dynaudnorm`, the turns of the untreated audio gave 1 wrong of 1,183
and those of the treated audio 3. Only recognized words are scored, and the two
voices are easy to tell apart.

### Equal levels

Before the cut, nearly every text changed at equal levels with both models; the
small model's error rate with close turns moved from 5.2 % to between 4.1 and 6.2 %.
After the cut, `speechnorm` with the default model changed two texts of five. Stored
reference transcripts would have to be checked again in either case.

## What is not proved

- With the small model, `speechnorm` after the cut was measured at unequal levels on
  six quiet-room recordings only, not with the echo and the louder noise.
- The real recording's 14 to 17 % more characters are not explained. It has no
  reference transcript, so nobody knows how many of them are correct. A treated
  recording gets other cuts, and other cuts alone can bring back or lose a turn of
  60 characters in a recording of 360.
- The voices are synthetic, two, and differ in sex. Background voices, typing and
  music were not tested, so neither is invented text from them.
- The recordings are a few dialogues at several levels and not independent. One lost
  turn moves a result by percentage points.
- The path in 120 s windows was not measured with known words. There each window is
  treated on its own, so two overlapping windows can treat the same moment with
  different gains.

## Confirmation

The first rounds had picked `speechnorm` after the cut on the same five dialogues they
reported, so it was run once more with `tea-asr-1.1` on `cuda`. The criteria were fixed
before the run: at equal levels at most 0.3 points more character errors, at -20 dB not
more, at -35 dB at least 1 point fewer, and not worse with the echo and the louder noise.
All hold.

| Character error rate, untreated -> `speechnorm` | 0 dB | -20 dB | -35 dB |
| --- | ---: | ---: | ---: |
| The eight dialogues not used before, quiet room | 2.73 % -> 2.60 % | 11.25 % -> 4.96 % | 19.88 % -> 12.15 % |
| The five used ones, distant voice | 2.06 % -> 2.13 % | 6.26 % -> 3.74 % | 38.06 % -> 16.84 % |
| Recordings better / same / worse, eight dialogues | 3/3/2 | 4/2/2 | 5/3/0 |
| Recordings better / same / worse, distant voice | 1/2/2 | 3/1/1 | 4/0/1 |

At equal levels the distant voice costs 1 character in 1,550. With `speechnorm` no
recording has an inserted character.

## In the runtime

The runtime raises the level of every recording (`speech_level.py`). There is no option
and no detection of unequal levels, because the default model loses nothing by it at
equal levels. The order is:

1. Long digital silence is shortened (issue #570, see
   [dialogue turns](speech-recognition-dialogue-turns-2026-12-09.md#does-digital-silence-between-turns-cost-turns)).
   This comes first: raised by 26 dB, the single steps of dithered silence would no
   longer count as silence.
2. The cuts of the 30 s chunks are placed where this untreated audio is quiet.
3. The whole audio is raised in one pass and cut there. No sample moves, so times are
   mapped back to the recording as without this step.

The recognizer, the aligner and a repeat on the CPU get the same chunks. A chunk that
reaches the generation limit is halved at the quietest point of the raised audio and not
treated again. The speaker separation decodes the recording on its own and gets it
untreated. The filter runs on the CPU and takes about 40 ms for 90 s of audio, 3 s for
90 minutes.

The filter is the one of the benchmark, sample by sample. The benchmark runs above
treated the audio first and wrote the result as 16-bit samples; the runtime treats the
decoded 16-bit samples. On 52 recordings (all 13 dialogues at 0, -20 and -35 dB, and at
-35 dB with the distant voice) the difference lies 53 dB below the signal. The runs were
not repeated for it; the benchmark script now treats the audio where the runtime does.
[Regression](#regression) ran the runtime's own code.

## Regression

This step alone, long digital silence left as it is. The 13 dialogues as they are mixed,
both voices equally loud, pauses exact silence:

| `tea-asr-1.1-mini`, `cuda` | Without | With |
| --- | ---: | ---: |
| Character errors of 5,362 | 402 (7.50 %) | 483 (9.01 %) |
| Missing turns of 149 | 13 | 18 |
| Dialogues better / same / worse | | 1/3/9 |

The limit was 0.3 points more. One long turn of the first speaker that disappears
(63 characters, at the start of `d07`) is most of it, but nine dialogues got worse and
one got better, so it is not that turn alone.

The default model was then checked on other material, `tea-asr-1.1` on `cuda`:

| | Without | With |
| --- | ---: | ---: |
| Two published listening exams (Japanese), mean recall of 466 script lines | 0.866 | 0.868 |
| Missing script lines | 8 | 6 |
| Pieces of 30 characters or more that only this run has | 1 (77 characters) | 2 (115) |
| A real recording of 40 minutes, characters | 6,370 | 6,695 |
| Pieces of more than 15 characters that only this run has | 1 (19 characters) | 5 (244) |
| Expected-terms corpus, recall of the terms with 0 / 12 / 50 / 200 terms given | 11 / 31 / 14 / 19 % | the same |
| Its character errors outside the terms | 1.1 to 1.4 % | 0.9 to 1.1 % |

On the first 25 minutes of one exam the step cost two script lines (recall 0.915 ->
0.902). The other three parts found four lines more, though the recall of one fell
slightly (0.838 -> 0.830). The real recording has no reference text, so nobody knows how
many of its additional characters are correct.

## Together with shortened silence

The runtime also shortens long digital silence, so both steps were measured together, with
`tea-asr-1.1` on `cuda`. The exams are the two listening exams above. A script line counts
when at least one run of its part heard half of it or more, the same 466 lines in every
column; it is missing when a run has less than a fifth of it. The cells are mean recall and
missing lines:

| | As it is | Level only | Silence only | Both |
| --- | ---: | ---: | ---: | ---: |
| Exam 1, minutes 0 to 25 (144 lines) | 0.915, 0 | 0.902, 2 | 0.897, 2 | 0.895, 2 |
| Exam 1, the rest (102) | 0.838, 0 | 0.830, 0 | 0.847, 0 | 0.844, 0 |
| Exam 2, minutes 0 to 25 (126) | 0.886, 1 | 0.893, 0 | 0.891, 0 | 0.887, 0 |
| Exam 2, the rest (94) | 0.796, 7 | 0.823, 4 | 0.846, 2 | 0.851, 1 |
| Together (466) | 0.866, 8 | 0.868, 6 | 0.874, 4 | 0.873, 3 |
| 13 dialogues, all gaps 2 s: characters kept, missing turns of 149 | 92.4 %, 7 | 93.3 %, 3 | 97.5 %, 2 | 97.4 %, 0 |

The rule for the second parts was fixed before their run with both steps: over all parts
more mean recall than without, and not more missing lines. It holds. The clear gain is fewer
missing lines. The mean rises by 0.006, which is about the size of chance: with both steps
and a start 0.4 s later it is 0.869 with 4 missing lines, 0.004 lower. The first part of
exam 1 got worse. Of the pieces of 30 characters or more, both steps lose eight (532
characters) and win six (306).

On the real recording of 40 minutes both steps give the same text as the level step alone,
6,695 characters; it has no long digital silence.

The chunks the runtime gives its models equal those of this measurement, sample by sample,
for the 13 dialogues (planned gaps and 2 s) and for three whole exam recordings.

## Reproducing

The commands are in `packages/capture-runtime/scripts/speech_benchmark.md`. "After
the cut" is `--untreated-cuts`, the distant voice `--room --noise-db -40`.
