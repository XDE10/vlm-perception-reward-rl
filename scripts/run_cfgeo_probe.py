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

MODEL_ALIASES = {
    "base_3b": ("Qwen/Qwen2.5-VL-3B-Instruct", "66285546d2b821cf421d4f5eb2576359d3770cd3"),
    "official_shuffle_3b": ("XenoZLH/Shuffle-R1-Qwen-3B", "1ce00fe544ce3b23e686b58094c8f3132700ecdf"),
}

SHUFFLE_SYSTEM_PROMPT = (
    "You FIRST think about the reasoning process as an internal monologue and then provide the final answer.\n"
    " The reasoning process MUST BE enclosed within <think> </think> tags. The final answer MUST BE put in \\boxed{}."
)

ALL_CONDITIONS = ("cf_original", "cf_k1", "cf_k2", "test_original", "test_blind", "test_swap")


def to_opaque_white_rgb(img: Image.Image) -> Image.Image:
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        return Image.alpha_composite(bg, rgba).convert("RGB")
    return img.convert("RGB")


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


def ensure_geometry3k(sources_dir: Path) -> Path:
    data_dir = sources_dir / "geometry3k" / "data"
    needed = ["validation-00000-of-00001.parquet", "test-00000-of-00001.parquet"]
    if all((data_dir / name).is_file() for name in needed):
        return sources_dir
    from huggingface_hub import hf_hub_download

    data_dir.mkdir(parents=True, exist_ok=True)
    for name in needed:
        print(f"[probe] Downloading hiyouga/geometry3k data/{name}...", flush=True)
        hf_hub_download(
            repo_id="hiyouga/geometry3k",
            repo_type="dataset",
            filename=f"data/{name}",
            local_dir=str(sources_dir / "geometry3k"),
        )
    return sources_dir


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
    correct = bool(verdict.get("correct"))
    out = {"correct": correct, "status": verdict.get("status")}
    if condition == "cf_k2":
        v_old = verify_answers([extracted], [{"answer": item["answer"]}], verifier)[0]
        matches_old = bool(v_old.get("correct"))
        out["old_answer_only"] = bool(matches_old and not correct)
        out["matches_old"] = matches_old
    return out


def run_condition(model, processor, items, condition, swap_map, verifier, batch_size: int, max_new_tokens: int):
    import torch
    from src.evaluation.cfgeo import references as cf_references
    from src.evaluation.generate_v3 import decoding_config

    gen_cfg, eos = decoding_config(processor, model, max_new_tokens, do_sample=False)
    by_id = {it["id"]: it for it in items}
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
                    img = by_id[swap_map[it["id"]]]["image"]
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
            acc = sum(1 for r in rows if r["correct"]) / len(rows)
            print(f"  [{condition}] {done}/{len(items)} acc={acc:.4f} ({time.time()-t0:.0f}s)", flush=True)
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", required=True, help="Alias (base_3b, official_shuffle_3b), HF repo ID, or local path")
    parser.add_argument("--name", help="Output tag name (defaults to sanitized --model)")
    parser.add_argument("--revision", help="Optional Hugging Face revision")
    parser.add_argument("--conditions", default=",".join(ALL_CONDITIONS), help="Comma-separated conditions to run")
    parser.add_argument("--sources", type=Path, default=ROOT / "data" / "project3_sources", help="Directory holding geometry3k/")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "outputs" / "cfgeo_probe")
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--max-new-tokens", type=int, default=1024)
    parser.add_argument("--min-pixels", type=int, default=262144)
    parser.add_argument("--max-pixels", type=int, default=1000000)
    parser.add_argument("--max-items", type=int, help="Optional cap per condition for smoke tests")
    args = parser.parse_args(argv)

    from src.evaluation.harness import cfgeo_items, wrapper_items
    from src.rewards.answer import AnswerVerifier

    ensure_geometry3k(args.sources)
    spec = json.loads((ROOT / "configs" / "evaluation" / "eval_sets.json").read_text(encoding="utf-8"))
    cf = cfgeo_items(ROOT / "configs" / "evaluation" / "cfgeo.json", args.sources)
    test = wrapper_items(args.sources, "test")
    if args.max_items:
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
    print(f"[probe] Loading {tag} ({model_ref}, rev={rev})...", flush=True)
    model, processor = load_vlm(model_ref, rev, args.min_pixels, args.max_pixels)
    verifier = AnswerVerifier()

    out_model = args.output_dir / tag
    out_model.mkdir(parents=True, exist_ok=True)
    metrics = {}
    for cname in wanted:
        items, cond_code = cond_specs[cname]
        cdir = out_model / cname
        cdir.mkdir(parents=True, exist_ok=True)
        pred_file = cdir / "predictions.jsonl"
        if pred_file.is_file() and sum(1 for _ in pred_file.open(encoding="utf-8")) == len(items):
            print(f"  [{cname}] Reusing cached {pred_file}", flush=True)
            rows = [json.loads(x) for x in pred_file.read_text(encoding="utf-8").splitlines() if x.strip()]
        else:
            rows = run_condition(model, processor, items, cond_code, swap_map, verifier, args.batch_size, args.max_new_tokens)
            with pred_file.open("w", encoding="utf-8") as fh:
                for r in rows:
                    fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        n = len(rows)
        correct = sum(1 for r in rows if r["correct"])
        entry = {
            "n": n,
            "correct": correct,
            "acc": round(correct / n, 6) if n else 0.0,
            "extracted_rate": round(sum(1 for r in rows if r["extracted"] is not None) / n, 6) if n else 0.0,
            "truncated_rate": round(sum(1 for r in rows if r["truncated"]) / n, 6) if n else 0.0,
        }
        if cname == "cf_k2":
            old_only = sum(1 for r in rows if r.get("old_answer_only"))
            entry["old_answer_only"] = old_only
            entry["old_answer_only_rate"] = round(old_only / n, 6) if n else 0.0
        metrics[cname] = entry
        if cname == "test_original":
            vn_rows = [r for r in rows if r["item"] in test_vn_ids]
            if vn_rows:
                vn_ok = sum(1 for r in vn_rows if r["correct"])
                metrics["test_vn_slice"] = {"n": len(vn_rows), "correct": vn_ok, "acc": round(vn_ok / len(vn_rows), 6)}

    derived = {}
    if "cf_k1" in metrics and "cf_original" in metrics:
        derived["cf_edit_artifact_k1_minus_orig"] = round(metrics["cf_k1"]["acc"] - metrics["cf_original"]["acc"], 6)
    if "cf_k2" in metrics and "cf_k1" in metrics:
        derived["cf_k2_minus_k1"] = round(metrics["cf_k2"]["acc"] - metrics["cf_k1"]["acc"], 6)
    if "test_original" in metrics and "test_blind" in metrics:
        derived["visual_drop_orig_minus_blind"] = round(metrics["test_original"]["acc"] - metrics["test_blind"]["acc"], 6)
    if "test_original" in metrics and "test_swap" in metrics:
        derived["visual_drop_orig_minus_swap"] = round(metrics["test_original"]["acc"] - metrics["test_swap"]["acc"], 6)
    if derived:
        metrics["derived"] = derived

    summary_path = out_model / f"summary_{tag}.json"
    summary_path.write_text(json.dumps({"model": tag, "model_ref": model_ref, "revision": rev, "metrics": metrics}, indent=2), encoding="utf-8")
    print(json.dumps(metrics, indent=2))
    del model
    gc.collect()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
