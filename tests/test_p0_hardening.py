"""P0 hardening regressions covering all consensus release gates on CPU."""
from __future__ import annotations

import importlib.util
import io
import json
import math
import sys
import time
import types
from pathlib import Path

import pytest
from PIL import Image

from src.cli import ROOT, cmd_score_probe, main as cli_main
from src.data.project3_audit import image_hash
from src.evaluation.cfgeo import apply_edits, encode_patch
from src.evaluation.generate_v3 import verify_answers
from src.evaluation.public_sources import (
    REVISIONS,
    image_pixel_sha256,
    ledger,
    to_opaque_white_rgb,
)
from src.evaluation.stats import distinguishable, holm, mcnemar_exact, paired_ratio
from src.rewards.answer import AnswerVerifier, VerifierPoolError
from src.training.lora_language import attach_language_lora, language_lora_targets
from src.training.rl_entry import load_model_and_processor, local_model_snapshot_identity, verify_pinned_local_model
from src.training.rl_rewards import RewardBank


# Top-level worker for Windows/Linux spawn ProcessPoolExecutor testing
def _spawn_test_worker(payload: dict) -> dict:
    out = payload.get("output", "")
    ref = payload.get("reference", "")
    if "SLEEP_FOREVER" in out:
        time.sleep(30.0)
        return {"correct": False, "status": "ok"}
    return {"correct": out == f"\\boxed{{{ref}}}", "status": "ok"}


def _failing_spawn_initializer():
    raise ImportError("simulated missing math_verify in worker initializer")


# ---- P0-1: shuffle_r1/evaluate.py import time + real bind_runtime & generate ----

def test_shuffle_r1_evaluate_bind_runtime_and_generate_smoke(tmp_path: Path, monkeypatch):
    eval_path = ROOT / "shuffle_r1" / "evaluate.py"
    sys.path.insert(0, str(ROOT / "shuffle_r1"))
    try:
        spec = importlib.util.spec_from_file_location("shuffle_r1_eval_p0_test", eval_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        sys.path.pop(0)

    # Inject minimal vLLM 0.9.2 / V1 & single-GPU boundaries without mocking bind_runtime itself.
    fake_vllm = types.ModuleType("vllm")
    fake_vllm.__version__ = "0.9.2"

    class FakeSamplingParams:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class FakeOut:
        def __init__(self, idx: int):
            self.index = idx
            self.text = f"resp-{idx}"
            self.token_ids = [1, 2, 3]
            self.finish_reason = "stop"

        def finished(self):
            return True

    class FakeReqOut:
        def __init__(self):
            self.outputs = [FakeOut(i) for i in range(8)]

    class FakeEngine:
        pass

    FakeEngine.__module__ = "vllm.v1.engine.llm_engine"

    class FakeLLM:
        def __init__(self, **kwargs):
            self.llm_engine = FakeEngine()
            self.kwargs = kwargs

        def generate(self, prompts, samples, use_tqdm=False):
            return [FakeReqOut() for _ in prompts]

    fake_vllm.LLM = FakeLLM
    fake_vllm.SamplingParams = FakeSamplingParams

    fake_v1 = types.ModuleType("vllm.v1")
    fake_engine_pkg = types.ModuleType("vllm.v1.engine")
    fake_ps = types.ModuleType("vllm.v1.engine.parallel_sampling")

    class ParentRequest:
        def _get_child_sampling_params(self, seed, index):
            params = types.SimpleNamespace()
            params.seed = seed + index
            return params

    fake_ps.ParentRequest = ParentRequest

    fake_torch = types.ModuleType("torch")
    fake_torch.bfloat16 = "bf16"
    fake_torch.cuda = types.SimpleNamespace(
        device_count=lambda: 1,
        get_device_name=lambda idx: "FakeGPU-CPU-Test",
    )

    monkeypatch.setitem(sys.modules, "vllm", fake_vllm)
    monkeypatch.setitem(sys.modules, "vllm.v1", fake_v1)
    monkeypatch.setitem(sys.modules, "vllm.v1.engine", fake_engine_pkg)
    monkeypatch.setitem(sys.modules, "vllm.v1.engine.parallel_sampling", fake_ps)
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setattr("importlib.metadata.version", lambda pkg: "0.9.2" if pkg == "vllm" else "1.0.0")

    out_file = tmp_path / "out.jsonl"
    args = types.SimpleNamespace(
        suite="mathverse",
        model=tmp_path / "fake_model",
        out=out_file,
        batch_questions=2,
        start=0,
        stop=1,
    )
    img = Image.new("RGB", (8, 8), (255, 255, 255))
    items = iter([{"id": "q0", "question": "1+1?", "answer": "2"}])

    def convert(item):
        return item, {"prompt": "P", "multi_modal_data": {"image": img}}

    mod.generate(args, items, convert)

    assert out_file.is_file()
    assert not out_file.with_name(out_file.name + ".partial").exists()
    lines = [json.loads(x) for x in out_file.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert len(lines) == 8
    assert [r["seed"] for r in lines] == list(range(8))
    assert {r["id"] for r in lines} == {"q0"}


# ---- P0-2: White-bg compositing & pinned public ledger ----

def test_white_bg_compositing_and_patch_alpha_mask():
    # Transparent black pixel must composite to white (255,255,255), semi-transparent red (255,0,0,128) blends with white.
    rgba = Image.new("RGBA", (4, 4), (0, 0, 0, 0))
    rgba.putpixel((1, 0), (255, 0, 0, 128))
    rgba.putpixel((2, 0), (10, 20, 30, 255))
    white = to_opaque_white_rgb(rgba)
    assert white.getpixel((0, 0)) == (255, 255, 255)
    assert white.getpixel((2, 0)) == (10, 20, 30)
    assert white.getpixel((1, 0))[0] == 255 and white.getpixel((1, 0))[1] > 100

    # LA and transparent Palette images
    la = Image.new("LA", (2, 2), (0, 0))
    assert to_opaque_white_rgb(la).getpixel((0, 0)) == (255, 255, 255)

    pal = Image.new("P", (2, 2), 0)
    pal.putpalette([0, 0, 0, 200, 100, 50] + [0] * (768 - 6))
    pal.info["transparency"] = 0
    assert to_opaque_white_rgb(pal).getpixel((0, 0)) == (255, 255, 255)

    # project3_audit.image_hash matches image_pixel_sha256 on transparent PNG bytes
    buf = io.BytesIO()
    rgba.save(buf, format="PNG")
    assert image_hash(buf.getvalue()) == image_pixel_sha256(rgba)

    # cfgeo.apply_edits composites canvas to white but preserves patch alpha mask (alpha=0 keeps canvas pixel)
    patch = Image.new("RGBA", (2, 2), (0, 0, 0, 0))
    patch.putpixel((0, 0), (0, 255, 0, 255))
    edited = apply_edits(rgba, [{"box": [0, 0, 2, 2], "patch": encode_patch(patch)}])
    assert edited.getpixel((0, 0)) == (0, 255, 0)
    assert edited.getpixel((1, 0)) == white.getpixel((1, 0))


def test_public_sources_ledger_and_local_geometry3k_compat():
    pins = ledger(ROOT)
    assert "geometry3k/data/test-00000-of-00001.parquet" in pins
    assert "geometry3k/data/validation-00000-of-00001.parquet" in pins
    for z in ("train", "val", "test", "logic_forms"):
        assert f"intergps/data/geometry3k/{z}.zip" in pins
    assert len(REVISIONS["geometry3k"]) == 40

    sources_dir = ROOT / "data" / "project3_sources"
    if (sources_dir / "geometry3k/data/test-00000-of-00001.parquet").is_file() and (
        sources_dir / "geometry3k/data/validation-00000-of-00001.parquet"
    ).is_file():
        from scripts.run_cfgeo_probe import ensure_geometry3k
        from src.evaluation.harness import cfgeo_items

        digests = ensure_geometry3k(sources_dir, ROOT)
        assert digests["geometry3k/data/test-00000-of-00001.parquet"] == pins["geometry3k/data/test-00000-of-00001.parquet"]["sha256"]
        assert digests["geometry3k/data/validation-00000-of-00001.parquet"] == pins["geometry3k/data/validation-00000-of-00001.parquet"]["sha256"]
        items = cfgeo_items(ROOT / "configs" / "evaluation" / "cfgeo.json", sources_dir)
        assert len(items) == 158


# ---- P0-3: AnswerVerifier bounded wait + real worker reaping + multi-ref + TRL breaker ----

def test_answer_verifier_bounded_timeout_reaps_workers_and_recovers():
    verifier = AnswerVerifier(workers=2, timeout=15.0, batch_timeout=15.0, worker_fn=_spawn_test_worker)
    try:
        # Warm pool with generous spawn budget (Windows spawn cold start takes ~1-2s)
        warm = verifier.verify_many(["5", "6"], ["5", "7"])
        assert [r["correct"] for r in warm] == [True, False]
        assert all(not r["infra_error"] for r in warm)

        old_procs = list((verifier._pool._processes or {}).values())
        assert old_procs

        # Now apply a tight batch deadline to a hung batch of 4 tasks (must be bounded, not 4x serial)
        verifier.timeout = 0.25
        verifier.batch_timeout = 0.25
        t0 = time.monotonic()
        res = verifier.verify_many(["SLEEP_FOREVER", "SLEEP_FOREVER", "SLEEP_FOREVER", "SLEEP_FOREVER"], ["1", "2", "3", "4"])
        elapsed = time.monotonic() - t0
        assert elapsed < 4.5
        assert all(r["infra_error"] is True and r["correct"] is None for r in res)
        assert verifier.restarts == 1
        assert all(not p.is_alive() for p in old_procs)

        # Fresh pool recovers and grades normally
        verifier.timeout = 15.0
        verifier.batch_timeout = 15.0
        recovered = verifier.verify_many(["42", "9"], ["42", "10"])
        assert [r["correct"] for r in recovered] == [True, False]
        assert all(not r["infra_error"] for r in recovered)
    finally:
        verifier.close()


def test_verify_answers_multiref_preserves_unknown_on_infra_error():
    class FakeVerifier:
        def __init__(self, seq):
            self.seq = list(seq)

        def verify_many(self, answers, refs):
            return [self.seq.pop(0) for _ in answers]

    # One confirmed match + one infra_error -> still confirmed True
    v1 = FakeVerifier([
        {"correct": True, "infra_error": False, "status": "ok"},
        {"correct": None, "infra_error": True, "status": "verifier_timeout"},
    ])
    out1 = verify_answers(["5"], [{"answer": "5", "answer_set": ["5", "5.0"]}], v1)
    assert out1[0]["correct"] is True and out1[0]["infra_error"] is False

    # One False + one infra_error -> stays unknown (None, infra_error=True)
    v2 = FakeVerifier([
        {"correct": False, "infra_error": False, "status": "ok"},
        {"correct": None, "infra_error": True, "status": "verifier_timeout"},
    ])
    out2 = verify_answers(["5"], [{"answer": "6", "answer_set": ["6", "6.0"]}], v2)
    assert out2[0]["correct"] is None and out2[0]["infra_error"] is True


def test_reward_bank_isolated_fallback_and_breaker_before_update(tmp_path: Path):
    class FakeVerifier:
        def __init__(self, statuses):
            self.statuses = statuses

        def verify_many(self, answers, refs):
            out = []
            for st in self.statuses:
                if st == "timeout":
                    out.append({"correct": None, "infra_error": True, "status": "verifier_timeout"})
                else:
                    out.append({"correct": st == "ok", "infra_error": False, "status": "ok"})
            return out

        def close(self):
            pass

    from src.data.intergps_index import Geometry

    empty_geom = Geometry(original_id="o0", split="train", point_names=()).to_json()

    def make_kw(n):
        return {
            "reference_answer": ["5"] * n,
            "sample_id": [f"s{i}" for i in range(n)],
            "original_id": [f"o{i}" for i in range(n)],
            "meta_source": [f"s{i}" for i in range(n)],
            "gold_reward": [json.dumps(["Length(A,B)=5"])] * n,
            "neg_reward": [json.dumps([])] * n,
            "geom_reward": [empty_geom] * n,
            "gold_own": [json.dumps(["Length(A,B)=5"])] * n,
            "neg_own": [json.dumps([])] * n,
            "geom_own": [empty_geom] * n,
        }

    comp = "<perception>Length(A,B)=5</perception><think>t</think><answer>5</answer>"
    arm = {"perception_reward": "none"}
    weights = {"answer": 1.0, "format": 0.05, "perception": 0.0}

    # 1 isolated timeout out of 10 (< min_errors=2): continues, answer reward falls back to 0.0
    v_one = FakeVerifier(["timeout"] + ["ok"] * 9)
    bank = RewardBank(arm, weights, log_path=tmp_path / "rollouts.jsonl", verifier=v_one)
    rewards = bank.answer_reward([comp] * 10, **make_kw(10))
    assert rewards[0] == 0.0 and rewards[1] == 1.0
    assert not (tmp_path / "verifier_breaker.json").exists()

    # 2 timeouts out of 10 (>=2 and >=10%): breaker trips BEFORE returning rewards
    v_two = FakeVerifier(["timeout", "timeout"] + ["ok"] * 8)
    bank2 = RewardBank(arm, weights, log_path=tmp_path / "rollouts2.jsonl", verifier=v_two)
    with pytest.raises(RuntimeError, match="breaker tripped"):
        bank2.answer_reward([comp] * 10, **make_kw(10))
    diag = json.loads((tmp_path / "verifier_breaker.json").read_text(encoding="utf-8"))
    assert diag["reason"] == "batch_infra_error_threshold"
    assert diag["infra_errors"] == 2

    # 3 consecutive batches with 1 isolated timeout each -> trips on 3rd batch
    v_consec = FakeVerifier(["timeout"] + ["ok"] * 19)
    bank3 = RewardBank(arm, weights, log_path=tmp_path / "rollouts3.jsonl", verifier=v_consec)
    for b in range(2):
        bank3.answer_reward([comp + f" {b}"] * 20, **make_kw(20))
    with pytest.raises(RuntimeError, match="consecutive_infra_error_batches"):
        bank3.answer_reward([comp + " 2"] * 20, **make_kw(20))


# ---- P0-4: stats.py undefined estimand & holm/mcnemar fail-closed ----

def test_stats_zero_denominator_holm_nan_and_mcnemar_validation():
    empty = paired_ratio([0, 0], [0, 0], [1, 1], [1, 1], ["c1", "c2"], resamples=10000)
    assert empty["defined"] is False
    assert empty["p_value"] is None
    assert empty["ci95"] == [None, None]
    assert math.isnan(empty["estimate"])
    assert distinguishable(empty, empty["p_value"]) is False

    for bad in ([0.02, float("nan"), 0.01], [0.02, None, 0.01], [-0.01], [1.01], [True]):
        with pytest.raises(ValueError):
            holm(bad)

    with pytest.raises(ValueError, match="equal-length"):
        mcnemar_exact([True, False], [True])
    with pytest.raises(ValueError):
        mcnemar_exact([None], [True])
    with pytest.raises(ValueError):
        mcnemar_exact([2], [1])


# ---- P0-5: probe cache preflight, swap max-items, score-probe, rl_entry snapshot, multimodal_guard, LoRA ----

def test_probe_cache_preflight_blocks_stale_before_model_load(tmp_path: Path):
    from scripts.run_cfgeo_probe import _expected_condition_identity, _preflight_cached_condition, sha256_file

    cdir = tmp_path / "test_original"
    cdir.mkdir()
    pred = cdir / "predictions.jsonl"
    items = [{"id": "test:0", "cluster": "c0"}, {"id": "test:1", "cluster": "c1"}]
    pred.write_text(
        json.dumps({"item": "test:0", "cluster": "c0", "correct": True, "infra_error": False}) + "\n"
        + json.dumps({"item": "test:1", "cluster": "c1", "correct": False, "infra_error": False}) + "\n",
        encoding="utf-8",
    )
    args = types.SimpleNamespace(batch_size=32, max_items=2, max_new_tokens=1024, min_pixels=262144, max_pixels=1000000)
    args_bs1 = types.SimpleNamespace(batch_size=1, max_items=2, max_new_tokens=1024, min_pixels=262144, max_pixels=1000000)
    model_a = {"kind": "remote", "repo_id": "repo/a", "requested_revision": "main", "resolved_revision": "a" * 40}
    model_a_new_commit = {"kind": "remote", "repo_id": "repo/a", "requested_revision": "main", "resolved_revision": "b" * 40}
    model_b = {"kind": "remote", "repo_id": "repo/b", "requested_revision": "rev2", "resolved_revision": "c" * 40}
    exp_a = _expected_condition_identity("test_original", items, model_a, args, {"a": "1"}, {"b": "2"}, "v1")
    exp_a_bs1 = _expected_condition_identity("test_original", items, model_a, args_bs1, {"a": "1"}, {"b": "2"}, "v1")
    exp_a_new = _expected_condition_identity("test_original", items, model_a_new_commit, args, {"a": "1"}, {"b": "2"}, "v1")
    exp_b = _expected_condition_identity("test_original", items, model_b, args, {"a": "1"}, {"b": "2"}, "v1")

    # Legacy cache without run_meta.json -> fail closed
    with pytest.raises(RuntimeError, match="missing predictions.jsonl or run_meta.json"):
        _preflight_cached_condition(cdir, exp_a, items)

    # Valid run_meta.json -> reuses for A, blocks for different batch_size, moved branch commit, or model B
    meta = {
        "schema": "cfgeo-probe-run-meta-v1",
        "identity": exp_a,
        "predictions_sha256": sha256_file(pred),
        "n_planned": 2,
        "n_evaluated": 2,
        "verifier_errors": 0,
        "completed": True,
    }
    (cdir / "run_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    reused = _preflight_cached_condition(cdir, exp_a, items)
    assert len(reused) == 2

    for bad_exp in (exp_a_bs1, exp_a_new, exp_b):
        with pytest.raises(RuntimeError, match="identity mismatch"):
            _preflight_cached_condition(cdir, bad_exp, items)


def test_probe_swap_with_max_items_uses_full_swap_pool(monkeypatch):
    import contextlib
    import numpy as np
    from scripts.run_cfgeo_probe import run_condition

    if "torch" not in sys.modules:
        fake_torch = types.ModuleType("torch")
        fake_torch.inference_mode = contextlib.nullcontext
        monkeypatch.setitem(sys.modules, "torch", fake_torch)

    # 4 full items; first 2 swap with items 2 and 3 (outside [:2] slice)
    full_items = [
        {"id": f"test:{i}", "problem": f"Q{i}", "answer": "5", "cluster": f"c{i}", "image": Image.new("RGB", (4, 4), (i * 50, 0, 0))}
        for i in range(4)
    ]
    swap_map = {"test:0": "test:2", "test:1": "test:3", "test:2": "test:0", "test:3": "test:1"}
    swap_pool = {it["id"]: it for it in full_items}

    class FakeTokenizer:
        pad_token_id = 0

        def convert_tokens_to_ids(self, tok):
            return 99

        def decode(self, ids, skip_special_tokens=True):
            return "\\boxed{5}"

    class FakeProcessor:
        tokenizer = FakeTokenizer()

        def apply_chat_template(self, msg, tokenize=False, add_generation_prompt=True):
            return "PROMPT"

        def __call__(self, text, images=None, return_tensors="pt", padding=True):
            assert images is not None and len(images) == len(text)
            assert images[0].getpixel((0, 0)) == (100, 0, 0)  # test:2's image
            assert images[1].getpixel((0, 0)) == (150, 0, 0)  # test:3's image

            class Box(dict):
                def to(self, dev):
                    return self

            return Box(input_ids=np.zeros((len(text), 2), dtype=np.int64))

    class FakeModel:
        device = "cpu"
        config = types.SimpleNamespace(image_token_id=None)

        def generate(self, **kwargs):
            bs = kwargs["input_ids"].shape[0]
            return np.array([[0, 0, 1, 99]] * bs, dtype=np.int64)

    class FakeVerifier:
        def verify_many(self, answers, refs):
            return [{"correct": True, "infra_error": False, "status": "ok"} for _ in answers]

    monkeypatch.setattr("src.evaluation.generate_v3.decoding_config", lambda p, m, mnt, do_sample=False: ({}, [99]))
    rows = run_condition(
        FakeModel(),
        FakeProcessor(),
        full_items[:2],
        "swap",
        swap_map,
        FakeVerifier(),
        batch_size=2,
        max_new_tokens=16,
        swap_pool=swap_pool,
    )
    assert len(rows) == 2 and all(r["correct"] is True for r in rows)


def test_score_probe_strict_validation_and_cf_transitions(tmp_path: Path, capsys):
    # Missing dirs -> non-zero exit
    rc = cli_main(["score-probe", str(tmp_path / "missing_a"), str(tmp_path / "missing_b"), "--conditions", "test_original"])
    assert rc != 0

    def write_cond(base: Path, cond: str, rows: list[dict]):
        d = base / cond
        d.mkdir(parents=True, exist_ok=True)
        (d / "predictions.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    a_dir, b_dir = tmp_path / "a", tmp_path / "b"
    # Duplicate item id -> fail
    write_cond(a_dir, "dup", [{"item": "x", "cluster": "c1", "correct": True}, {"item": "x", "cluster": "c1", "correct": False}])
    write_cond(b_dir, "dup", [{"item": "x", "cluster": "c1", "correct": True}])
    assert cli_main(["score-probe", str(a_dir), str(b_dir), "--conditions", "dup"]) != 0

    # Valid CF conditions (legacy without run_meta.json) + transitions + require-metadata failure
    orig_a = [
        {"item": "i0", "cluster": "c0", "correct": True},
        {"item": "i1", "cluster": "c1", "correct": True},
        {"item": "i2", "cluster": "c2", "correct": False},
        {"item": "i3", "cluster": "c3", "correct": False},
    ]
    k1_a = [
        {"item": "i0", "cluster": "c0", "correct": True},
        {"item": "i1", "cluster": "c1", "correct": True},
        {"item": "i2", "cluster": "c2", "correct": False},
        {"item": "i3", "cluster": "c3", "correct": False},
    ]
    k2_a = [
        {"item": "i0", "cluster": "c0", "correct": True, "old_answer_only": False},
        {"item": "i1", "cluster": "c1", "correct": False, "old_answer_only": True},
        {"item": "i2", "cluster": "c2", "correct": True, "old_answer_only": False},
        {"item": "i3", "cluster": "c3", "correct": False, "old_answer_only": False},
    ]
    for cond, rows in (("cf_original", orig_a), ("cf_k1", k1_a), ("cf_k2", k2_a)):
        write_cond(a_dir, cond, rows)
        write_cond(b_dir, cond, rows)

    capsys.readouterr()
    assert cli_main(["score-probe", str(a_dir), str(b_dir), "--conditions", "cf_original,cf_k1,cf_k2"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["cf_k1"]["protocol_verified"] is False
    tr = out["cf_transitions"]["model_a"]
    assert (tr["both"], tr["k1_only"], tr["k2_only"], tr["neither"]) == (1, 1, 1, 1)
    assert tr["all3"] == 1
    assert tr["k1_only_old_answer_hits"] == 1 and tr["k1_only_old_answer_denom"] == 1

    # --require-metadata rejects legacy dirs
    assert cli_main(["score-probe", str(a_dir), str(b_dir), "--conditions", "cf_k1", "--require-metadata"]) != 0

    # --strict rejects unresolved infra_error
    write_cond(a_dir, "err_c", [{"item": "i0", "cluster": "c0", "correct": None, "infra_error": True, "status": "verifier_timeout"},
                                {"item": "i1", "cluster": "c1", "correct": True, "infra_error": False}])
    write_cond(b_dir, "err_c", [{"item": "i0", "cluster": "c0", "correct": True, "infra_error": False},
                                {"item": "i1", "cluster": "c1", "correct": False, "infra_error": False}])
    assert cli_main(["score-probe", str(a_dir), str(b_dir), "--conditions", "err_c"]) == 0
    assert cli_main(["score-probe", str(a_dir), str(b_dir), "--conditions", "err_c", "--strict"]) != 0


def test_rl_entry_local_snapshot_detects_in_place_weight_swap(tmp_path: Path):
    model_dir = tmp_path / "local_model"
    model_dir.mkdir()
    (model_dir / "config.json").write_text('{"model_type": "qwen2_5_vl"}', encoding="utf-8")
    (model_dir / "model.safetensors").write_bytes(b"WEIGHT_BYTES_V1")

    snap1 = local_model_snapshot_identity(model_dir)
    # Swap weights under the exact same path
    (model_dir / "model.safetensors").write_bytes(b"WEIGHT_BYTES_V2")
    snap2 = local_model_snapshot_identity(model_dir)
    assert snap1["snapshot_sha256"] != snap2["snapshot_sha256"]

    cfg = {"model": {"id": "Qwen/Qwen2.5-VL-3B-Instruct", "revision": "abc", "max_pixels": 1000, "min_pixels": 100, "attn_implementation": "sdpa"}}
    with pytest.raises(ValueError, match="snapshot digest mismatch"):
        load_model_and_processor(cfg, model_path=str(model_dir), cuda=False, expected_local_snapshot_sha256=snap1["snapshot_sha256"])


def test_multimodal_guard_fail_closed_and_allows_cached_decode(monkeypatch):
    import numpy as np
    from src.training.multimodal_guard import MultimodalAlignmentGuard

    class _MiniTensor:
        def __init__(self, arr):
            self.arr = np.asarray(arr)
            self.shape = self.arr.shape
            self.dtype = self.arr.dtype

        def __eq__(self, other):
            val = other.arr if isinstance(other, _MiniTensor) else other
            return _MiniTensor(self.arr == val)

        def __ne__(self, other):
            val = other.arr if isinstance(other, _MiniTensor) else other
            return _MiniTensor(self.arr != val)

        def __add__(self, other):
            val = other.arr if isinstance(other, _MiniTensor) else other
            return _MiniTensor(self.arr + val)

        def __rmul__(self, other):
            return _MiniTensor(other * self.arr)

        def __gt__(self, other):
            return _MiniTensor(self.arr > other)

        def __getitem__(self, idx):
            return _MiniTensor(self.arr[idx])

        def __len__(self):
            return len(self.arr)

        def __int__(self):
            return int(self.arr.item())

        def to(self, dtype):
            return _MiniTensor(self.arr.astype(dtype))

        def any(self, dim=None):
            return _MiniTensor(self.arr.any(axis=dim))

        def item(self):
            return self.arr.item()

        def nonzero(self):
            idx = np.flatnonzero(self.arr)
            return _MiniTensor(idx)

        def dim(self):
            return self.arr.ndim

        def cumsum(self, dim=1):
            return _MiniTensor(np.cumsum(self.arr, axis=dim))

        def sum(self, dim=None):
            return _MiniTensor(self.arr.sum(axis=dim))

        def max(self):
            return _MiniTensor(self.arr.max())

    class _FakeHandle:
        def __init__(self, owner):
            self.owner = owner

        def remove(self):
            self.owner._hook = None

    class TinyVL:
        def __init__(self):
            self.config = types.SimpleNamespace(image_token_id=99, video_token_id=None)
            self._modules = {"visual": object()}
            self._hook = None

        def get_image_features(self, *args, **kwargs):
            return None

        def register_forward_pre_hook(self, fn, with_kwargs=False):
            self._hook = fn
            return _FakeHandle(self)

        def __call__(self, *args, **kwargs):
            if self._hook is not None:
                self._hook(self, args, kwargs)
            return kwargs.get("input_ids")

    try:
        import torch as real_torch
        t_ctor = lambda x: real_torch.tensor(x)  # noqa: E731
        z_ctor = lambda s: real_torch.zeros(s, dtype=real_torch.long)  # noqa: E731
    except ImportError:
        fake_torch = types.ModuleType("torch")
        fake_torch.equal = lambda a, b: bool(np.array_equal(a.arr, b.arr))
        monkeypatch.setitem(sys.modules, "torch", fake_torch)
        t_ctor = lambda x: _MiniTensor(np.asarray(x, dtype=np.int64))  # noqa: E731
        z_ctor = lambda s: _MiniTensor(np.zeros(s, dtype=np.int64))  # noqa: E731

    model = TinyVL()
    guard = MultimodalAlignmentGuard(model)
    try:
        # 1) Shape mismatch (1,10) vs (1,9) -> must raise
        with pytest.raises(RuntimeError, match="shape"):
            model(input_ids=z_ctor((1, 10)), mm_token_type_ids=z_ctor((1, 9)))

        # 2) Missing mm_token_type_ids with pixel_values -> must raise
        with pytest.raises(RuntimeError, match="missing mm_token_type_ids"):
            model(input_ids=t_ctor([[1, 99, 2]]), pixel_values=z_ctor((1, 3, 4, 4)))

        # 3) Missing mm_token_type_ids when image placeholder is in input_ids -> must raise
        with pytest.raises(RuntimeError, match="missing mm_token_type_ids"):
            model(input_ids=t_ctor([[1, 99, 2]]))

        # 3b) Missing input_ids when pixel_values and mm_token_type_ids are provided -> must raise
        with pytest.raises(RuntimeError, match="missing input_ids"):
            model(input_ids=None, pixel_values=z_ctor((1, 3, 4, 4)), mm_token_type_ids=t_ctor([[0, 1, 0]]))

        # 4) Position shift -> must raise
        with pytest.raises(RuntimeError, match="disagree"):
            model(input_ids=t_ctor([[0, 99, 2]]), mm_token_type_ids=t_ctor([[1, 0, 0]]))

        # 5) Legitimate cached decode (single text token, no pixel_values, no types) -> allowed
        model(input_ids=t_ctor([[42]]))
        assert guard.stats()["skipped_cached_forwards"] == 1

        # 6) Valid left-padded multimodal forward -> checked
        model(
            input_ids=t_ctor([[0, 0, 99, 2]]),
            mm_token_type_ids=t_ctor([[0, 0, 1, 0]]),
            attention_mask=t_ctor([[0, 0, 1, 1]]),
        )
        st = guard.stats()
        assert st["checked_forwards"] == 1 and st["left_padded_rows"] == 1 and st["max_left_padding"] == 2
    finally:
        guard.remove()


def test_language_lora_excludes_vision_same_name_gate_proj(monkeypatch):
    from src.training.lora_language import parameter_identity

    try:
        import torch
        has_torch = True
    except ImportError:
        has_torch = False
        class _FakeLinear:
            pass
        fake_torch = types.ModuleType("torch")
        fake_torch.nn = types.SimpleNamespace(Linear=_FakeLinear)
        monkeypatch.setitem(sys.modules, "torch", fake_torch)
        torch = fake_torch

    if has_torch:
        class TinyBlock(torch.nn.Module):
            def __init__(self):
                super().__init__()
                self.mlp = torch.nn.Module()
                self.mlp.gate_proj = torch.nn.Linear(4, 4, bias=False)
                self.mlp.up_proj = torch.nn.Linear(4, 4, bias=False)
                self.mlp.down_proj = torch.nn.Linear(4, 4, bias=False)

        class TinyMultiModal(torch.nn.Module):
            def __init__(self):
                super().__init__()
                self.visual = torch.nn.Module()
                self.visual.blocks = torch.nn.ModuleList([TinyBlock()])
                self.language_model = torch.nn.Module()
                self.language_model.layers = torch.nn.ModuleList([TinyBlock()])
                self.config = types.SimpleNamespace(tie_word_embeddings=False)

            def forward(self, x):
                return x

        m = TinyMultiModal()
    else:
        class _FakeParam:
            def __init__(self, n, rg):
                self._n = n
                self.requires_grad = rg

            def numel(self):
                return self._n

        class _FakeModel:
            def named_modules(self):
                return [
                    ("visual.blocks.0.mlp.gate_proj", torch.nn.Linear()),
                    ("visual.blocks.0.mlp.up_proj", torch.nn.Linear()),
                    ("visual.merger.mlp.0", torch.nn.Linear()),
                    ("language_model.layers.0.mlp.gate_proj", torch.nn.Linear()),
                    ("language_model.layers.0.mlp.up_proj", torch.nn.Linear()),
                    ("language_model.layers.0.mlp.down_proj", torch.nn.Linear()),
                ]

            def named_parameters(self):
                return [
                    ("visual.blocks.0.mlp.gate_proj.weight", _FakeParam(16, False)),
                    ("language_model.layers.0.mlp.gate_proj.weight", _FakeParam(16, False)),
                    ("language_model.layers.0.mlp.gate_proj.lora_A.weight", _FakeParam(8, True)),
                    ("language_model.layers.0.mlp.gate_proj.lora_B.weight", _FakeParam(8, True)),
                ]

        m = _FakeModel()

    targets = language_lora_targets(m)
    assert all("language_model" in t for t in targets)
    assert all("visual" not in t for t in targets)
    assert "language_model.layers.0.mlp.gate_proj" in targets

    if has_torch:
        try:
            import peft  # noqa: F401
        except ImportError:
            return
        peft_model, sorted_targets, params = attach_language_lora(m, r=2, alpha=4)
        assert params["vision_frozen"] is True
        assert all("visual" not in name for name in params["trainable_names"])
        assert all("lora_" in name for name in params["trainable_names"])
        assert "language_model.layers.0.mlp.gate_proj" in sorted_targets
    else:
        ident = parameter_identity(m)
        assert ident["vision_frozen"] is True
        assert ident["trainable_tensors"] == 2
        assert all("lora_" in name and "visual" not in name for name in ident["trainable_names"])


def test_codex_review_blocking_regressions(tmp_path: Path, capsys):
    from scripts.run_cfgeo_probe import score_prediction
    from src.evaluation.harness import summarize as harness_summarize
    from src.evaluation.public_sources import sha256_file
    from src.training import registry
    from src.data.intergps_index import Geometry

    # Blocker 2: --strict --require-metadata rejects null cluster, missing reference, missing identity, completed=false
    a_bad, b_bad = tmp_path / "bad_a", tmp_path / "bad_b"
    for d in (a_bad, b_bad):
        cd = d / "test_original"
        cd.mkdir(parents=True)
        pf = cd / "predictions.jsonl"
        pf.write_text(json.dumps({"item": "test:0", "cluster": None, "correct": True}) + "\n", encoding="utf-8")
        (cd / "run_meta.json").write_text(
            json.dumps({"predictions_sha256": sha256_file(pf), "completed": False, "n_planned": 601}),
            encoding="utf-8",
        )
    assert cli_main(["score-probe", str(a_bad), str(b_bad), "--conditions", "test_original", "--strict", "--require-metadata"]) != 0

    # Even with valid cluster/reference, missing identity + completed=false must still fail
    for d in (a_bad, b_bad):
        cd = d / "test_original"
        pf = cd / "predictions.jsonl"
        pf.write_text(
            json.dumps({"item": "test:0", "cluster": "c0", "correct": True, "reference": {"answer": "5"}}) + "\n",
            encoding="utf-8",
        )
        (cd / "run_meta.json").write_text(
            json.dumps({"schema": "cfgeo-probe-run-meta-v1", "predictions_sha256": sha256_file(pf), "completed": False, "n_planned": 601}),
            encoding="utf-8",
        )
    assert cli_main(["score-probe", str(a_bad), str(b_bad), "--conditions", "test_original", "--strict", "--require-metadata"]) != 0

    # Blocker 3a: harness.summarize handles unknown verdicts (correct=None, infra_error=True) without TypeError
    s = harness_summarize([
        {"cluster": "c0", "protocol_ok": True, "format": 1.0, "budget_exhausted": False,
         "answer": {"extracted": "5", "correct": True, "infra_error": False}},
        {"cluster": "c1", "protocol_ok": True, "format": 1.0, "budget_exhausted": False,
         "answer": {"extracted": "6", "correct": None, "infra_error": True}},
    ])
    assert s["n"] == 2 and s["evaluated"] == 1 and s["verifier_errors"] == 1 and s["accuracy"] == 1.0

    # Blocker 3b: cf_k2 old_answer timeout does NOT pollute confirmed primary verdict
    class OldTimeoutVerifier:
        def __init__(self):
            self.calls = 0

        def verify_many(self, answers, refs):
            self.calls += 1
            if self.calls == 1:
                return [{"correct": True, "infra_error": False, "status": "ok"}]
            return [{"correct": None, "infra_error": True, "status": "verifier_timeout"}]

    k2_item = {"id": "test:0", "answer": "5", "cf": {"k2": {"answer": "10"}}}
    v = score_prediction("10", k2_item, "cf_k2", OldTimeoutVerifier())
    assert v["correct"] is True and v["infra_error"] is False and v["old_infra_error"] is True and v["old_answer_only"] is None

    # Blocker 3c: cf_original infra_error does NOT exclude valid cf_k1/cf_k2 pairs from both/k1_only/k2_only/neither
    a_cf, b_cf = tmp_path / "cf_a", tmp_path / "cf_b"
    for d in (a_cf, b_cf):
        for cname, rows in (
            ("cf_original", [
                {"item": "i0", "cluster": "c0", "correct": None, "infra_error": True, "status": "verifier_timeout"},
                {"item": "i1", "cluster": "c1", "correct": True, "infra_error": False},
            ]),
            ("cf_k1", [
                {"item": "i0", "cluster": "c0", "correct": True, "infra_error": False},
                {"item": "i1", "cluster": "c1", "correct": True, "infra_error": False},
            ]),
            ("cf_k2", [
                {"item": "i0", "cluster": "c0", "correct": True, "infra_error": False},
                {"item": "i1", "cluster": "c1", "correct": True, "infra_error": False},
            ]),
        ):
            cd = d / cname
            cd.mkdir(parents=True)
            (cd / "predictions.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    capsys.readouterr()
    assert cli_main(["score-probe", str(a_cf), str(b_cf), "--conditions", "cf_original,cf_k1,cf_k2"]) == 0
    cf_out = json.loads(capsys.readouterr().out)
    tr = cf_out["cf_transitions"]["model_a"]
    assert tr["n_evaluated"] == 2 and tr["both"] == 2 and tr["all3_evaluated"] == 1 and tr["all3"] == 1

    # Blocker 4: real spawn worker initializer failure raises VerifierPoolError immediately and trips TRL breaker on batch 1
    bad_verifier = AnswerVerifier(workers=1, timeout=5.0, worker_fn=_spawn_test_worker, initializer=_failing_spawn_initializer)
    try:
        with pytest.raises(VerifierPoolError, match="failed to initialize verifier pool"):
            bad_verifier.verify_many(["5"], ["5"])
        empty_geom = Geometry(original_id="o0", split="train", point_names=()).to_json()
        bank = RewardBank(
            {"perception_reward": "none"},
            {"answer": 1.0, "format": 0.05, "perception": 0.0},
            log_path=tmp_path / "init_fail_rollouts.jsonl",
            verifier=bad_verifier,
        )
        kw = {
            "reference_answer": ["5"], "sample_id": ["s0"], "original_id": ["o0"], "meta_source": ["s0"],
            "gold_reward": [json.dumps(["Length(A,B)=5"])], "neg_reward": [json.dumps([])], "geom_reward": [empty_geom],
            "gold_own": [json.dumps(["Length(A,B)=5"])], "neg_own": [json.dumps([])], "geom_own": [empty_geom],
        }
        with pytest.raises(RuntimeError, match="breaker tripped"):
            bank.answer_reward(["<perception>Length(A,B)=5</perception><think>t</think><answer>5</answer>"], **kw)
        diag = json.loads((tmp_path / "verifier_breaker.json").read_text(encoding="utf-8"))
        assert diag["reason"] == "verifier_pool_failure"
    finally:
        bad_verifier.close()

    # Blocker 5: real S4 registered run expectation rejects unverified/wrong local --model-path on first formal load
    reg = registry.load(ROOT / "configs" / "experiments" / "s4_runs_20261110.json", root=ROOT)
    exp = registry.expectation(reg, "rl_v5", 1)
    cfg = registry.resolve_registered(reg, "rl_v5", 1, ROOT)
    fake_local = tmp_path / "wrong_base_model"
    fake_local.mkdir()
    (fake_local / "config.json").write_text('{"model_type": "wrong"}', encoding="utf-8")
    (fake_local / "model.safetensors").write_bytes(b"FAKE")
    with pytest.raises(ValueError, match="Pinned local base model"):
        verify_pinned_local_model(fake_local, cfg, root=ROOT, registered=exp)


def test_codex_round2_blockers_closed(tmp_path: Path, capsys):
    import concurrent.futures as cf
    import hashlib
    from scripts.run_cfgeo_probe import score_prediction
    from src.evaluation.public_sources import sha256_file

    # Round-2 Blocker 1: extra model.safetensors shadowing pinned shards must be rejected
    fake_root = tmp_path / "repo"
    (fake_root / "shuffle_r1").mkdir(parents=True)
    mdir = tmp_path / "base_dir"
    mdir.mkdir()
    c_bytes = b'{"model_type":"qwen2_5_vl"}'
    s_bytes = b"SHARD_1_BYTES"
    (mdir / "config.json").write_bytes(c_bytes)
    (mdir / "model-00001-of-00001.safetensors").write_bytes(s_bytes)
    manifest = {
        "repo": "Qwen/Qwen2.5-VL-3B-Instruct",
        "revision": "66285546d2b821cf421d4f5eb2576359d3770cd3",
        "files": {
            "config.json": {
                "bytes": len(c_bytes),
                "git_blob_sha1": hashlib.sha1(f"blob {len(c_bytes)}\0".encode() + c_bytes).hexdigest(),
            },
            "model-00001-of-00001.safetensors": {
                "bytes": len(s_bytes),
                "sha256": hashlib.sha256(s_bytes).hexdigest(),
            },
        },
    }
    (fake_root / "shuffle_r1" / "model-identity.json").write_text(json.dumps(manifest), encoding="utf-8")
    cfg = {"model": {"id": manifest["repo"], "revision": manifest["revision"]}}
    # Exact 2 pinned files -> passes
    snap_ok = verify_pinned_local_model(mdir, cfg, root=fake_root, registered={"arm": "rl_v5"})
    assert snap_ok["snapshot_sha256"]
    # Add extra single-file model.safetensors that shadows sharded index in transformers -> rejected!
    (mdir / "model.safetensors").write_bytes(b"ROGUE_WEIGHTS")
    with pytest.raises(ValueError, match="unexpected extra model/config files"):
        verify_pinned_local_model(mdir, cfg, root=fake_root, registered={"arm": "rl_v5"})

    # Round-2 Blocker 2: single-field mutation matrix against a valid formal score-probe baseline
    def build_valid_pair(root_dir: Path, mut_a=None, mut_b=None):
        da, db = root_dir / "a", root_dir / "b"
        item_order = ["test:0"]
        items_sha = hashlib.sha256(json.dumps(item_order, separators=(",", ":")).encode()).hexdigest()
        h64 = "a" * 64
        for side, d, mut in (("a", da, mut_a), ("b", db, mut_b)):
            cd = d / "test_original"
            cd.mkdir(parents=True)
            pf = cd / "predictions.jsonl"
            pf.write_text(
                json.dumps({"item": "test:0", "cluster": "c0", "correct": True, "infra_error": False, "reference": {"answer": "5"}}) + "\n",
                encoding="utf-8",
            )
            meta = {
                "schema": "cfgeo-probe-run-meta-v1",
                "identity": {
                    "schema": "cfgeo-probe-run-meta-v1",
                    "probe_impl_version": "cfgeo-probe-v2-20261129",
                    "model_identity": {"kind": "remote", "repo_id": f"org/{side}", "requested_revision": "main", "resolved_revision": ("1" if side == "a" else "2") * 40},
                    "condition": "test_original",
                    "n_planned": 1,
                    "item_ids_sha256": items_sha,
                    "prompt_sha256": h64,
                    "decoding": {"do_sample": False, "batch_size": 32, "max_new_tokens": 1024, "min_pixels": 262144, "max_pixels": 1000000},
                    "verifier_version": "answer-verifier-v1-20261109",
                    "sources_sha256": {"test.parquet": h64},
                    "specs_sha256": {"eval_sets.json": h64},
                },
                "predictions_sha256": sha256_file(pf),
                "n_planned": 1,
                "n_evaluated": 1,
                "verifier_errors": 0,
                "completed": True,
            }
            if mut:
                mut(meta)
            (cd / "run_meta.json").write_text(json.dumps(meta), encoding="utf-8")
        return da, db

    da_ok, db_ok = build_valid_pair(tmp_path / "valid_meta")
    capsys.readouterr()
    assert cli_main(["score-probe", str(da_ok), str(db_ok), "--conditions", "test_original", "--strict", "--require-metadata"]) == 0
    ok_out = json.loads(capsys.readouterr().out)
    assert ok_out["test_original"]["protocol_verified"] is True

    mutations = [
        ("empty_model_id", lambda m: m["identity"].update(model_identity={}), lambda m: m["identity"].update(model_identity={})),
        ("empty_sources", lambda m: m["identity"].update(sources_sha256={}), lambda m: m["identity"].update(sources_sha256={})),
        ("empty_prompt_sha", lambda m: m["identity"].update(prompt_sha256=""), lambda m: m["identity"].update(prompt_sha256="")),
        ("cross_impl_ver", lambda m: m["identity"].update(probe_impl_version="v1"), lambda m: m["identity"].update(probe_impl_version="v2")),
    ]
    for name, ma, mb in mutations:
        da, db = build_valid_pair(tmp_path / f"mut_{name}", ma, mb)
        assert cli_main(["score-probe", str(da), str(db), "--conditions", "test_original", "--strict", "--require-metadata"]) != 0, name

    # Round-2 Blocker 3: mid-run BrokenProcessPool preserves completed verdicts and old-answer crash does not abort cf_k2
    class _StubPool:
        def __init__(self, outcomes):
            self._outcomes = list(outcomes)
            self._processes = {}

        def submit(self, fn, payload):
            fut = cf.Future()
            outcome = self._outcomes.pop(0)
            if isinstance(outcome, BaseException):
                fut.set_exception(outcome)
            else:
                fut.set_result(outcome)
            return fut

        def shutdown(self, wait=True, cancel_futures=False):
            pass

    av = AnswerVerifier(workers=1, timeout=5.0)
    av._pool = _StubPool([
        {"correct": True, "status": "ok"},
        cf.process.BrokenProcessPool("worker died mid-batch"),
    ])
    batch_res = av.verify_many(["5", "6"], ["5", "6"])
    assert batch_res[0]["correct"] is True and batch_res[0]["infra_error"] is False
    assert batch_res[1]["correct"] is None and batch_res[1]["infra_error"] is True and batch_res[1]["status"] == "verifier_crashed"
    assert av.restarts == 1

    # Primary cf_k2 confirmed True, then old-answer call hits BrokenProcessPool -> row still returns with primary intact
    av2 = AnswerVerifier(workers=1, timeout=5.0)
    pools = [
        _StubPool([{"correct": True, "status": "ok"}]),
        _StubPool([cf.process.BrokenProcessPool("old-answer worker died")]),
    ]
    av2._ensure = lambda: (setattr(av2, "_pool", pools.pop(0)) or av2._pool) if av2._pool is None else av2._pool
    k2_item = {"id": "test:0", "answer": "5", "cf": {"k2": {"answer": "10"}}}
    v = score_prediction("10", k2_item, "cf_k2", av2)
    assert v["correct"] is True and v["infra_error"] is False and v["old_infra_error"] is True and v["old_answer_only"] is None


def test_codex_round3_blockers_closed(tmp_path: Path):
    import hashlib
    from scripts.run_cfgeo_probe import local_model_fingerprint
    from src.evaluation.public_sources import sha256_file

    # Round-3 Blocker 1: cross-condition model identity mismatch within the same side (e.g. mixed cf_k1/cf_k2 commits)
    da, db = tmp_path / "mix_a", tmp_path / "mix_b"
    item_order = ["cf:0"]
    items_sha = hashlib.sha256(json.dumps(item_order, separators=(",", ":")).encode()).hexdigest()
    h64 = "c" * 64

    def write_cf_side(root_dir: Path, cond: str, commit_char: str, repo: str):
        cd = root_dir / cond
        cd.mkdir(parents=True, exist_ok=True)
        pf = cd / "predictions.jsonl"
        pf.write_text(
            json.dumps({"item": "cf:0", "cluster": "c0", "correct": True, "infra_error": False, "reference": {"answer": "5"}}) + "\n",
            encoding="utf-8",
        )
        meta = {
            "schema": "cfgeo-probe-run-meta-v1",
            "identity": {
                "schema": "cfgeo-probe-run-meta-v1",
                "probe_impl_version": "cfgeo-probe-v2-20261129",
                "model_identity": {"kind": "remote", "repo_id": repo, "requested_revision": "main", "resolved_revision": commit_char * 40},
                "condition": cond,
                "n_planned": 1,
                "item_ids_sha256": items_sha,
                "prompt_sha256": h64,
                "decoding": {"do_sample": False, "batch_size": 32, "max_new_tokens": 1024, "min_pixels": 262144, "max_pixels": 1000000},
                "verifier_version": "answer-verifier-v1-20261109",
                "sources_sha256": {"test.parquet": h64},
                "specs_sha256": {"eval_sets.json": h64},
            },
            "predictions_sha256": sha256_file(pf),
            "n_planned": 1,
            "n_evaluated": 1,
            "verifier_errors": 0,
            "completed": True,
        }
        (cd / "run_meta.json").write_text(json.dumps(meta), encoding="utf-8")

    # Side A mixes commit a...a (cf_k1) and commit b...b (cf_k2); Side B consistently uses commit d...d
    write_cf_side(da, "cf_k1", "a", "org/model_a")
    write_cf_side(da, "cf_k2", "b", "org/model_a")
    write_cf_side(db, "cf_k1", "d", "org/model_b")
    write_cf_side(db, "cf_k2", "d", "org/model_b")
    assert cli_main(["score-probe", str(da), str(db), "--conditions", "cf_k1,cf_k2", "--strict", "--require-metadata"]) != 0

    # When Side A is consistent across cf_k1 and cf_k2 (even though A != B), formal scoring succeeds
    write_cf_side(da, "cf_k2", "a", "org/model_a")
    assert cli_main(["score-probe", str(da), str(db), "--conditions", "cf_k1,cf_k2", "--strict", "--require-metadata"]) == 0

    # Round-3 Blocker 2: root chat_template.jinja and chat_templates/*.jinja are fingerprinted and blocked in formal S4
    fake_root = tmp_path / "repo_tpl"
    (fake_root / "shuffle_r1").mkdir(parents=True)
    mdir = tmp_path / "base_tpl"
    mdir.mkdir()
    c_bytes = b'{"model_type":"qwen2_5_vl"}'
    (mdir / "config.json").write_bytes(c_bytes)
    manifest = {
        "repo": "Qwen/Qwen2.5-VL-3B-Instruct",
        "revision": "66285546d2b821cf421d4f5eb2576359d3770cd3",
        "files": {
            "config.json": {
                "bytes": len(c_bytes),
                "git_blob_sha1": hashlib.sha1(f"blob {len(c_bytes)}\0".encode() + c_bytes).hexdigest(),
            },
        },
    }
    (fake_root / "shuffle_r1" / "model-identity.json").write_text(json.dumps(manifest), encoding="utf-8")
    cfg = {"model": {"id": manifest["repo"], "revision": manifest["revision"]}}

    fp0_probe = local_model_fingerprint(mdir)["snapshot_sha256"]
    fp0_train = local_model_snapshot_identity(mdir)["snapshot_sha256"]
    assert verify_pinned_local_model(mdir, cfg, root=fake_root, registered={"arm": "rl_v5"})

    # Add chat_templates/alternate.jinja -> changes both fingerprints and fails formal S4 verification
    (mdir / "chat_templates").mkdir()
    (mdir / "chat_templates" / "alternate.jinja").write_text("{{ messages }}", encoding="utf-8")
    fp1_probe = local_model_fingerprint(mdir)["snapshot_sha256"]
    fp1_train = local_model_snapshot_identity(mdir)["snapshot_sha256"]
    assert fp1_probe != fp0_probe and fp1_train != fp0_train
    assert "chat_templates/alternate.jinja" in local_model_fingerprint(mdir)["files"]
    with pytest.raises(ValueError, match="unexpected extra model/config files"):
        verify_pinned_local_model(mdir, cfg, root=fake_root, registered={"arm": "rl_v5"})

    # Remove subdir template and test root chat_template.jinja -> also changes fingerprints and fails formal S4
    (mdir / "chat_templates" / "alternate.jinja").unlink()
    (mdir / "chat_template.jinja").write_text("{{ messages }}", encoding="utf-8")
    fp2_probe = local_model_fingerprint(mdir)["snapshot_sha256"]
    fp2_train = local_model_snapshot_identity(mdir)["snapshot_sha256"]
    assert fp2_probe != fp0_probe and fp2_train != fp0_train
    assert "chat_template.jinja" in local_model_fingerprint(mdir)["files"]
    with pytest.raises(ValueError, match="unexpected extra model/config files"):
        verify_pinned_local_model(mdir, cfg, root=fake_root, registered={"arm": "rl_v5"})
