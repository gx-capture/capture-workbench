"""Exercise the opt-in candidates with synthetic images and loopback HTTP only."""

import base64
import io
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from capture_runtime.ocr.domain.page.models import PageRegion

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
try:
    import ocr_screenshot_eval as cli
    import ocr_screenshot_report as report
    import ocr_screenshot_runner as runner
    import ocr_screenshot_vlm as vlm
    from ocr_screenshot_spotting import parse_spotting
finally:
    sys.path.pop(0)


@pytest.fixture
def server():
    state = SimpleNamespace(calls=[], answer="corrected", stall=False, status=200, finish="stop")
    release = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state.calls.append((self.path, self.headers["Content-Type"], body))
            if state.stall:
                release.wait(2)
                return
            content = dict(
                choices=[dict(message=dict(content=state.answer), finish_reason=state.finish)],
                model="secret-alias",
                usage=dict(total_tokens=5),
            )
            self.send_response(state.status)
            self.send_header("Location", state.url)
            self.end_headers()
            self.wfile.write(json.dumps(content).encode())

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as http:
        state.url = f"http://127.0.0.1:{http.server_port}/v1/chat/completions"
        thread = threading.Thread(target=http.serve_forever, args=(0.01,))
        thread.start()
        try:
            yield state
        finally:
            release.set()
            http.shutdown()
            thread.join()


def sent_image(call, prompt):
    path, mime, body = call
    assert path == "/v1/chat/completions" and mime == "application/json"
    assert body["temperature"] == 0
    (message,) = body["messages"]
    assert message["role"] == "user"
    image, text = message["content"]
    assert text == dict(type="text", text=prompt)
    assert image["type"] == "image_url"
    prefix, data = image["image_url"]["url"].split(",")
    assert prefix == "data:image/png;base64"
    with Image.open(io.BytesIO(base64.b64decode(data))) as im:
        assert im.format == "PNG"
        return im.copy()


def test_timeout_and_no_redirect(server):
    image = Image.new("RGB", (2, 2))
    server.status = 307
    with pytest.raises(RuntimeError, match="307"):
        vlm.request(server.url, image, "OCR:")
    assert len(server.calls) == 1
    server.stall = True
    with pytest.raises(TimeoutError):
        vlm.request(server.url, image, "OCR:", timeout=0.1)


@pytest.mark.parametrize(
    "host", ["example.invalid", "192.0.2.1", "[::]", "127.0.0.1@example.invalid"]
)
def test_loopback_only(host):
    with pytest.raises(ValueError):
        vlm.endpoint(f"http://{host}/")


def test_selection():
    regions = [dict(confidence=1 - i / 20) for i in range(20)]
    for n in (5, 10, 20):
        params = runner.CANDIDATES[f"vlm-reread-low-{n}"]
        assert vlm.selected(regions, params) == list(range(19, 19 - n // 5, -1))
        assert vlm.selected(regions[:1], params) == [0]
        assert not vlm.selected([], params)
    control = runner.CANDIDATES["vlm-reread-random-10"]
    picked = vlm.selected(regions, control)
    assert len(set(picked)) == 2 and picked != [19, 18]
    assert vlm.selected(regions[::-1], control) == picked


@pytest.mark.parametrize(
    "answer",
    [
        "word<|LOC_100|><|LOC_200|><|LOC_900|><|LOC_800|>",
        "<|LOC_100|><|LOC_200|><|LOC_900|><|LOC_200|><|LOC_900|><|LOC_800|><|LOC_100|><|LOC_800|>word",
        '[{"text":"word","bbox":[100,200,900,800]}]',
        '[{"text":"word","poly":[[100,200],[900,200],[900,800],[100,800]]}]',
    ],
)
def test_normalized(answer):
    regions, failed = parse_spotting(answer, (200, 100), (400, 200))
    assert not failed
    assert regions == [
        dict(text="word", confidence=None, polygon=[(20, 20), (180, 20), (180, 80), (20, 80)])
    ]


@pytest.mark.parametrize("answer", ["", None, "{}", "[1]", "<|LOC_1|>"])
def test_invalid(answer):
    assert parse_spotting(answer, (100, 50), (200, 100)) == ([], True)


@pytest.mark.parametrize(
    ("answer", "text"),
    [
        ("!!!", "!!!"),
        ("[{", "[{"),
        ("word<|LOC_1|>", "word"),
        ('[{"text":"word","bbox":[1,2,3,1001]}]', "word"),
        ("[Photo]<|LOC_10|><|LOC_10|><|LOC_20|><|LOC_20|>\nnext", "[Photo]"),
    ],
)
def test_odd_line_keeps_the_page(answer, text):
    # One malformed line or location must not discard the rest of the page.
    regions, failed = parse_spotting(answer, (100, 50), (200, 100))
    assert not failed and regions[0]["text"] == text


@pytest.mark.parametrize("width,scale", [(100, 2), (1500, 1)])
def test_spotting_pixels(server, width, scale):
    server.answer = '[{"text":"word","bbox":[0,0,60,40]}]'
    result = vlm.spotting(server.url, Image.new("RGB", (width, 50)), "pixels")
    assert sent_image(server.calls[0], "Spotting:").size == (width * scale, 50 * scale)
    assert result["regions"][0]["polygon"][2] == (60 / scale, 40 / scale)


def test_unboxed_and_failure(server):
    server.answer = "first\nsecond"
    image = Image.new("RGB", (100, 50))
    result = vlm.spotting(server.url, image, "normalized")
    assert result["spotting"]["unboxed"] == 2
    counts, _ = report.evaluate(
        dict(kind="lines"), dict(sha256="id", lines=[], pairs=[]), [dict(result, sha256="id")]
    )
    assert counts["0.5"]["extra"] == 2
    assert counts["0.5"]["page_errors"] == 11
    server.answer = "{}"
    bad = vlm.spotting(server.url, image, "normalized")
    assert bad["regions"] == [] and bad["spotting"]["parse_failed"]


class Adapter:
    def extract_png(self, png):
        regions = [
            PageRegion("stable", 0.9, ((0, 0), (20, 0), (20, 10), (0, 10))),
            PageRegion("original", 0.1, ((30, 20), (60, 20), (60, 40), (30, 40))),
        ]
        return SimpleNamespace(regions=regions, device="cpu", execution_evidence_pending=False)

    def discard_open_evidence(self):
        pass


def test_run_and_report(server, tmp_path, monkeypatch):
    image = Image.new("RGB", (32, 22))
    image.putpixel((12, 7), (25, 30, 35))
    image.save(tmp_path / "source.png")
    case = dict(id="a", kind="spans", images=["source.png"], spans=["original", "corrected"])
    manifest = tmp_path / "cases.json"
    manifest.write_text(json.dumps(dict(cases=[case])))
    engines = []

    def engine(args, params, stack):
        engines.append(params)
        return Adapter()

    monkeypatch.setattr(runner, "engine", engine)
    name = "vlm-reread-low-10"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "eval",
            "run",
            "--device",
            "cpu",
            "--model-dir",
            str(tmp_path),
            "--manifest",
            str(manifest),
            "--out",
            str(tmp_path),
            "--vlm-url",
            server.url,
            "--candidate",
            "baseline",
            "--candidate",
            name,
            "--candidate",
            "vlm-spotting",
        ],
    )
    cli.main()
    assert len(engines) == 2
    crop = sent_image(server.calls[0], "OCR:")
    assert crop.size == (20, 15) and crop.getpixel((0, 0)) == (25, 30, 35)

    def read(candidate):
        return json.loads((tmp_path / f"a.{candidate}.json").read_bytes())["images"][0]

    result = read(name)
    (change,) = result["replacements"]
    assert change == dict(
        index=1,
        original="original",
        candidate="corrected",
        confidence=0.1,
        crop=[12, 7, 32, 22],
        seconds=change["seconds"],
        model="secret-alias",
        usage=dict(total_tokens=5),
        finish_reason="stop",
    )
    assert result["seconds"] >= change["seconds"] > 0
    expected = read("baseline")["regions"]
    expected[1]["text"] = "corrected"
    assert result["regions"] == expected
    args = SimpleNamespace(runs=tmp_path, manifest=manifest, baseline="baseline")
    data = report.build_report(args, [case])
    assert data["summary"][name]["all"]["spans"]["replaced"] == 1
    diff = data["paired"][name]["all"]
    assert diff["right_to_wrong"] == diff["wrong_to_right"] == 1
    assert data["seconds"]["vlm-spotting"]["median"] > 0
    body = json.dumps(data) + report.markdown(data)
    for value in ("original", "corrected", "stable", "secret-alias", "source.png"):
        assert value not in body


def test_paired_spotting_lines(tmp_path, server):
    server.answer = '[{"text":"sample","bbox":[100,200,900,800]}]'
    image = Image.new("RGB", (200, 100))
    prediction = runner.recognize(
        None, runner.encode(image), runner.CANDIDATES["vlm-spotting"], "cpu", server.url
    )
    truth = dict(
        sha256=prediction["sha256"],
        pairs=[],
        lines=[dict(text="sample", box=[20, 20, 180, 80], panel=0, role="time")],
    )
    (tmp_path / "truth.json").write_text(json.dumps(truth))
    case = dict(id="a", kind="lines", images=["source.png"], truth="truth.json")
    for name, record in [
        (
            "baseline",
            dict(sha256=prediction["sha256"], size=image.size, seconds=1, device="cpu", regions=[]),
        ),
        ("vlm-spotting", prediction),
    ]:
        (tmp_path / f"a.{name}.json").write_text(
            json.dumps(dict(id="a", candidate=name, images=[record]))
        )
    args = SimpleNamespace(runs=tmp_path, manifest=tmp_path / "cases.json", baseline="baseline")
    data = report.build_report(args, [case])
    metrics = data["summary"]["vlm-spotting"]["all"]["0.5"]
    assert metrics["f1"] == metrics["mean_iou"] == 1
    assert metrics["line_cer"] == metrics["page_cer"] == 0
    assert data["paired"]["vlm-spotting"]["all"]["wins"] == 1
    assert parse_spotting("[12:34] sample", image.size, image.size)[0][0]["polygon"] == []


def test_reread_from_stored_baseline(server, tmp_path, monkeypatch):
    image = Image.new("RGB", (32, 22))
    image.putpixel((12, 7), (25, 30, 35))
    image.save(tmp_path / "source.png")
    case = dict(id="a", kind="spans", images=["source.png"], spans=["original", "corrected"])
    manifest = tmp_path / "cases.json"
    manifest.write_text(json.dumps(dict(cases=[case])))
    monkeypatch.setattr(runner, "engine", lambda args, params, stack: Adapter())
    stored = tmp_path / "stored"

    def run(*extra):
        argv = ["eval", "run", "--device", "cpu", "--model-dir", str(tmp_path)]
        argv += ["--manifest", str(manifest), "--vlm-url", server.url, *extra]
        monkeypatch.setattr(sys, "argv", argv)
        cli.main()

    run("--out", str(stored), "--candidate", "baseline")
    monkeypatch.setattr(runner, "engine", lambda *a: pytest.fail("OCR must not run"))
    name = "vlm-reread-low-10"
    run("--out", str(stored), "--regions-from", str(stored), "--candidate", name)
    base = json.loads((stored / "a.baseline.json").read_bytes())["images"][0]
    result = json.loads((stored / f"a.{name}.json").read_bytes())["images"][0]
    expected = [dict(r) for r in base["regions"]]
    expected[1]["text"] = "corrected"
    assert result["regions"] == expected
    assert result["device"] == base["device"] and result["sha256"] == base["sha256"]
    sent_image(server.calls[0], "OCR:")
    data = report.build_report(
        SimpleNamespace(runs=stored, manifest=manifest, baseline="baseline"), [case]
    )
    assert data["paired"][name]["all"]["wrong_to_right"] == 1

    image.putpixel((0, 0), (1, 2, 3))
    image.save(tmp_path / "source.png")
    with pytest.raises(ValueError, match="other image bytes"):
        run("--out", str(stored), "--regions-from", str(stored), "--candidate", name)


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("Yes, at sunset.</s>", "Yes, at sunset."),
        ("<s>Line<|end|>\n", "Line"),
        ("New<|LOC_14|><|LOC_42|></s>", "New<|LOC_14|><|LOC_42|>"),
    ],
)
def test_control_tokens_are_removed(content, expected):
    assert vlm.answer_text(content) == expected


def test_truncated_spotting_counts_as_failed(server):
    server.answer = "loop<|LOC_1|><|LOC_1|><|LOC_9|><|LOC_9|>\n" * 50
    server.finish = "length"
    result = vlm.spotting(server.url, Image.new("RGB", (100, 50)), "normalized")
    assert result["regions"] == [] and result["spotting"]["parse_failed"]
    assert result["spotting"]["truncated"]
