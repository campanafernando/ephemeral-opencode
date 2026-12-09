from __future__ import annotations

from llm import LLMResult
from media import MediaRef
from vision import VisionDescriber


class FakeVisionLLM:
    def __init__(self, text="uma imagem vermelha", error=None):
        self.text = text
        self.error = error
        self.calls = []

    def chat(self, messages):
        self.calls.append(messages)
        if self.error:
            raise self.error
        return LLMResult(text=self.text)


def image_ref(mime="image/png"):
    return MediaRef(kind="photo", file_id="f", mime=mime, size=10)


def test_describe_file_sends_image_url(tmp_path):
    path = tmp_path / "x.png"
    path.write_bytes(b"image-bytes")
    llm = FakeVisionLLM("um quadrado vermelho")
    describer = VisionDescriber(llm, model="gemini-4-argon")
    assert describer.describe_file(path, image_ref()) == "um quadrado vermelho"
    content = llm.calls[0][0]["content"]
    assert content[0]["type"] == "text"
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert "gemini-4-argon" == describer.model
    assert "x.png" not in repr(describer)


def test_describe_file_ignores_non_image_and_bad_input(tmp_path):
    llm = FakeVisionLLM()
    describer = VisionDescriber(llm)
    path = tmp_path / "x.bin"
    path.write_bytes(b"x")
    assert describer.describe_file(path, image_ref("application/pdf")) == ""
    assert describer.describe_file(None, image_ref()) == ""
    assert describer.describe_file(tmp_path / "missing.png", image_ref()) == ""
    assert llm.calls == []


def test_describe_file_respects_size_and_errors(tmp_path):
    path = tmp_path / "big.png"
    path.write_bytes(b"x" * 2048)
    assert VisionDescriber(FakeVisionLLM(), max_bytes=1024).describe_file(path, image_ref()) == ""

    small = tmp_path / "ok.png"
    small.write_bytes(b"x")
    assert VisionDescriber(FakeVisionLLM(error=RuntimeError("boom"))).describe_file(small, image_ref()) == ""


def test_description_is_capped(tmp_path):
    path = tmp_path / "x.png"
    path.write_bytes(b"x")
    assert len(VisionDescriber(FakeVisionLLM("a" * 5000)).describe_file(path, image_ref())) == 1200
