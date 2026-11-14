import json
from pathlib import Path

from app.domain.design import build_design
from app.services.angles import angle_design, generate_angles
from app.services.worker import Worker
from app.core.config import Settings
from app.repositories.storage import prepare_image, save_archive, verify_archive
from test_backend import ANSWERS
from test_quality_worker import Database, Provider


def test_angle_removes_old_camera_and_keeps_night_and_signature():
    original = build_design(ANSWERS, 42, view="night")
    result = angle_design(original, "rear", {"path": "reference.png"})
    assert "180 degrees" in result["flux_prompt"]
    assert "CAMERA AND VISIBILITY:" not in result["flux_prompt"]
    assert result["signature"] == original["signature"]
    assert "nighttime stadium illumination" in result["flux_prompt"]
    assert result["variation"]["seed"] != original["variation"]["seed"]
    assert "reference" not in original


def test_gallery_keeps_original_and_successful_angles_after_failure(tmp_path):
    class PartialProvider(Provider):
        def generate(self, design):
            if design.get("angle") == "left":
                raise RuntimeError("simulated inference failure")
            return super().generate(design)

    provider = PartialProvider()
    design = build_design(ANSWERS, 42)
    full, thumb, info = prepare_image(provider.generate(design).image)
    payload = {"archive_reference": "gallery", "design": design, "image": info}
    save_archive(tmp_path, "gallery", payload, full, thumb)
    worker = Worker(Database(), Settings(data_dir=tmp_path), provider)
    generate_angles(worker, "gallery", payload, full, thumb)
    archived = verify_archive(tmp_path, "gallery")
    assert [v["status"] for v in archived["gallery"]] == [
        "completed",
        "failed",
        "completed",
    ]
    assert (tmp_path / "archive/gallery/image.png").read_bytes() == full
    references = [d["reference"]["path"] for d in provider.designs if "reference" in d]
    assert len(set(references)) == 1
    assert all(
        v["validation"]["status"] == "unavailable"
        for v in archived["gallery"]
        if v["status"] == "completed"
    )


def test_worker_creates_four_views_with_one_shared_reference(tmp_path):
    provider = Provider()
    db = Database()
    payload = {
        "archive_reference": "four-views", "provider": provider.name,
        "model": provider.model, "answers": ANSWERS,
        "design": build_design(ANSWERS, 42, view="night"),
        "attempts": [], "multiple_views": True,
    }
    Worker(db, Settings(provider="local", data_dir=tmp_path, min_free_disk_mb=0), provider).process(
        {"id": "four-views", "payload": json.dumps(payload)}
    )
    assert db.updates[-1][1] == "completed"
    assert len(provider.designs) == 4
    archived = verify_archive(tmp_path, "four-views")
    assert len(archived["gallery"]) == 3
    assert all(v["status"] == "completed" for v in archived["gallery"])
    assert all(d["view"] == "night" for d in provider.designs)
