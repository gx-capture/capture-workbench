from __future__ import annotations

import numpy as np
import pytest

from capture_runtime.contracts import (
    CaptureEngine,
    CaptureEventType,
    TimeLocator,
)
from capture_runtime.speech.domain.transcript.models import SpeechWord, UnfinishedChunk
from capture_runtime.speech.domain.window.models import (
    WindowTranscript,
    WindowTranscriptSegment,
)
from capture_runtime.speech.infrastructure.progressive_audio import (
    DecodedAudioWindow,
    ProgressiveAudioSession,
    ProgressiveSessionEvent,
)
from capture_runtime.speech.infrastructure.progressive_speech import (
    SpeechRecognitionWindowTranscriber,
)
from tests.speech_model_fakes import FakeModels, adapter


def test_mostly_silent_windows_keep_the_original_overlap_midpoint(tmp_path, monkeypatch):
    fake = FakeModels(monkeypatch)
    fake.alignment = [{"text": "complete", "start_time": 0.5, "end_time": 0.7}]
    audio = np.zeros(210 * 16000, dtype=np.float32)
    audio[110 * 16000 : 111 * 16000] = 0.25
    windows = iter([audio[: 120 * 16000], audio[90 * 16000 :]])
    recognizer = adapter(tmp_path, fake)
    monkeypatch.setattr(recognizer, "_decoder", lambda *_a, **_kw: next(windows))
    session = ProgressiveAudioSession(
        transcriber=SpeechRecognitionWindowTranscriber(recognizer, temp_dir=tmp_path)
    )
    # The first window holds the word past 105 s. The second owns it at local 20 s.
    first = session.consume_window(DecodedAudioWindow(0, 120000, b"first"))
    assert not [row for event in first for row in event.segments]
    events = session.consume_window(DecodedAudioWindow(90000, 210000, b"second"))
    events.extend(session.finish())
    (row,) = [row for event in events for row in event.segments]
    assert row.locator == TimeLocator(start_ms=110000, end_ms=110200)
    assert events[-2].covered_until_ms == 210000
    assert events[-1].event_type is CaptureEventType.COMPLETED


def test_a_sentence_across_removed_silence_is_published_by_one_window_only(tmp_path, monkeypatch):
    # One sentence at 88 s and 111 s has its middle in the first window's half of the
    # overlap, and the second window hears only its end.
    fake = FakeModels(monkeypatch)
    audio = np.zeros(210 * 16000, dtype=np.float32)
    for second in (88, 111):
        audio[second * 16000 : (second + 1) * 16000] = 0.25
    heard = iter(
        [
            (audio[: 120 * 16000], "前一句，後一句。", [0.6, 2.1]),
            (audio[90 * 16000 :], "那後一句。", [0.6]),
        ]
    )

    def decode(*_args, **_kwargs):
        samples, fake.transcript, starts = next(heard)
        fake.alignment = [
            {"text": text, "start_time": start, "end_time": start + 0.5}
            for text, start in zip(fake.transcript.strip("。").split("，"), starts, strict=True)
        ]
        return samples

    recognizer = adapter(tmp_path, fake)
    monkeypatch.setattr(recognizer, "_decoder", decode)
    session = ProgressiveAudioSession(
        transcriber=SpeechRecognitionWindowTranscriber(recognizer, temp_dir=tmp_path)
    )
    events = session.consume_window(DecodedAudioWindow(0, 120000, b"first"))
    events.extend(session.consume_window(DecodedAudioWindow(90000, 210000, b"second")))
    events.extend(session.finish())
    rows = [row for event in events for row in event.segments]
    assert [(row.locator.start_ms, row.text) for row in rows] == [
        (88100, "前一句，"),
        (111100, "那後一句。"),
    ]


class FakeTranscriber:
    def __init__(self, results: dict[int, WindowTranscript]) -> None:
        self.results = results

    def transcribe(self, window: DecodedAudioWindow) -> WindowTranscript:
        return self.results[window.start_ms]


def _engine(device: str = "cuda") -> CaptureEngine:
    return CaptureEngine(
        engine="speech-recognition",
        model="tea-asr-1.1" if device == "cuda" else "tea-asr-1.1-mini",
        digest=f"sha256:{'b' * 64}",
        device=device,
    )


def test_progressive_session_merges_overlap_and_emits_checkpoint() -> None:
    windows = [
        DecodedAudioWindow(0, 120_000, b"one"),
        DecodedAudioWindow(90_000, 210_000, b"two"),
        DecodedAudioWindow(210_000, 330_000, b"gap-one"),
        DecodedAudioWindow(330_000, 450_000, b"gap-two"),
        DecodedAudioWindow(450_000, 510_000, b"gap-three"),
        DecodedAudioWindow(510_000, 630_000, b"three"),
    ]
    transcriber = FakeTranscriber(
        {
            0: WindowTranscript(
                (WindowTranscriptSegment(80_000, 120_000, "same words"),), _engine()
            ),
            90_000: WindowTranscript(
                (
                    WindowTranscriptSegment(0, 40_000, "SAME   WORDS"),
                    WindowTranscriptSegment(45_000, 65_000, "later words"),
                ),
                _engine(),
            ),
            210_000: WindowTranscript((), _engine()),
            330_000: WindowTranscript((), _engine()),
            450_000: WindowTranscript((), _engine()),
            510_000: WindowTranscript(
                (WindowTranscriptSegment(80_000, 100_000, "five minute words"),), _engine()
            ),
        }
    )
    session = ProgressiveAudioSession(
        transcriber=transcriber,
    )

    events: list[ProgressiveSessionEvent] = []
    for window in windows:
        events.extend(session.consume_window(window))

    assert [event.event_type for event in events] == [
        CaptureEventType.SEGMENT,
        CaptureEventType.SEGMENT,
        CaptureEventType.CHECKPOINT,
        CaptureEventType.SEGMENT,
        CaptureEventType.CHECKPOINT,
    ]
    assert [segment.text for event in events for segment in event.segments] == [
        "same words",
        "later words",
        "five minute words",
    ]
    assert events[-1].partial_revision == 3
    assert events[-1].covered_until_ms == 600_000
    finished = session.finish()
    assert finished[-2].covered_until_ms == 630_000
    assert finished[-1].warnings == ()


@pytest.mark.parametrize(
    "distinct",
    [
        UnfinishedChunk(False, 30_000, 35_000),
        UnfinishedChunk(True, 5_000, 10_000),
    ],
)
def test_progressive_session_counts_distinct_chunks_and_deduplicates_overlap(
    distinct: UnfinishedChunk,
) -> None:
    first = UnfinishedChunk(False, 95_000, 100_000)
    duplicate = UnfinishedChunk(False, 5_000, 10_000)
    session = ProgressiveAudioSession(
        transcriber=FakeTranscriber(
            {
                0: WindowTranscript((), _engine(), unfinished_chunks=(first,)),
                90_000: WindowTranscript((), _engine(), unfinished_chunks=(duplicate, distinct)),
            }
        ),
    )
    session.consume_window(DecodedAudioWindow(0, 120_000, b"first"))
    session.consume_window(DecodedAudioWindow(90_000, 210_000, b"second"))
    completion = session.finish()[-1]

    assert completion.warnings == ("Speech recognition generation limit reached in 2 chunk(s).",)


def test_progressive_session_keeps_each_moment_of_an_overlap_from_one_window() -> None:
    # Both windows hear 90-120 s, and speech recognition writes the same speech in a
    # different script in each; the first window keeps up to the middle of
    # the overlap (105 s), the second from there.
    windows = [
        DecodedAudioWindow(0, 120_000, b"first"),
        DecodedAudioWindow(90_000, 210_000, b"second"),
    ]
    transcriber = FakeTranscriber(
        {
            0: WindowTranscript(
                (
                    WindowTranscriptSegment(95_000, 100_000, "有一個本於事實的陳述"),
                    WindowTranscriptSegment(110_000, 115_000, "對對對 那如果都是讀字的話"),
                ),
                _engine(),
            ),
            90_000: WindowTranscript(
                (
                    WindowTranscriptSegment(5_000, 10_000, "有一个本于事实的陈述"),
                    WindowTranscriptSegment(20_000, 25_000, "对对对那如果都是读字的话"),
                    WindowTranscriptSegment(40_000, 45_000, "下一句"),
                ),
                _engine(),
            ),
        }
    )
    session = ProgressiveAudioSession(
        transcriber=transcriber,
    )

    first = session.consume_window(windows[0])
    # The first window's text past 105 s waits for the second window.
    assert [segment.text for event in first for segment in event.segments] == [
        "有一個本於事實的陳述"
    ]
    events = [*first, *session.consume_window(windows[1]), *session.finish()]
    segments = [segment for event in events for segment in event.segments]

    assert [segment.text for segment in segments] == [
        "有一個本於事實的陳述",
        "对对对那如果都是读字的话",
        "下一句",
    ]
    assert [segment.order for segment in segments] == [0, 1, 2]
    assert [segment.locator.start_ms for segment in segments] == [
        95_000,
        110_000,
        130_000,
    ]


def test_progressive_session_keeps_the_last_window_text_at_the_end() -> None:
    windows = [DecodedAudioWindow(0, 120_000, b"only")]
    transcriber = FakeTranscriber(
        {0: WindowTranscript((WindowTranscriptSegment(115_000, 119_000, "goodbye"),), _engine())}
    )
    session = ProgressiveAudioSession(
        transcriber=transcriber,
    )

    session.consume_window(windows[0])
    events = session.finish()

    assert events[-1].event_type is CaptureEventType.COMPLETED
    assert [segment.text for event in events for segment in event.segments] == ["goodbye"]


def test_progressive_session_keeps_listening_past_a_silent_opening() -> None:
    windows = [
        DecodedAudioWindow(0, 300_000, b"waiting room"),
        DecodedAudioWindow(270_000, 400_000, b"interview"),
    ]
    transcriber = FakeTranscriber(
        {
            0: WindowTranscript((), _engine()),
            270_000: WindowTranscript(
                (WindowTranscriptSegment(40_000, 45_000, "Please state your name."),), _engine()
            ),
        }
    )
    session = ProgressiveAudioSession(
        transcriber=transcriber,
    )

    events = [
        *session.consume_window(windows[0]),
        *session.consume_window(windows[1]),
        *session.finish(),
    ]

    assert events[0].event_type is CaptureEventType.CHECKPOINT
    assert events[0].covered_until_ms == 300_000
    assert events[-1].event_type is CaptureEventType.COMPLETED
    segments = [segment for event in events for segment in event.segments]
    assert [segment.text for segment in segments] == ["Please state your name."]
    assert segments[0].locator.start_ms == 310_000


def test_progressive_session_completes_audio_without_speech_once_it_is_all_heard() -> None:
    windows = [DecodedAudioWindow(0, 300_000, b"silence")]
    transcriber = FakeTranscriber({0: WindowTranscript((), _engine())})
    session = ProgressiveAudioSession(
        transcriber=transcriber,
    )

    assert session.consume_window(windows[0])[-1].event_type is CaptureEventType.CHECKPOINT
    events = session.finish()

    assert events[-1].event_type is CaptureEventType.COMPLETED
    assert events[-1].error is None
    assert not any(event.segments for event in events)


def test_progressive_whitespace_is_not_published_as_a_raw_segment() -> None:
    session = ProgressiveAudioSession(
        transcriber=FakeTranscriber(
            {0: WindowTranscript((WindowTranscriptSegment(0, 1000, " \t\n"),), _engine())}
        )
    )
    events = session.consume_window(DecodedAudioWindow(0, 2000, b"silence")) + session.finish()
    assert events[-1].event_type is CaptureEventType.COMPLETED
    assert not any(event.segments for event in events)


def _spoken(start_s: float, text: str, *, word_ms: int = 200) -> WindowTranscriptSegment:
    """A sentence with one word for each character; punctuation stays on the word before it."""
    words: list[SpeechWord] = []
    at_ms = round(start_s * 1000)
    for character in text:
        if character.isalnum():
            words.append(SpeechWord(at_ms, at_ms + word_ms, character))
            at_ms += word_ms
        else:
            last = words.pop()
            words.append(SpeechWord(last.start_ms, last.end_ms, last.text + character))
    return WindowTranscriptSegment(words[0].start_ms, words[-1].end_ms, text, tuple(words))


def _published(
    *windows: tuple[float, float, list[WindowTranscriptSegment]],
) -> list[tuple[int, int, str]]:
    """The rows of (start s, end s, sentences) windows. Sentence times count from the window."""
    session = ProgressiveAudioSession(
        transcriber=FakeTranscriber(
            {
                round(start * 1000): WindowTranscript(tuple(heard), _engine())
                for start, _, heard in windows
            }
        )
    )
    events: list[ProgressiveSessionEvent] = []
    for start, end, _ in windows:
        window = DecodedAudioWindow(round(start * 1000), round(end * 1000), b"a")
        events.extend(session.consume_window(window))
    events.extend(session.finish())
    rows = []
    for row in (row for event in events for row in event.segments):
        assert row.order == len(rows)
        assert isinstance(row.locator, TimeLocator)
        rows.append((row.locator.start_ms, row.locator.end_ms, row.text))
    return rows


def test_two_short_turns_at_the_border_are_published_once_however_they_are_grouped() -> None:
    # The border lies at 105 s. One of the windows hears both turns as one sentence.
    def apart(start: int) -> list[WindowTranscriptSegment]:
        return [_spoken(101 - start, "請坐。"), _spoken(106.9 - start, "謝謝。")]

    def together(start: int) -> list[WindowTranscriptSegment]:
        first, second = apart(start)
        return [
            WindowTranscriptSegment(
                first.start_ms, second.end_ms, "請坐。謝謝。", first.words + second.words
            )
        ]

    expected = [(101_000, 101_400, "請坐。"), (106_900, 107_300, "謝謝。")]
    assert _published((0, 120, together(0)), (90, 210, apart(90))) == expected
    assert _published((0, 120, apart(0)), (90, 210, together(90))) == expected


def test_a_window_without_punctuation_at_its_start_loses_no_text_at_the_border() -> None:
    # As measured with real speech (#575): the second window starts inside a turn and writes
    # its first 30 seconds as one sentence. The middle of that sentence lies before the
    # border, so neither window published what was said in the 25 seconds after it.
    unpunctuated = (
        "日以前就匯款了這個月的款項我有收到可是陽台從那時候開始漏水"
        "她拍了照片也寫了紀錄對她是跟我同住的室友"
    )
    rows = _published(
        (
            0,
            120,
            [
                _spoken(88, "租金我在五日以前就匯款了。"),
                _spoken(103.4, "這個月的款項我有收到，可是陽台從那時候開始漏水。"),
                _spoken(112.8, "她拍了照片，也寫了紀錄。"),
                _spoken(116.7, "對，她是跟我同住的"),
            ],
        ),
        (
            90,
            210,
            [_spoken(0, unpunctuated, word_ms=600), _spoken(32, "我請人去看過，他說要估價。")],
        ),
    )
    assert [text for _, _, text in rows] == [
        "租金我在五日以前就匯款了。",
        "這個月的款項我有收到，可是陽台從那時候開始漏水。",
        "她拍了照片，也寫了紀錄。",
        "對，她是跟我同住的室友",
        "我請人去看過，他說要估價。",
    ]


def test_a_turn_across_the_border_is_published_once_and_whole() -> None:
    # The first window ends inside the turn, and the windows write one word differently.
    rows = _published(
        (0, 120, [_spoken(111, "線我放在櫃子裡，遙控器的電池昨天換過，畫面偏藍就換另一條")]),
        (90, 210, [_spoken(21, "線我放在貴子裡，遙控器的電池昨天換過，畫面偏藍就換另一條線。")]),
    )
    assert rows == [
        (111_000, 116_400, "線我放在櫃子裡，遙控器的電池昨天換過，畫面偏藍就換另一條線。")
    ]


def test_words_join_the_windows_when_one_of_them_places_its_words_too_early() -> None:
    # The second window left out a stretch, so its first sentences are placed 20 s early.
    rows = _published(
        (
            0,
            120,
            [
                _spoken(102, "茶水和杯子放在桌下。"),
                _spoken(110, "投影機的線我週一放在櫃子裡。"),
                _spoken(114, "測試時把窗簾"),
            ],
        ),
        (
            90,
            210,
            [
                _spoken(0, "投影機的線我週一放在櫃子裡。"),
                _spoken(4, "測試時把窗簾拉上。"),
                _spoken(10, "電腦密碼貼在主機旁邊。"),
                _spoken(40, "講義印八十份就好。"),
            ],
        ),
    )
    assert rows == [
        (102_000, 103_800, "茶水和杯子放在桌下。"),
        (110_000, 112_600, "投影機的線我週一放在櫃子裡。"),
        (114_000, 115_202, "測試時把窗簾拉上。"),
        (115_202, 115_212, "電腦密碼貼在主機旁邊。"),
        (130_000, 131_600, "講義印八十份就好。"),
    ]


def test_a_repeated_phrase_at_a_different_time_does_not_anchor_the_join() -> None:
    phrase = "甲乙丙丁戊己庚辛"
    opening = _spoken(82, phrase, word_ms=875)
    clause = SpeechWord(102_000, 107_000, "請記得。")
    first = WindowTranscriptSegment(
        opening.start_ms, clause.end_ms, phrase + clause.text, (*opening.words, clause)
    )
    second = _spoken(20, phrase + "。", word_ms=1000)
    assert _published((0, 120, [first]), (90, 210, [second])) == [
        (82_000, 107_000, phrase + clause.text),
        (110_000, 118_000, phrase + "。"),
    ]


def test_a_later_window_with_speech_only_after_the_overlap_keeps_the_earlier_text() -> None:
    rows = _published(
        (0, 120, [_spoken(111, "回電。")]),
        (90, 210, [_spoken(36, "再見。")]),
    )
    assert rows == [(111_000, 111_400, "回電。"), (126_000, 126_400, "再見。")]


def test_a_sentence_join_preserves_the_space_before_the_continuation() -> None:
    phrase = "one two three four five six seven eight"

    def sentence(start_ms: int, text: str) -> WindowTranscriptSegment:
        parts = text.split()
        words = tuple(
            SpeechWord(
                start_ms + index * 200,
                start_ms + (index + 1) * 200,
                part + (" " if index < len(parts) - 1 else ""),
            )
            for index, part in enumerate(parts)
        )
        return WindowTranscriptSegment(start_ms, words[-1].end_ms, text, words)

    rows = _published(
        (0, 120, [sentence(110_000, phrase)]),
        (90, 210, [sentence(20_000, phrase + " nine.")]),
    )
    assert rows == [(110_000, 111_800, phrase + " nine.")]


def test_silence_at_the_border_keeps_the_other_windows_speech() -> None:
    assert _published((0, 120, []), (90, 210, [_spoken(8, "請坐。")])) == [
        (98_000, 98_400, "請坐。")
    ]
    assert _published((0, 120, [_spoken(111, "謝謝。")]), (90, 210, [])) == [
        (111_000, 111_400, "謝謝。")
    ]


def test_the_last_window_publishes_the_joined_text_without_ending_past_eof() -> None:
    phrase = "甲乙丙丁戊己庚辛"
    rows = _published(
        (0, 120, [_spoken(118.4, phrase)]),
        (90, 120.001, [_spoken(27.8, phrase + "壬癸子。")]),
    )
    assert rows == [(118_400, 120_001, phrase + "壬癸子。")]


def test_a_short_reply_without_a_length_is_published() -> None:
    # The aligner can give a word the same start and end.
    assert _published((0, 20, [_spoken(3, "好。", word_ms=0)])) == [(3_000, 3_001, "好。")]


def test_two_parts_of_a_sentence_stay_apart_when_together_they_are_too_long() -> None:
    # Neither window wrote punctuation for 30 seconds. One row for both would last 55 s.
    common = "這一段話兩個視窗都寫得一樣而且沒有標點"
    rows = _published(
        (0, 120, [_spoken(88, "甲" * 125 + common)]),
        (90, 210, [_spoken(23, common + "乙" * 125)]),
    )
    assert rows == [(88_000, 116_800, "甲" * 125 + common), (116_800, 141_800, "乙" * 125)]
