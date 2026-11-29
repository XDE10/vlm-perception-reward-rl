"""Pinned public sources for evaluation: download, verify against the committed ledger, read wrapper rows.

Expected sizes and SHA256 come from ``configs/public_sources_ledger.json`` (with fallback to a legacy
``migration_manifest.json`` when present in a custom directory), so downloads and reused local files are
verified against committed digests. Public files never go into a private data pack or a results branch.
"""
import hashlib
import io
import json
import os
import time
import urllib.request
from pathlib import Path

REVISIONS = {
    "geometry3k": "fd21e533e1e50d0662a2bf7b223e60511bd5f8b7",
    "intergps": "99e6b5293c7bb4a5eaf2a370e6b213c79ab33ebb",
    "mathvista": "2b6ad69445fbb5695c9b165475e8decdbeb97747",
}
BASES = {
    "geometry3k": f"https://huggingface.co/datasets/hiyouga/geometry3k/resolve/{REVISIONS['geometry3k']}/",
    "intergps": f"https://raw.githubusercontent.com/lupantech/InterGPS/{REVISIONS['intergps']}/",
    "mathvista": f"https://huggingface.co/datasets/AI4Math/MathVista/resolve/{REVISIONS['mathvista']}/",
}
WRAPPER = {split: "geometry3k/data/%s-00000-of-00001.parquet" % split for split in ("train", "validation", "test")}
LEDGER_PREFIX = "data/project3_sources/"
LEDGER_RELPATH = Path("configs/public_sources_ledger.json")


def sha256_file(path):
    digest = hashlib.sha256()
    with open(str(path), "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def ledger(repo_root):
    """{relative source name: {"bytes", "sha256"}} for pinned public sources in configs/public_sources_ledger.json."""
    root = Path(repo_root)
    pinned_path = root / LEDGER_RELPATH
    if pinned_path.is_file():
        data = json.loads(pinned_path.read_text(encoding="utf-8"))
        return {k: {"bytes": int(v["bytes"]), "sha256": str(v["sha256"])} for k, v in data["files"].items()}
    legacy_path = root / "migration_manifest.json"
    manifest = json.loads(legacy_path.read_text(encoding="utf-8"))
    return {f["path"][len(LEDGER_PREFIX):]: {"bytes": f["bytes"], "sha256": f["sha256"]} for f in manifest["files"]
            if f["path"].startswith(LEDGER_PREFIX) and "/range_cache/" not in f["path"]}


def url(name):
    source, rest = name.split("/", 1)
    return BASES[source] + rest


def check_file(path, expected):
    path = Path(path)
    if not path.is_file():
        return "missing"
    if path.stat().st_size != expected["bytes"]:
        return "size %d, expected %d" % (path.stat().st_size, expected["bytes"])
    if sha256_file(path) != expected["sha256"]:
        return "SHA256 differs from the ledger"
    return None


def fetch(name, dest_root, expected, tries=4, timeout=300, opener=None):
    """Download one pinned file into dest_root/name unless a verified copy is there. Returns a report dict."""
    target = Path(dest_root) / name
    started = time.time()
    if check_file(target, expected) is None:
        return {"name": name, "ok": True, "reused": True, "bytes": expected["bytes"], "seconds": 0.0}
    target.parent.mkdir(parents=True, exist_ok=True)
    errors = []
    for attempt in range(1, tries + 1):
        part = target.with_name(target.name + ".part")
        try:
            request = urllib.request.Request(url(name), headers={"User-Agent": "p3-public-sources/1"})
            with (opener or urllib.request.urlopen)(request, timeout=timeout) as response, open(str(part), "wb") as out:
                while True:
                    block = response.read(1 << 20)
                    if not block:
                        break
                    out.write(block)
            problem = check_file(part, expected)
            if problem is None:
                os.replace(str(part), str(target))
                return {"name": name, "ok": True, "reused": False, "bytes": expected["bytes"], "attempts": attempt,
                        "seconds": round(time.time() - started, 1)}
            errors.append(problem)
        except Exception as exc:  # network errors are retried and reported, never raised
            errors.append("%s: %s" % (type(exc).__name__, str(exc)[:200]))
        part.unlink(missing_ok=True)
        if attempt < tries:
            time.sleep(min(60, 5 * attempt))
    return {"name": name, "ok": False, "errors": errors, "seconds": round(time.time() - started, 1)}


def to_opaque_white_rgb(image):
    """Composite RGBA/LA/transparent-palette PIL images onto an opaque white RGB canvas."""
    from PIL import Image

    if image.mode == "RGB":
        return image
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.getchannel("A"))
        return bg
    return image.convert("RGB")


def image_pixel_sha256(image):
    """Opaque-white visible RGB pixel identity of a PIL image."""
    rgb = to_opaque_white_rgb(image)
    return hashlib.sha256(str(rgb.size).encode() + b"\0" + rgb.tobytes()).hexdigest()


def read_wrapper(path, with_images=False):
    """Rows of a pinned Geometry3K wrapper parquet in file order: problem, answer, pixel (and the PIL image)."""
    import pyarrow.parquet as pq
    from PIL import Image

    rows = []
    for row in pq.read_table(str(path), columns=["images", "problem", "answer"]).to_pylist():
        image = to_opaque_white_rgb(Image.open(io.BytesIO(row["images"][0]["bytes"])))
        item = {"problem": row["problem"], "answer": row["answer"], "pixel": image_pixel_sha256(image)}
        if with_images:
            item["image"] = image
        rows.append(item)
    return rows


__all__ = ["BASES", "LEDGER_RELPATH", "REVISIONS", "WRAPPER", "check_file", "fetch", "image_pixel_sha256", "ledger",
           "read_wrapper", "sha256_file", "to_opaque_white_rgb", "url"]
