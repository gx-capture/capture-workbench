"""Local vision-language inference for the screenshot evaluation only."""

import base64
import io
import ipaddress
import json
import math
import random
import re
import time
from http.client import HTTPConnection
from urllib.parse import urlsplit

from ocr_screenshot_geometry import bounds
from ocr_screenshot_spotting import parse_spotting
from PIL import Image

DEFAULT_URL = "http://127.0.0.1:8118/v1/chat/completions"


def endpoint(url):
    parts = urlsplit(url)
    host = parts.hostname
    if host == "localhost":
        host = "127.0.0.1"
    if (
        parts.scheme != "http"
        or not host
        or "%" in host
        or parts.username is not None
        or parts.fragment
        or not ipaddress.ip_address(host).is_loopback
    ):
        raise ValueError("Expected a loopback HTTP URL")
    return host, parts.port, (parts.path or "/") + ("?" + parts.query if parts.query else "")


# With special tokens shown (needed for location tokens), the end of sequence and other
# control tokens appear in the text. Location tokens stay for the spotting parser.
CONTROL_TOKEN = re.compile(r"^\s*<s>|</s>\s*$|<\|(?!LOC_)[^|>]*\|>")


def answer_text(content):
    return CONTROL_TOKEN.sub("", content).strip()


def request(url, image, prompt, timeout=120, max_tokens=None):
    # Direct connection: never inherit a proxy or follow a redirect with screenshot data.
    host, port, path = endpoint(url)
    stream = io.BytesIO()
    image.save(stream, "PNG")
    data = base64.b64encode(stream.getvalue()).decode("ascii")
    content = [
        dict(type="image_url", image_url=dict(url="data:image/png;base64," + data)),
        dict(type="text", text=prompt),
    ]
    body = dict(messages=[dict(role="user", content=content)], temperature=0)
    if max_tokens is not None:
        body["max_tokens"] = max_tokens
    body = json.dumps(body)
    connection = HTTPConnection(host, port, timeout=timeout)
    start = time.perf_counter()
    try:
        connection.request("POST", path, body, {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f"Local inference HTTP status {response.status}")
        result = json.load(response)
    finally:
        connection.close()
    choice = result["choices"][0]
    return answer_text(choice["message"]["content"]), dict(
        seconds=time.perf_counter() - start,
        model=result.get("model"),
        usage=result.get("usage"),
        finish_reason=choice.get("finish_reason"),
    )


def selected(regions, params):
    count = math.ceil(len(regions) * params["percent"] / 100)
    indices = range(len(regions))
    if "seed" in params:
        return random.Random(params["seed"]).sample(indices, count)

    def confidence(i):
        score = regions[i]["confidence"]
        return math.inf if score is None else score

    return sorted(indices, key=confidence)[:count]


def reread(url, image, regions, params):
    replacements = []
    margin = params["margin"]
    for i in selected(regions, params):
        region = regions[i]
        x, y, right, bottom = bounds(region["polygon"])
        crop = (
            max(0, math.floor(x) - margin),
            max(0, math.floor(y) - margin),
            min(image.width, math.ceil(right) + margin),
            min(image.height, math.ceil(bottom) + margin),
        )
        text, details = request(url, image.crop(crop), "OCR:")
        replacements.append(
            dict(
                details,
                index=i,
                crop=crop,
                original=region["text"],
                candidate=text,
                confidence=region["confidence"],
            )
        )
        region["text"] = text
    return replacements


def spotting(url, image, space):
    sent = (
        image.resize((image.width * 2, image.height * 2), Image.Resampling.LANCZOS)
        if max(image.size) < 1500
        else image
    )
    answer, details = request(url, sent, "Spotting:")
    regions, failed = parse_spotting(answer, image.size, sent.size, space)
    # An answer cut at the length limit is a repetition loop in practice: count the page as failed.
    truncated = details.get("finish_reason") == "length"
    if truncated:
        regions, failed = [], True
    return dict(
        regions=regions,
        spotting=dict(
            details,
            sent_size=sent.size,
            answer=answer,
            parse_failed=failed,
            truncated=truncated,
            unboxed=sum(not r["polygon"] for r in regions),
        ),
    )
