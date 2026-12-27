"""The local vision model reads a document page: whole, or block by block.

``page`` sends the page with the model's text prompt. ``blocks`` crops the true
blocks of a synthetic page and sends each with the prompt for its kind, in
reading order, in place of the blocks a layout model would find. On a page of rare
characters every line is a block, so there ``blocks`` reads line by line.
"""

import ocr_screenshot_vlm as vlm
from ocr_document_tables import TABLE_MARK

PROMPTS = {"text": "OCR:", "table": "Table Recognition:"}
MARGIN = 8
# The published pipeline's limit. The server itself shrinks an image to the size the
# model accepts, 1280 tokens of 28 x 28 pixels.
MAX_TOKENS = 4096


def lines(answer):
    """The text of an answer: its lines, where tab stops and table marks also end one."""
    return [text for text in TABLE_MARK.sub("\n", answer).splitlines() if text.strip()]


def read(url, image, blocks):
    if blocks is None:
        crops = [("text", image)]
    else:
        crops = []
        for block in blocks:
            left, top, right, bottom = block["box"]
            box = (
                max(0, left - MARGIN),
                max(0, top - MARGIN),
                min(image.width, right + MARGIN),
                min(image.height, bottom + MARGIN),
            )
            crops.append((block["kind"], image.crop(box)))
    answers, regions = [], []
    for kind, crop in crops:
        text, details = vlm.request(url, crop, PROMPTS[kind], max_tokens=MAX_TOKENS)
        # As in spotting, an answer that ran into the limit is a repetition loop: it has no text.
        truncated = details["finish_reason"] == "length"
        answers.append(dict(details, kind=kind, answer=text, truncated=truncated))
        if not truncated:
            regions += [dict(text=line, polygon=[], confidence=None) for line in lines(text)]
    return dict(regions=regions, answers=answers)
