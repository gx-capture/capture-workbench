"""The published document pipeline of the vision model, step by step as PaddleOCR runs it.

Its layout model finds the blocks, their kinds and their order; each block goes to
the vision model; PaddleOCR joins and trims the answers. Only the client of the
model server is replaced: the evaluation's own one accepts loopback addresses only
and keeps the raw answers. A block whose answer ran into the limit has no text, as
in ``ocr_document_vlm``.
"""

import numpy as np
import ocr_screenshot_vlm as vlm
from ocr_document_vlm import MAX_TOKENS, PROMPTS, lines
from PIL import Image

PIPELINE = "PaddleOCR-VL-1.8"


def answer_text(answer):
    return "" if answer["truncated"] else answer["answer"]


class Recognizer:
    """Stands in for the pipeline's recognizer: one request per block image."""

    def __init__(self, url):
        self.url, self.answers = url, []

    def predict(self, blocks, **_):
        for block in blocks:
            # The pipeline holds images as BGR arrays.
            image = Image.fromarray(np.ascontiguousarray(block["image"][:, :, ::-1]))
            text, details = vlm.request(self.url, image, block["query"], max_tokens=MAX_TOKENS)
            kind = "table" if block["query"] == PROMPTS["table"] else "text"
            truncated = details["finish_reason"] == "length"
            self.answers.append(dict(details, kind=kind, answer=text, truncated=truncated))
            yield dict(result=answer_text(self.answers[-1]))

    def close(self):
        pass


def published_pipeline(layout_dir, recognizer):
    """The pipeline class with its published settings.

    PaddleOCR's own entry point asks for packages that only its exports to Word or
    Excel and its own model clients use; the OCR environment does not carry them.
    """
    from paddlex.inference import load_pipeline_config
    from paddlex.inference.pipelines.paddleocr_vl.pipeline import _PaddleOCRVLPipeline

    class Pipeline(_PaddleOCRVLPipeline):
        def create_model(self, config, **kwargs):
            if config["module_name"] == "vl_recognition":
                return recognizer
            return super().create_model(config, **kwargs)

    config = load_pipeline_config(PIPELINE)
    config["SubModules"]["LayoutDetection"]["model_dir"] = str(layout_dir)
    return Pipeline(config, engine="onnxruntime", device="cpu")


class PipelineReader:
    """Reads whole pages; the layout model runs on the CPU, beside the model server."""

    def __init__(self, layout_dir, url):
        self.recognizer = Recognizer(url)
        self.pipeline = published_pipeline(layout_dir, self.recognizer)

    def read(self, image):
        self.recognizer.answers = answers = []
        page = np.asarray(image.convert("RGB"))[:, :, ::-1]
        (result,) = self.pipeline.predict(page, use_queues=False)
        tables = iter([answer_text(a) for a in answers if a["kind"] == "table"])
        regions, kinds = [], []
        for block in result["parsing_res_list"]:
            kinds.append(block.label)
            # The pipeline turns a table into HTML; the raw answer has the same cells.
            text = next(tables, "") if block.label == "table" else block.content
            left, top, right, bottom = map(int, block.bbox)
            polygon = [(left, top), (right, top), (right, bottom), (left, bottom)]
            regions += [dict(text=line, polygon=polygon, confidence=None) for line in lines(text)]
        return dict(regions=regions, answers=answers, blocks=kinds)
