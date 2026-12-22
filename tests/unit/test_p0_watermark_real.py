from __future__ import annotations

import hashlib
import json
from pathlib import Path

from PIL import Image

from app.capabilities.governance.compliance.watermark import AigcWatermarkService
from app.core.config.settings import Settings
from app.infrastructure.persistence.database import Database


ROOT = Path(__file__).resolve().parents[2]


def _service(tmp_path: Path) -> tuple[AigcWatermarkService, Database, Path]:
    object_dir = tmp_path / "objects"
    object_dir.mkdir(parents=True, exist_ok=True)
    settings = Settings(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "watermark.sqlite",
        object_dir=object_dir,
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        compliance_enabled=True,
        aigc_watermark_enabled=True,
        aigc_watermark_mode="both",
    )
    db = Database(settings.db_path)
    db.init_schema()
    return AigcWatermarkService(db, settings), db, object_dir


def test_visible_watermark_appends_label_to_text_and_persists_provenance(tmp_path: Path) -> None:
    service, db, _ = _service(tmp_path)
    response = {
        "task_id": "task_text_mark",
        "status": "succeeded",
        "result": {"content": "Generated story text.", "artifact_uri": ""},
        "quality_result": {"decision": "pass"},
    }
    watermark = service.apply_to_response(
        tenant_id="tenant_demo",
        task_id="task_text_mark",
        response=response,
        provider="mock",
        model="mock-v1",
    )
    assert watermark is not None
    visible = watermark["visible_watermark"]
    assert visible["applied"] is True
    assert visible["placement"] == "text_footer"
    assert visible["text"] == "AI生成"
    assert response["result"]["content"].endswith("[AI生成]")
    assert "Generated story text." in response["result"]["content"]
    row = db.fetchone(
        "SELECT watermark_json FROM aigc_provenance WHERE task_id = ?", ("task_text_mark",)
    )
    assert row is not None
    stored = json.loads(row["watermark_json"])
    assert stored["visible_watermark"]["applied"] is True


def test_visible_watermark_overlays_local_image_pixels(tmp_path: Path) -> None:
    service, _, object_dir = _service(tmp_path)
    image_path = object_dir / "shot.png"
    Image.new("RGB", (96, 96), (220, 40, 40)).save(image_path)
    before = hashlib.sha256(image_path.read_bytes()).hexdigest()
    response = {
        "task_id": "task_image_mark",
        "status": "succeeded",
        "result": {"content": "", "artifact_uri": "local://shot.png"},
        "quality_result": {"decision": "pass"},
    }
    watermark = service.apply_to_response(
        tenant_id="tenant_demo",
        task_id="task_image_mark",
        response=response,
        provider="mock",
        model="image-model",
    )
    assert watermark is not None
    visible = watermark["visible_watermark"]
    assert visible["applied"] is True
    assert visible["placement"] == "image_bottom_right"
    assert visible["media_type"] == "image"
    assert visible["target"] == str(image_path.resolve())
    after = hashlib.sha256(image_path.read_bytes()).hexdigest()
    assert after != before
    with Image.open(image_path) as marked:
        assert marked.size == (96, 96)
        assert marked.format == "PNG"


def test_visible_watermark_reports_unsupported_remote_artifact(tmp_path: Path) -> None:
    service, _, _ = _service(tmp_path)
    response = {
        "task_id": "task_remote_mark",
        "status": "succeeded",
        "result": {"content": "", "artifact_uri": "https://example.test/remote.png"},
    }
    watermark = service.apply_to_response(
        tenant_id="tenant_demo",
        task_id="task_remote_mark",
        response=response,
        provider="mock",
        model="remote-model",
    )
    assert watermark is not None
    visible = watermark["visible_watermark"]
    assert visible["applied"] is False
    assert visible["reason"].startswith("remote_image_fetch_failed:")

def test_visible_watermark_downloads_remote_image_and_rewrites_artifact_uri(tmp_path: Path) -> None:
    import io
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    buffer = io.BytesIO()
    Image.new("RGB", (80, 80), (20, 140, 220)).save(buffer, format="PNG")
    png_bytes = buffer.getvalue()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            return

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(png_bytes)))
            self.end_headers()
            self.wfile.write(png_bytes)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        service, _, object_dir = _service(tmp_path)
        port = server.server_address[1]
        response = {
            "task_id": "task_remote_image",
            "status": "succeeded",
            "result": {"content": "", "artifact_uri": f"http://127.0.0.1:{port}/image.png"},
            "quality_result": {"decision": "pass"},
        }
        watermark = service.apply_to_response(
            tenant_id="tenant_demo",
            task_id="task_remote_image",
            response=response,
            provider="mock",
            model="image-model",
        )
        visible = watermark["visible_watermark"]
        assert visible["applied"] is True
        assert visible["artifact_uri"].startswith("local://watermarked/")
        assert response["result"]["artifact_uri"] == visible["artifact_uri"]
        marked_path = object_dir / "watermarked" / "task_remote_image.png"
        assert marked_path.is_file()
        with Image.open(marked_path) as marked:
            assert marked.size == (80, 80)
        assert marked_path.read_bytes() != png_bytes
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_visible_watermark_bakes_local_video_frames(tmp_path: Path) -> None:
    import av
    import numpy as np

    service, _, object_dir = _service(tmp_path)
    video_path = object_dir / "clip.mp4"
    with av.open(str(video_path), mode="w") as container:
        stream = container.add_stream("mpeg4", rate=5)
        stream.width = 128
        stream.height = 96
        stream.pix_fmt = "yuv420p"
        base = np.full((96, 128, 3), 240, dtype=np.uint8)
        for _ in range(3):
            frame = av.VideoFrame.from_ndarray(base, format="rgb24")
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    before = hashlib.sha256(video_path.read_bytes()).hexdigest()
    response = {
        "task_id": "task_video_mark",
        "status": "succeeded",
        "result": {"content": "", "artifact_uri": "local://clip.mp4"},
        "quality_result": {"decision": "pass"},
    }
    watermark = service.apply_to_response(
        tenant_id="tenant_demo",
        task_id="task_video_mark",
        response=response,
        provider="mock",
        model="video-model",
    )
    assert watermark is not None
    visible = watermark["visible_watermark"]
    assert visible["applied"] is True, visible
    assert visible["media_type"] == "video"
    assert visible["placement"] == "video_bottom_right"
    assert hashlib.sha256(video_path.read_bytes()).hexdigest() != before
    with av.open(str(video_path), mode="r") as container:
        frames = list(container.decode(video=0))
        assert len(frames) == 3
        assert frames[0].width == 128 and frames[0].height == 96
