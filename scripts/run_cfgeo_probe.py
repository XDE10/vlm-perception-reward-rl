#!/usr/bin/env python3
"""Portable, zero-hardcoding CF-Geo & visual-dependence evaluation probe.

Evaluates any Qwen2.5-VL checkpoint (alias, Hugging Face repo ID, or local directory)
under the unified Shuffle-R1 greedy prompt protocol across up to 6 conditions:
  - cf_original (158), cf_k1 (158), cf_k2 (158)       [CF-Geo counterfactual suite]
  - test_original (601), test_blind (601), test_swap (601)  [Geometry3K visual dependence]

Public Geometry3K parquet files are downloaded automatically from Hugging Face Hub
(``hiyouga/geometry3k``) into ``--sources`` when not already cached locally.
Set ``HF_ENDPOINT`` if using a Hugging Face mirror.
"""
from __future__ import annotations

import argparse
import gc
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.evaluation.public_sources import (
    REVISIONS,
    check_file,
    ledger,
    sha256_file,
    to_opaque_white_rgb,
)

MODEL_ALIASES = {
    "base_3b": ("Qwen/Qwen2.5-VL-3B-Instruct", "66285546d2b821cf421d4f5eb2576359d3770cd3"),
    "official_shuffle_3b": ("XenoZLH/Shuffle-R1-Qwen-3B", "1ce00fe544ce3b23e686b58094c8f3132700ecdf"),
}

SHUFFLE_SYSTEM_PROMPT = (
    "You FIRST think about the reasoning process as an internal monologue and then provide the final answer.\n"
    " The reasoning process MUST BE enclosed within <think> </think> tags. The final answer MUST BE put in \\boxed{}."
)

ALL_CONDITIONS = ("cf_original", "cf_k1", "cf_k2", "test_original", "test_blind", "test_swap")
RUN_META_SCHEMA = "cfgeo-probe-run-meta-v1"
PROBE_IMPL_VERSION = "cfgeo-probe-v3-pinned-reference-exclusions"
TEST_CONDITIONS = ("test_original", "test_blind", "test_swap")
LOCAL_MODEL_PATTERNS = (
    "*.safetensors",
    "*.bin",
    "*.pt",
    "*.json",
    "*.jinja",
    "tokenizer.model",
    "*.tiktoken",
    "merges.txt",
    "vocab.*",
)


def _default_sources_dir() -> Path:
    env_dir = os.environ.get("VLM_GEO_DATA_DIR")
    base = Path(env_dir) if env_dir else (ROOT / "data")
    return base / "project3_sources"


def _default_output_dir() -> Path:
    env_dir = os.environ.get("VLM_GEO_OUTPUT_DIR")
    base = Path(env_dir) if env_dir else (ROOT / "outputs")
    return base / "cfgeo_probe"


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, target)


def local_model_fingerprint(model_dir: Path) -> dict:
    model_dir = model_dir.resolve()
    files: dict[str, dict] = {}
    matched = set()
    for pattern in LOCAL_MODEL_PATTERNS:
        for path in model_dir.rglob(pattern):
            if not path.is_file():
                continue
            rel_parts = path.relative_to(model_dir).parts
            if any(part in (".git", "__pycache__") for part in rel_parts):
                continue
            matched.add(path)
    for path in sorted(matched, key=lambda p: p.relative_to(model_dir).as_posix()):
        rel = path.relative_to(model_dir).as_posix()
        files[rel] = {"bytes": path.stat().st_size, "sha256": sha256_file(path)}
    if not files:
        raise ValueError(f"Local model directory contains no recognized model/config files: {model_dir}")
    digest = _sha256_text(json.dumps(files, sort_keys=True, separators=(",", ":")))
    return {"kind": "local", "snapshot_sha256": digest, "files": files}


_HEX40_RE = re.compile(r"^[0-9a-fA-F]{40}$")


def resolve_remote_commit(repo_id: str, revision: str | None) -> str:
    """Resolve a remote HF repo revision (branch/tag/None) to a concrete 40-char commit SHA before caching/loading."""
    if revision and _HEX40_RE.fullmatch(revision):
        return revision
    from huggingface_hub import HfApi

    info = HfApi().model_info(repo_id=repo_id, revision=revision)
    sha = getattr(info, "sha", None)
    if not sha or not _HEX40_RE.fullmatch(str(sha)):
        raise RuntimeError(f"Could not resolve concrete commit SHA for {repo_id!r} (revision={revision!r}): got {sha!r}")
    return str(sha)


def build_model_identity(model_ref: str, revision: str | None) -> tuple[dict, str | None]:
    path = Path(model_ref)
    if path.exists():
        if not path.is_dir():
            raise ValueError(f"Local --model path must be a directory: {model_ref}")
        return local_model_fingerprint(path), None
    resolved_rev = resolve_remote_commit(model_ref, revision)
    return {
        "kind": "remote",
        "repo_id": model_ref,
        "requested_revision": revision,
        "resolved_revision": resolved_rev,
    }, resolved_rev


def extract_last_boxed(text: str) -> str | None:
    idx = text.rfind("\\boxed{")
    if idx < 0:
        return None
    i = idx + len("\\boxed{")
    depth = 1
    out = []
    while i < len(text) and depth > 0:
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                break
        out.append(ch)
        i += 1
    return "".join(out).strip() if depth == 0 else None


def build_message(problem: str, with_image: bool) -> list[dict]:
    clean = re.sub(r"<image>\s*", "", problem).strip()
    user_content = (
        [{"type": "image"}, {"type": "text", "text": clean}]
        if with_image
        else [{"type": "text", "text": clean}]
    )
    return [
        {"role": "system", "content": SHUFFLE_SYSTEM_PROMPT},
        {"role": "user", "content": user_content},
    ]


def ensure_geometry3k(sources_dir: Path, repo_root: Path = ROOT) -> dict[str, str]:
    pins = ledger(repo_root)
    rel_names = [
        "geometry3k/data/validation-00000-of-00001.parquet",
        "geometry3k/data/test-00000-of-00001.parquet",
    ]
    data_dir = sources_dir / "geometry3k" / "data"
    missing = [rel for rel in rel_names if not (sources_dir / rel).is_file()]
    if missing:
        from huggingface_hub import hf_hub_download

        data_dir.mkdir(parents=True, exist_ok=True)
        pinned_rev = REVISIONS["geometry3k"]
        for rel in missing:
            filename = rel[len("geometry3k/") :]
            print(f"[probe] Downloading hiyouga/geometry3k@{pinned_rev} {filename}...", flush=True)
            hf_hub_download(
                repo_id="hiyouga/geometry3k",
                repo_type="dataset",
                revision=pinned_rev,
                filename=filename,
                local_dir=str(sources_dir / "geometry3k"),
            )
    digests = {}
    for rel in rel_names:
        target = sources_dir / rel
        expected = pins.get(rel)
        if expected is not None:
            problem = check_file(target, expected)
            if problem is not None:
                raise ValueError(f"Pinned source verification failed for {rel}: {problem}")
            digests[rel] = expected["sha256"]
        else:
            digests[rel] = sha256_file(target)
    return digests


def resolve_model_spec(model_arg: str, revision: str | None) -> tuple[str, str | None]:
    if model_arg in MODEL_ALIASES:
        repo, pinned = MODEL_ALIASES[model_arg]
        return repo, revision or pinned
    return model_arg, revision


def load_vlm(model_ref: str, revision: str | None, min_pixels: int, max_pixels: int):
    import torch
    from transformers import AutoProcessor, Qwen2_5_VLForConditionalGeneration

    local = Path(model_ref).exists()
    kwargs = {"local_files_only": True} if local else ({"revision": revision} if revision else {})
    processor = AutoProcessor.from_pretrained(model_ref, min_pixels=min_pixels, max_pixels=max_pixels, **kwargs)
    processor.tokenizer.padding_side = "left"
    if processor.tokenizer.pad_token_id is None:
        processor.tokenizer.pad_token_id = processor.tokenizer.eos_token_id
    model = Qwen2_5_VLForConditionalGeneration.from_pretrained(
        model_ref,
        torch_dtype=torch.bfloat16,
        attn_implementation="sdpa",
        device_map="auto",
        **kwargs,
    )
    model.eval()
    return model, processor


def score_prediction(extracted: str | None, item: dict, condition: str, verifier) -> dict:
    from src.evaluation.cfgeo import references as cf_references
    from src.evaluation.generate_v3 import verify_answers

    if condition in ("cf_k1", "cf_k2"):
        ref = cf_references(item["cf"], condition[3:])
    else:
        ref = {"answer": item["answer"], "answer_set": item.get("answer_set")}
    verdict = verify_answers([extracted], [ref], verifier)[0]
    infra = bool(verdict.get("infra_error"))
    correct = None if infra else bool(verdict.get("correct"))
    out = {"correct": correct, "infra_error": infra, "status": verdict.get("status")}
    if condition == "cf_k2":
        from src.rewards.answer import VerifierPoolError

        try:
            v_old = verify_answers([extracted], [{"answer": item["answer"]}], verifier)[0]
        except VerifierPoolError as exc:
            v_old = {"correct": None, "infra_error": True, "status": "verifier_crashed", "error": str(exc)[:120]}
        old_infra = bool(v_old.get("infra_error"))
        out["old_infra_error"] = old_infra
        if infra or old_infra:
            out["old_answer_only"] = None
            out["matches_old"] = None if old_infra else bool(v_old.get("correct"))
            if old_infra:
                out["old_status"] = v_old.get("status")
        else:
            matches_old = bool(v_old.get("correct"))
            out["old_answer_only"] = bool(matches_old and not correct)
            out["matches_old"] = matches_old
    return out


def run_condition(
    model,
    processor,
    items,
    condition,
    swap_map,
    verifier,
    batch_size: int,
    max_new_tokens: int,
    swap_pool: dict | None = None,
):
    import torch
    from src.evaluation.cfgeo import references as cf_references
    from src.evaluation.generate_v3 import decoding_config

    gen_cfg, eos = decoding_config(processor, model, max_new_tokens, do_sample=False)
    by_id = swap_pool if swap_pool is not None else {it["id"]: it for it in items}
    rows = []
    t0 = time.time()
    for start in range(0, len(items), batch_size):
        batch = items[start : start + batch_size]
        with_image = condition != "blind"
        texts, images = [], []
        for it in batch:
            msg = build_message(it["problem"], with_image=with_image)
            texts.append(processor.apply_chat_template(msg, tokenize=False, add_generation_prompt=True))
            if with_image:
                if condition in ("cf_k1", "cf_k2"):
                    img = it["cf_images"][condition[3:]]
                elif condition == "swap":
                    partner_id = swap_map[it["id"]]
                    if partner_id not in by_id:
                        raise KeyError(f"Swap partner {partner_id!r} for item {it['id']!r} not found in swap pool")
                    img = by_id[partner_id]["image"]
                else:
                    img = it["image"]
                images.append(to_opaque_white_rgb(img))

        inputs = processor(
            text=texts,
            images=images if with_image else None,
            return_tensors="pt",
            padding=True,
        ).to(model.device)
        prompt_len = inputs["input_ids"].shape[1]
        with torch.inference_mode():
            out_ids = model.generate(**inputs, generation_config=gen_cfg)
        for i, it in enumerate(batch):
            gen = out_ids[i, prompt_len:].tolist()
            ended = False
            for j, tok in enumerate(gen):
                if tok in eos:
                    gen = gen[:j]
                    ended = True
                    break
            text_out = processor.tokenizer.decode(gen, skip_special_tokens=True)
            n_toks = len(gen)
            truncated = (not ended) and n_toks >= max_new_tokens
            extracted = extract_last_boxed(text_out)
            verdict = score_prediction(extracted, it, condition, verifier)
            ref_obj = cf_references(it["cf"], condition[3:]) if condition in ("cf_k1", "cf_k2") else {"answer": it["answer"]}
            rows.append({
                "item": it["id"],
                "cluster": it["cluster"],
                "condition": condition,
                "reference": ref_obj,
                "orig_reference": it["answer"],
                "extracted": extracted,
                "text": text_out,
                "tokens": n_toks,
                "truncated": truncated,
                **verdict,
            })
        done = min(start + batch_size, len(items))
        if done % 128 == 0 or done == len(items):
            eval_rows = [r for r in rows if not r.get("infra_error") and r["correct"] is not None]
            acc = (sum(1 for r in eval_rows if r["correct"]) / len(eval_rows)) if eval_rows else 0.0
            print(f"  [{condition}] {done}/{len(items)} acc={acc:.4f} ({time.time()-t0:.0f}s)", flush=True)
    return rows


def _expected_condition_identity(
    cname: str,
    items: list[dict],
    model_id: dict,
    args: argparse.Namespace,
    sources_digests: dict[str, str],
    specs_digests: dict[str, str],
    verifier_version: str,
    known_ungradable_ids: tuple[str, ...] = (),
) -> dict:
    return {
        "schema": RUN_META_SCHEMA,
        "probe_impl_version": PROBE_IMPL_VERSION,
        "model_identity": model_id,
        "condition": cname,
        "max_items": args.max_items,
        "n_planned": len(items),
        "known_ungradable_ids": list(known_ungradable_ids),
        "item_ids_sha256": _sha256_text(json.dumps([it["id"] for it in items], separators=(",", ":"))),
        "prompt_sha256": _sha256_text(SHUFFLE_SYSTEM_PROMPT),
        "decoding": {
            "do_sample": False,
            "batch_size": int(args.batch_size),
            "max_new_tokens": int(args.max_new_tokens),
            "min_pixels": int(args.min_pixels),
            "max_pixels": int(args.max_pixels),
        },
        "verifier_version": verifier_version,
        "sources_sha256": sources_digests,
        "specs_sha256": specs_digests,
    }


def exclude_known_ungradable(items: list[dict], registry: dict) -> tuple[list[dict], tuple[str, ...]]:
    if registry.get("schema") != "cfgeo-probe-ungradable-v1":
        raise ValueError("Invalid probe exclusion registry schema")
    exclusions = registry["geometry3k_test"]
    by_id = {item["id"]: item for item in items}
    for item_id, entry in exclusions.items():
        item = by_id.get(item_id)
        if (item is None or item["cluster"] != entry["cluster"] or item["answer"] != entry["answer"]
                or item.get("answer_set") or entry["reason"] != "unparsed_reference"):
            raise ValueError(f"Known ungradable reference no longer matches pinned source: {item_id}")
    return [item for item in items if item["id"] not in exclusions], tuple(sorted(exclusions))


def _preflight_cached_condition(cdir: Path, expected_id: dict, items: list[dict]) -> list[dict] | None:
    pred_file = cdir / "predictions.jsonl"
    meta_file = cdir / "run_meta.json"
    if not pred_file.exists() and not meta_file.exists():
        return None
    if not pred_file.is_file() or not meta_file.is_file():
        raise RuntimeError(
            f"Incomplete or legacy cache in {cdir} (missing predictions.jsonl or run_meta.json). "
            "Use a new --name/--output-dir or pass --overwrite."
        )
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    if meta.get("identity") != expected_id:
        raise RuntimeError(
            f"Cache identity mismatch in {cdir}; refusing to reuse predictions from a different run. "
            "Use a new --name/--output-dir or pass --overwrite."
        )
    if not meta.get("completed") or int(meta.get("verifier_errors", 0)) != 0:
        raise RuntimeError(
            f"Cached predictions in {cdir} are incomplete or contain verifier_errors; refusing to reuse. "
            "Pass --overwrite to re-run."
        )
    actual_sha = sha256_file(pred_file)
    if actual_sha != meta.get("predictions_sha256"):
        raise RuntimeError(
            f"Cached predictions digest mismatch in {cdir}; file modified after publication. "
            "Use a new --name/--output-dir or pass --overwrite."
        )
    rows = [json.loads(x) for x in pred_file.read_text(encoding="utf-8").splitlines() if x.strip()]
    expected_ids = [it["id"] for it in items]
    actual_ids = [r.get("item") for r in rows]
    if actual_ids != expected_ids:
        raise RuntimeError(f"Cached prediction items mismatch in {cdir}; refusing to reuse.")
    if any(r.get("infra_error") or r.get("correct") is None or r.get("old_infra_error") for r in rows):
        raise RuntimeError(f"Cached predictions in {cdir} contain unresolved infra_error rows; refusing to reuse.")
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", required=True, help="Alias (base_3b, official_shuffle_3b), HF repo ID, or local path")
    parser.add_argument("--name", help="Output tag name (defaults to sanitized --model)")
    parser.add_argument("--revision", help="Optional Hugging Face revision")
    parser.add_argument("--conditions", default=",".join(ALL_CONDITIONS), help="Comma-separated conditions to run")
    parser.add_argument("--sources", type=Path, default=_default_sources_dir(), help="Directory holding geometry3k/")
    parser.add_argument("--output-dir", type=Path, default=_default_output_dir())
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--max-new-tokens", type=int, default=1024)
    parser.add_argument("--min-pixels", type=int, default=262144)
    parser.add_argument("--max-pixels", type=int, default=1000000)
    parser.add_argument("--max-items", type=int, help="Optional positive cap per condition for smoke tests")
    parser.add_argument("--overwrite", action="store_true", help="Overwrite existing condition cache if identity differs")
    args = parser.parse_args(argv)
    if args.max_items is not None and args.max_items <= 0:
        parser.error("--max-items must be a positive integer")

    from src.evaluation.harness import cfgeo_items, wrapper_items
    from src.rewards.answer import AnswerVerifier, VERSION as VERIFIER_VERSION

    sources_digests = ensure_geometry3k(args.sources)
    eval_spec_path = ROOT / "configs" / "evaluation" / "eval_sets.json"
    cfgeo_spec_path = ROOT / "configs" / "evaluation" / "cfgeo.json"
    ungradable_path = ROOT / "configs" / "evaluation" / "probe_ungradable.json"
    specs_digests = {
        "configs/evaluation/eval_sets.json": sha256_file(eval_spec_path),
        "configs/evaluation/cfgeo.json": sha256_file(cfgeo_spec_path),
        "configs/evaluation/probe_ungradable.json": sha256_file(ungradable_path),
    }
    spec = json.loads(eval_spec_path.read_text(encoding="utf-8"))
    cf = cfgeo_items(cfgeo_spec_path, args.sources)
    test_all = wrapper_items(args.sources, "test")
    swap_pool = {it["id"]: it for it in test_all}
    registry = json.loads(ungradable_path.read_text(encoding="utf-8"))
    test, exclusions = exclude_known_ungradable(test_all, registry)
    if args.max_items is not None:
        cf = cf[: args.max_items]
        test = test[: args.max_items]

    swap_map = spec["swap"]
    test_vn_ids = set(spec["test_vn"])
    cond_specs = {
        "cf_original": (cf, "original"),
        "cf_k1": (cf, "cf_k1"),
        "cf_k2": (cf, "cf_k2"),
        "test_original": (test, "original"),
        "test_blind": (test, "blind"),
        "test_swap": (test, "swap"),
    }
    wanted = [c.strip() for c in args.conditions.split(",") if c.strip()]
    for c in wanted:
        if c not in cond_specs:
            parser.error(f"Unknown condition {c!r}; choose from {ALL_CONDITIONS}")

    tag = args.name or re.sub(r"[^a-zA-Z0-9._-]+", "_", args.model).strip("_")
    model_ref, rev = resolve_model_spec(args.model, args.revision)
    model_id, resolved_commit = build_model_identity(model_ref, rev)

    out_model = args.output_dir / tag
    expected_ids_map: dict[str, dict] = {}
    cached_rows: dict[str, list[dict]] = {}
    # Preflight all requested conditions BEFORE loading GPU model weights.
    for cname in wanted:
        items, _ = cond_specs[cname]
        expected_id = _expected_condition_identity(
            cname, items, model_id, args, sources_digests, specs_digests, VERIFIER_VERSION,
            known_ungradable_ids=exclusions if cname in TEST_CONDITIONS else (),
        )
        expected_ids_map[cname] = expected_id
        cdir = out_model / cname
        if not args.overwrite:
            reused = _preflight_cached_condition(cdir, expected_id, items)
            if reused is not None:
                cached_rows[cname] = reused

    need_run = [cname for cname in wanted if cname not in cached_rows]
    model = processor = verifier = None
    if need_run:
        print(f"[probe] Loading {tag} ({model_ref}, rev={resolved_commit})...", flush=True)
        model, processor = load_vlm(model_ref, resolved_commit, args.min_pixels, args.max_pixels)
        loaded_commit = getattr(getattr(model, "config", None), "_commit_hash", None)
        if resolved_commit and loaded_commit and loaded_commit != resolved_commit:
            raise RuntimeError(f"Loaded commit {loaded_commit} differs from preflighted revision {resolved_commit}")
        verifier = AnswerVerifier()

    out_model.mkdir(parents=True, exist_ok=True)
    metrics = {}
    incomplete = False
    try:
        for cname in wanted:
            items, cond_code = cond_specs[cname]
            cdir = out_model / cname
            cdir.mkdir(parents=True, exist_ok=True)
            pred_file = cdir / "predictions.jsonl"
            meta_file = cdir / "run_meta.json"
            if cname in cached_rows:
                print(f"  [{cname}] Reusing verified cache {pred_file}", flush=True)
                rows = cached_rows[cname]
            else:
                rows = run_condition(
                    model,
                    processor,
                    items,
                    cond_code,
                    swap_map,
                    verifier,
                    args.batch_size,
                    args.max_new_tokens,
                    swap_pool=swap_pool if cond_code == "swap" else None,
                )
                pred_content = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
                _atomic_write_text(pred_file, pred_content)
                pred_sha = sha256_file(pred_file)
                verr = sum(1 for r in rows if r.get("infra_error") or r.get("correct") is None)
                old_verr = sum(bool(r.get("old_infra_error")) for r in rows)
                meta_payload = {
                    "schema": RUN_META_SCHEMA,
                    "identity": expected_ids_map[cname],
                    "resolved_revision": resolved_commit,
                    "predictions_sha256": pred_sha,
                    "n_planned": len(items),
                    "n_evaluated": len(rows) - verr,
                    "verifier_errors": verr,
                    "old_answer_verifier_errors": old_verr,
                    "completed": (len(rows) == len(items) and verr == 0 and old_verr == 0),
                    "published_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                }
                _atomic_write_text(meta_file, json.dumps(meta_payload, ensure_ascii=False, indent=2) + "\n")

            n = len(rows)
            eval_rows = [r for r in rows if not r.get("infra_error") and r["correct"] is not None]
            n_eval = len(eval_rows)
            verr = n - n_eval
            old_verr = sum(bool(r.get("old_infra_error")) for r in rows)
            incomplete |= n != len(items) or bool(verr or old_verr)
            correct = sum(1 for r in eval_rows if r["correct"])
            entry = {
                "n": n,
                "evaluated": n_eval,
                "known_ungradable_ids": expected_ids_map[cname]["known_ungradable_ids"],
                "verifier_errors": verr,
                "correct": correct,
                "acc": round(correct / n_eval, 6) if n_eval else None,
                "extracted_rate": round(sum(1 for r in rows if r["extracted"] is not None) / n, 6) if n else 0.0,
                "truncated_rate": round(sum(1 for r in rows if r["truncated"]) / n, 6) if n else 0.0,
            }
            if cname == "cf_k2":
                entry["old_answer_verifier_errors"] = old_verr
                old_eval = [r for r in rows if r.get("old_answer_only") is not None]
                old_only = sum(1 for r in old_eval if r.get("old_answer_only"))
                entry["old_answer_only"] = old_only
                entry["old_answer_only_denom"] = len(old_eval)
                entry["old_answer_only_rate"] = round(old_only / len(old_eval), 6) if old_eval else None
            metrics[cname] = entry
            if cname == "test_original":
                vn_rows = [r for r in eval_rows if r["item"] in test_vn_ids]
                if vn_rows:
                    vn_ok = sum(1 for r in vn_rows if r["correct"])
                    metrics["test_vn_slice"] = {"n": len(vn_rows), "correct": vn_ok, "acc": round(vn_ok / len(vn_rows), 6)}
    finally:
        if verifier is not None:
            verifier.close()

    derived = {}
    if "cf_k1" in metrics and "cf_original" in metrics and metrics["cf_k1"]["acc"] is not None and metrics["cf_original"]["acc"] is not None:
        derived["cf_edit_artifact_k1_minus_orig"] = round(metrics["cf_k1"]["acc"] - metrics["cf_original"]["acc"], 6)
    if "cf_k2" in metrics and "cf_k1" in metrics and metrics["cf_k2"]["acc"] is not None and metrics["cf_k1"]["acc"] is not None:
        derived["cf_k2_minus_k1"] = round(metrics["cf_k2"]["acc"] - metrics["cf_k1"]["acc"], 6)
    if "test_original" in metrics and "test_blind" in metrics and metrics["test_original"]["acc"] is not None and metrics["test_blind"]["acc"] is not None:
        derived["visual_drop_orig_minus_blind"] = round(metrics["test_original"]["acc"] - metrics["test_blind"]["acc"], 6)
    if "test_original" in metrics and "test_swap" in metrics and metrics["test_original"]["acc"] is not None and metrics["test_swap"]["acc"] is not None:
        derived["visual_drop_orig_minus_swap"] = round(metrics["test_original"]["acc"] - metrics["test_swap"]["acc"], 6)
    if derived:
        metrics["derived"] = derived

    summary_payload = {
        "tag": tag,
        "model": model_ref,
        "revision": resolved_commit,
        "model_identity": model_id,
        "metrics": metrics,
    }
    _atomic_write_text(out_model / f"summary_{tag}.json", json.dumps(summary_payload, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps(summary_payload, indent=2, ensure_ascii=False))
    if model is not None:
        del model, processor
        gc.collect()
    return int(incomplete)


if __name__ == "__main__":
    raise SystemExit(main())
