"""Fal.ai failures, reuse of finished renders, prompts for models that ignore negatives."""
import io
import urllib.error

import fal_client
import httpx
import pytest
from PIL import Image

from pipeline import visual
from pipeline.config import load_pipeline_config
from pipeline.visual import FakeRenderer, FalRenderer, RenderError, render_backgrounds

from .conftest import ROOT, png_bytes

PLAN = {"concepts": [{"concept_id": "C1", "route": "cinematic_scene", "seed": 7, "style_block": "dark arena",
                      "negative_prompt": "text, letters, numbers, jersey numbers, logos, watermark, face",
                      "compositions": {"1x1": "tight", "4x5": "wide", "9x16": "tall"},
                      "typography": {"text_color": "#FFFFFF", "accent_color": "#F58426", "placement": "bottom"}}]}


@pytest.fixture
def pcfg():
    return load_pipeline_config(ROOT / "config" / "pipeline.yaml")


def fal_result(*args, **kwargs):
    return {"images": [{"url": "https://fal.media/x.png"}]}


def test_connection_error_to_fal_is_a_transient_render_error(monkeypatch):
    def down(*args, **kwargs):
        raise httpx.ConnectError("no route to host")
    monkeypatch.setattr(fal_client, "subscribe", down)
    with pytest.raises(RenderError) as exc:
        FalRenderer().render("m", "p", None, (64, 64), 1)
    assert exc.value.transient


def test_failed_image_download_is_tried_again_without_a_new_render(monkeypatch):
    renders, downloads = [], []
    monkeypatch.setattr(fal_client, "subscribe", lambda *a, **k: renders.append(1) or fal_result())
    monkeypatch.setattr(visual, "_pause", lambda seconds: None)

    def flaky(url, timeout):
        downloads.append(url)
        if len(downloads) == 1:
            raise urllib.error.URLError("connection reset")
        return io.BytesIO(png_bytes())
    monkeypatch.setattr(visual.urllib.request, "urlopen", flaky)
    data, _ = FalRenderer().render("m", "p", None, (64, 64), 1)
    assert data == png_bytes() and len(downloads) == 2 and len(renders) == 1


def test_download_that_keeps_failing_is_a_transient_render_error(monkeypatch):
    monkeypatch.setattr(fal_client, "subscribe", fal_result)
    monkeypatch.setattr(visual, "_pause", lambda seconds: None)

    def down(url, timeout):
        raise urllib.error.URLError("connection reset")
    monkeypatch.setattr(visual.urllib.request, "urlopen", down)
    with pytest.raises(RenderError) as exc:
        FalRenderer().render("m", "p", None, (64, 64), 1)
    assert exc.value.transient


def test_finished_renders_are_reused_after_a_failure(pcfg, blobs, monkeypatch):
    monkeypatch.setattr(visual, "_pause", lambda seconds: None)

    class DiesOnThirdImage(FakeRenderer):
        def render(self, model_id, prompt, negative_prompt, size, seed):
            if len(self.calls) >= 2:
                raise RenderError("outage", transient=True)
            return super().render(model_id, prompt, negative_prompt, size, seed)

    with pytest.raises(RenderError):
        render_backgrounds(PLAN, pcfg, DiesOnThirdImage(), blobs, "runs/r/c0")
    second = FakeRenderer()
    out = render_backgrounds(PLAN, pcfg, second, blobs, "runs/r/c0")
    assert [c["size"] for c in second.calls] == [(1088, 1936)]        # only the missing image
    assert [b["format"] for b in out] == ["1x1", "4x5", "9x16"]
    assert all(b["fal_request_id"] and b["model_id"] for b in out)    # provenance survives the reuse


def test_exclusions_never_reach_a_model_without_negative_prompts(pcfg, blobs):
    r = FakeRenderer()
    out = render_backgrounds(PLAN, pcfg, r, blobs, "runs/r/c0")
    for call in r.calls:
        for word in ("text", "jersey", "number", "logo", "watermark", "face"):
            assert word not in call["prompt"].lower()
        assert "dark arena" in call["prompt"]
    assert out[0]["negative_prompt"].startswith("text")               # still recorded
    assert Image.open(blobs._full(out[0]["storage_path"])).size == (1080, 1080)
