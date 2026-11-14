"""Sequential reference-guided views, preserving the original archive on failure."""

import copy
import time

from app.repositories.storage import atomic_write, prepare_image, save_archive, sha
from .validation import evaluate_image

ANGLES = {
    "rear": "Orbit the camera 180 degrees from the reference to show the opposite exterior side at an elevated three-quarter angle.",
    "left": "Orbit the camera 90 degrees to the left of the reference view, keeping a similar elevation and distance.",
    "aerial": "Show a vertical bird’s-eye view looking straight DOWN at the stadium from directly above its centre. The roof and field are seen in plan view; the horizon and sky are outside the frame.",
}


def angle_design(original, angle, reference):
    design = copy.deepcopy(original)
    # A short edit instruction avoids repeating the source composition and competing
    # with the requested camera move. The image itself supplies the architecture.
    prompt = (
        ANGLES[angle]
        + " Reconstruct the stadium from this NEW camera position, using the supplied image as the architectural reference. "
        "The image framing, visible faces and perspective must change substantially. "
        "Preserve the same building design, roof, materials, colours and lighting. "
        "Do not merely retouch the reference or reuse its camera angle. "
        "Keep entrances at their original positions on the building even if hidden. "
        "Show one complete stadium in one image, with realistic perspective and structure. "
        + ("Maintain nighttime stadium illumination and exposure." if original.get("view") == "night" else "Maintain daylight illumination.")
    )
    offsets = {"rear": 1009, "left": 2017, "aerial": 3011}
    design["variation"]["seed"] = (original["variation"]["seed"] + offsets[angle]) % (2**32)
    design.update(prompt=prompt, flux_prompt=prompt, reference=reference, angle=angle)
    return design


def generate_angles(worker, job_id, payload, full, thumb):
    root = worker.settings.data_dir
    folder = root / "archive" / job_id
    reference = {
        "path": str((folder / "image.png").resolve()),
        "source": job_id,
        "license": "Internally generated stadium reference",
        "sha256": sha(full),
    }
    payload["gallery"] = []
    for angle in ANGLES:
        started = time.monotonic()
        entry = {"angle": angle, "status": "generating"}
        payload["gallery"].append(entry)
        worker.db.update_job(job_id, "generating", payload)
        try:
            design = angle_design(payload["design"], angle, reference)
            result = worker.provider.generate(design)
            image, _, info = prepare_image(result.image)
            # Retain even failed candidates for staff review.
            atomic_write(folder / "views" / f"{angle}.png", image)
            original_hash = payload["image"].get("dhash")
            candidate_hash = info.get("dhash")
            if original_hash and candidate_hash and (int(original_hash, 16) ^ int(candidate_hash, 16)).bit_count() <= 4:
                entry["error_code"] = "unchanged_view"
                raise ValueError("Reference composition was not changed sufficiently")
            remaining = worker.settings.timeout - (time.monotonic() - started)
            if remaining <= 0:
                raise TimeoutError("Angle generation exceeded its budget")
            evaluation = evaluate_image(
                worker.evaluator,
                image,
                design,
                worker.settings.validation_threshold,
                timeout=remaining,
            )
            entry.update(
                image=info,
                generation=result.metadata,
                validation=evaluation,
                prompt=design["flux_prompt"],
                reference_sha256=reference["sha256"],
            )
            if evaluation["status"] == "failed":
                raise ValueError("Angle did not pass visual evaluation")
            entry["status"] = "completed"
        except Exception:
            entry.update(
                status="failed",
                error="This angle could not be completed. The original stadium is saved.",
            )
        entry["duration_seconds"] = round(time.monotonic() - started, 3)
        save_archive(root, job_id, payload, full, thumb)
    worker.db.update_job(job_id, "saving", payload)
