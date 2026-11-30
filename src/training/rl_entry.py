"""Unified protocol-v3 GRPO entry (all arms): data gates -> model -> rewards -> TRL.

One code path serves every arm; arms differ only through the resolved config
(``src/training/rl_config.py``). Runtime choices that do not change the
algorithm (generation backend, frozen-ViT cache) come from a frozen runtime file
written by preflight and are recorded in the run identity.
"""
import hashlib
import json
import math
import os
import subprocess
import sys
import time
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from src.rewards.perception_v5 import V5Config
from src.training.lora_language import attach_language_lora, parameter_identity
from src.training.multimodal_guard import MultimodalAlignmentGuard, left_pad_processor
from src.training.rl_config import canonical_sha256
from src.training.rl_data import build_items, load_training_rows, prompt_length_report
from src.training.rl_rewards import RewardBank

ROOT = Path(__file__).resolve().parents[2]
IDENTITY_SCHEMA = "rl-run-identity-v1"
CHECKPOINT_MANIFEST = "checkpoint_manifest.json"
DEFAULT_RUNTIME = {"generation_backend": "hf", "vllm_gpu_memory_utilization": 0.3, "vllm_max_model_length": 4096,
                   "vision_cache": False, "per_device_train_batch_size": None, "gradient_checkpointing": None,
                   "source": "default (no preflight decision file)"}
# Runtime keys only change memory/speed, never the optimisation problem: per_device_train_batch_size
# re-splits the same 64 completions per step (DAPO normalises over the whole accumulated batch).
ALGORITHM_NEUTRAL_RUNTIME_KEYS = {"generation_backend", "vllm_gpu_memory_utilization", "vllm_max_model_length",
                                  "vision_cache", "per_device_train_batch_size", "gradient_checkpointing"}
# provenance fields a frozen runtime file may carry; they are recorded, never applied
RUNTIME_META_KEYS = {"source", "measured", "notes", "decided_utc", "rationale", "gpu", "torch_backend",
                     "env_lock_sha256", "schema"}
SOURCE_FILES = [
    "src/rewards/answer.py", "src/rewards/attacks.py", "src/rewards/claims.py", "src/rewards/geometry_oracle.py",
    "src/rewards/perception_v5.py", "src/training/hf_compat.py", "src/training/lora_language.py",
    "src/training/multimodal_guard.py", "src/training/protocol_v3.py", "src/training/rl_config.py",
    "src/training/rl_data.py",
    "src/training/rl_entry.py", "src/training/rl_rewards.py", "src/training/vision_cache.py",
    "src/training/vllm_guard.py", "src/training/registry.py",
    "src/data/approved_training_inputs.py", "src/data/intergps_index.py", "src/data/perception_v4.py",
    "src/data/geometry_expressions.py", "src/data/geometry_model_serialization.py",
    "src/training/perception_reward_v4.py", "scripts/training/math_verify_v3_strict_worker.py",
    "scripts/training/math_verify_pilot_worker.py",
]
PACKAGES = ["torch", "transformers", "trl", "peft", "accelerate", "datasets", "math-verify", "sympy", "vllm", "pillow"]
NON_FINITE_KEYS = ("loss", "grad_norm")


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 22), b""):
            digest.update(block)
    return digest.hexdigest()


def package_versions():
    out = {}
    for name in PACKAGES:
        try:
            out[name] = version(name)
        except PackageNotFoundError:
            out[name] = None
    return out


def git_commit():
    if os.environ.get("P3_GIT_COMMIT"):
        return os.environ["P3_GIT_COMMIT"]
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, timeout=10,
                              check=True).stdout.strip()
    except Exception:
        return None


def non_finite(logs):
    """Logged loss / grad-norm values that are NaN or infinite (a pre-registered stop condition, S4 section 7)."""
    out = {}
    for key in NON_FINITE_KEYS:
        value = (logs or {}).get(key)
        if isinstance(value, (int, float)) and not math.isfinite(value):
            out[key] = value
    return out


def load_runtime(path):
    if not path:
        return dict(DEFAULT_RUNTIME)
    runtime = json.loads(Path(path).read_text(encoding="utf-8"))
    if runtime.get("generation_backend") not in {"hf", "vllm"}:
        raise ValueError("runtime generation_backend must be hf or vllm")
    return {**DEFAULT_RUNTIME, **runtime}


def apply_runtime(config, runtime):
    """Apply algorithm-neutral runtime choices (micro-batch split) to a resolved config."""
    micro = runtime.get("per_device_train_batch_size")
    if micro and not config.get("smoke", {}).get("per_device_train_batch_size"):
        train = config["train"]
        completions = train["prompts_per_step"] * train["num_generations"]
        if completions % int(micro):
            raise ValueError(f"runtime per_device_train_batch_size={micro} does not divide {completions} completions/step")
        train["per_device_train_batch_size"] = int(micro)
        train["gradient_accumulation_steps"] = completions // int(micro)
        train["generation_batch_size"] = completions
    return config


def finalize_budget(config, n_rows):
    train = config["train"]
    rows = min(n_rows, config.get("smoke", {}).get("limit_rows", n_rows))
    train["max_steps"] = config.get("smoke", {}).get("max_steps") or math.floor(train["epochs"] * rows / train["prompts_per_step"])
    config["config_sha256"] = canonical_sha256({k: v for k, v in config.items() if k != "config_sha256"})
    return config


def grpo_args(config, runtime, output_dir, cuda, weights):
    from trl import GRPOConfig

    t = config["train"]
    checkpointing = runtime.get("gradient_checkpointing")
    checkpointing = bool(cuda) if checkpointing is None else bool(checkpointing)
    options = dict(
        output_dir=str(output_dir), max_steps=t["max_steps"], learning_rate=t["learning_rate"],
        lr_scheduler_type=t["lr_scheduler_type"], warmup_steps=t["warmup_steps"], max_grad_norm=t["max_grad_norm"],
        per_device_train_batch_size=t["per_device_train_batch_size"],
        gradient_accumulation_steps=t["gradient_accumulation_steps"], num_generations=t["num_generations"],
        generation_batch_size=t["generation_batch_size"], max_completion_length=t["max_completion_length"],
        temperature=t["temperature"], top_p=t["top_p"], beta=t["beta"], loss_type=t["loss_type"],
        epsilon=t["epsilon"], epsilon_high=t["epsilon_high"], scale_rewards=t["scale_rewards"],
        mask_truncated_completions=t["mask_truncated_completions"], reward_weights=weights,
        num_iterations=1, disable_dropout=True, bf16=bool(cuda), use_cpu=not cuda,
        gradient_checkpointing=checkpointing, gradient_checkpointing_kwargs={"use_reentrant": False},
        logging_steps=t["logging_steps"], save_strategy="steps", save_steps=t["save_steps"], save_only_model=False,
        # log a NaN/inf loss as it is (the default replaces it by the running mean) so the stop condition sees it
        logging_nan_inf_filter=False,
        seed=config["seed"], data_seed=config["seed"], report_to="none", remove_unused_columns=False,
        log_completions=False, dataloader_num_workers=0,
        use_vllm=runtime["generation_backend"] == "vllm",
    )
    if options["use_vllm"]:
        options.update(vllm_mode="colocate", vllm_gpu_memory_utilization=runtime["vllm_gpu_memory_utilization"],
                       vllm_max_model_length=runtime["vllm_max_model_length"])
        # D41: token-level truncated IS. TRL's default (sequence_mask, cap 3) multiplies per-token ratios over the
        # whole completion; under the measured bf16 vLLM/HF mismatch that weighted sequences by 0.29-0.55 on
        # average in preflight, shrinking and length-biasing every update. The setting lives in the experiment
        # config (part of config_sha256), not in the runtime file: it changes the optimisation.
        options.update(vllm_importance_sampling_correction=True,
                       vllm_importance_sampling_mode=t["vllm_importance_sampling_mode"],
                       vllm_importance_sampling_clip_max=t["vllm_importance_sampling_clip_max"])
    return GRPOConfig(**options)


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


def local_model_snapshot_identity(model_path):
    """Deterministic byte/SHA-256 fingerprint of a local model/processor snapshot directory (including templates)."""
    root = Path(model_path)
    if not root.is_dir():
        raise ValueError(f"model_path must be an existing directory: {model_path}")
    matched = set()
    for pattern in LOCAL_MODEL_PATTERNS:
        for path in root.rglob(pattern):
            if not path.is_file():
                continue
            rel_parts = path.relative_to(root).parts
            if any(part in (".git", "__pycache__") for part in rel_parts):
                continue
            matched.add(path)
    files = {
        p.relative_to(root).as_posix(): {"bytes": p.stat().st_size, "sha256": sha256_file(p)}
        for p in sorted(matched, key=lambda x: x.relative_to(root).as_posix())
    }
    if not files:
        raise ValueError(f"model_path contains no recognized model/processor files: {model_path}")
    return {"snapshot_sha256": canonical_sha256(files), "files": files}


def _git_blob_sha1(path):
    content = Path(path).read_bytes()
    return hashlib.sha1(f"blob {len(content)}\0".encode("ascii") + content).hexdigest()


def verify_pinned_local_model(model_path, config, root=ROOT, registered=None):
    """Fail-closed verification of a local --model-path for registered formal runs."""
    snap = local_model_snapshot_identity(model_path)
    expected_snap = (registered or {}).get("model_local_snapshot_sha256")
    if expected_snap:
        if snap["snapshot_sha256"] != expected_snap:
            raise ValueError(
                f"Local model snapshot digest mismatch for registered run: "
                f"got {snap['snapshot_sha256']}, expected {expected_snap}"
            )
        return snap

    pinned_path = Path(root) / "shuffle_r1" / "model-identity.json"
    if not pinned_path.is_file():
        raise ValueError(
            "Registered formal run with --model-path requires model_local_snapshot_sha256 or "
            "a committed shuffle_r1/model-identity.json manifest."
        )
    manifest = json.loads(pinned_path.read_text(encoding="utf-8"))
    model_cfg = config["model"]
    if manifest.get("repo") != model_cfg["id"] or manifest.get("revision") != model_cfg["revision"]:
        raise ValueError(
            f"No pinned local model manifest matches registered base {model_cfg['id']}@{model_cfg['revision']}; "
            "refusing unverified --model-path override."
        )
    base_dir = Path(model_path)
    expected_names = set(manifest["files"])
    actual_names = set(snap["files"])
    extra_names = sorted(actual_names - expected_names)
    if extra_names:
        raise ValueError(
            f"Pinned local base model directory contains unexpected extra model/config files that could shadow "
            f"pinned weights or processor config: {extra_names}"
        )
    for name, expected in manifest["files"].items():
        fp = base_dir / name
        if not fp.is_file() or fp.stat().st_size != int(expected["bytes"]):
            raise ValueError(f"Pinned local base model file missing or size mismatch: {name}")
        if "sha256" in expected:
            ok = sha256_file(fp) == expected["sha256"]
        else:
            ok = _git_blob_sha1(fp) == expected["git_blob_sha1"]
        if not ok:
            raise ValueError(f"Pinned local base model file digest mismatch: {name}")
    return snap


def load_model_and_processor(config, model_path=None, cuda=True, expected_local_snapshot_sha256=None,
                             verify_registered=False, root=ROOT, registered=None):
    m = config["model"]
    if model_path:
        if verify_registered:
            verify_pinned_local_model(model_path, config, root=root, registered=registered)
        else:
            snap = local_model_snapshot_identity(model_path)
            if expected_local_snapshot_sha256 and snap["snapshot_sha256"] != expected_local_snapshot_sha256:
                raise ValueError(
                    f"Local model snapshot digest mismatch for {model_path}: "
                    f"got {snap['snapshot_sha256']}, expected {expected_local_snapshot_sha256}"
                )
    import torch
    from transformers import AutoProcessor

    from src.training.hf_compat import vision_model_class

    source = model_path or m["id"]
    kwargs = {"local_files_only": True} if model_path else {"revision": m["revision"]}
    processor = AutoProcessor.from_pretrained(source, max_pixels=m["max_pixels"], min_pixels=m["min_pixels"], **kwargs)
    model = vision_model_class().from_pretrained(source, dtype=torch.bfloat16 if cuda else torch.float32,
                                                 attn_implementation=m["attn_implementation"], **kwargs)
    return model, processor


def data_sha256(config, root):
    data = config["data"]
    return {
        "manifest": sha256_file(root / data["manifest"]),
        "train_file": sha256_file((root / data["manifest"]).parent / data["train_file"]),
        "intergps_annotations": sha256_file(root / data["intergps_annotations"]),
    }


def checkpoint_files(folder, max_steps):
    """Check the layout produced by the single-device PEFT Trainer."""
    if not folder.name.startswith("checkpoint-") or not folder.name[11:].isdigit():
        raise ValueError(f"Expected a checkpoint-<step> directory: {folder}")
    step = int(folder.name[11:])
    required = {"adapter_config.json", "optimizer.pt", "scheduler.pt", "rng_state.pth",
                "trainer_state.json", "run_identity.json"}
    weights = {name for name in ("adapter_model.safetensors", "adapter_model.bin")
               if (folder / name).is_file()}
    if len(weights) != 1:
        raise ValueError(f"Expected exactly one PEFT adapter weight file in {folder}")
    files = required | weights
    missing = sorted(name for name in files if not (folder / name).is_file() or not (folder / name).stat().st_size)
    if missing:
        raise ValueError(f"Incomplete checkpoint {folder}: missing or empty {missing}")
    state = json.loads((folder / "trainer_state.json").read_text(encoding="utf-8"))
    if not 0 < step <= max_steps or state.get("global_step") != step or state.get("max_steps") != max_steps:
        raise ValueError(f"Checkpoint step or budget mismatch: {folder}")
    return files


def validate_resume_checkpoint(folder, max_steps):
    files = checkpoint_files(folder, max_steps)
    identity = json.loads((folder / "run_identity.json").read_text(encoding="utf-8"))
    manifest = folder / CHECKPOINT_MANIFEST
    if identity.get("checkpoint_payload_manifest") and not manifest.is_file():
        raise ValueError(f"Missing checkpoint payload manifest: {folder}")
    if manifest.exists():
        expected = json.loads(manifest.read_text(encoding="utf-8"))
        actual = {name: sha256_file(folder / name) for name in sorted(files)}
        if expected != actual:
            raise ValueError(f"Checkpoint payload checksum mismatch: {folder}")
    return identity


def run(config, root=ROOT, runtime=None, model_path=None, resume=None, model=None, processor=None,
        extra_reward_funcs=None, registered=None):
    """``registered``: the expectation from ``src.training.registry.expectation`` for a formal (registered) run; the
    run stops before loading the model unless config, data, row count and GPU match it."""
    import torch
    from datasets import Dataset
    from transformers import TrainerCallback, set_seed
    from trl import GRPOTrainer

    root = Path(root)
    runtime = dict(runtime or DEFAULT_RUNTIME)
    cuda = torch.cuda.is_available()
    if not cuda and not config.get("smoke"):
        raise RuntimeError("Formal runs require CUDA; CPU is allowed for smoke configs only")
    if cuda and torch.cuda.device_count() != 1:
        raise RuntimeError("Exactly one visible GPU is supported")
    set_seed(config["seed"])
    rows, index = load_training_rows(config, root)
    unknown = set(runtime) - ALGORITHM_NEUTRAL_RUNTIME_KEYS - RUNTIME_META_KEYS
    if unknown:
        raise ValueError(f"runtime file has keys that could change the algorithm: {sorted(unknown)}")
    apply_runtime(config, runtime)
    finalize_budget(config, len(rows))
    data_hashes = data_sha256(config, root)
    registration = None
    if registered is not None:
        from src.training.registry import check

        gpu_name = torch.cuda.get_device_name(0) if cuda else None
        problems = check(registered, config, data_hashes, len(rows), gpu_name)
        if problems:
            raise ValueError("run does not match its registration (%s): %s" % (registered.get("registry"),
                                                                              "; ".join(problems)))
        registration = dict(registered, gpu_name_seen=gpu_name, matched=True)
        print(json.dumps({"event": "registration_matched", **registration}), flush=True)
    out = Path(config["output_dir"])
    if not out.is_absolute():
        out = root / out
    out.mkdir(parents=True, exist_ok=True)
    local_snapshot = None
    if model_path:
        if registered is not None:
            local_snapshot = verify_pinned_local_model(model_path, config, root=root, registered=registered)
        else:
            local_snapshot = local_model_snapshot_identity(model_path)
    prior = None
    if resume:
        prior = validate_resume_checkpoint(Path(resume), config["train"]["max_steps"])
        if local_snapshot is not None:
            prior_snap = prior.get("model_local_snapshot_sha256")
            if prior.get("model_local_path") and not prior_snap:
                raise ValueError("Legacy checkpoint lacks model_local_snapshot_sha256; cannot verify local resume")
            if prior_snap and prior_snap != local_snapshot["snapshot_sha256"]:
                raise ValueError(
                    "Checkpoint model_local_snapshot_sha256 mismatch; local model files changed under the same path"
                )
    if model is None or processor is None:
        model, processor = load_model_and_processor(
            config,
            model_path,
            cuda,
            expected_local_snapshot_sha256=(registered or {}).get("model_local_snapshot_sha256") if local_snapshot else None,
            verify_registered=(registered is not None),
            root=root,
            registered=registered,
        )
    left_pad_processor(processor)  # TRL's scoring pass relies on the processor default (D33)
    items, mapping = build_items(config, rows, index, root)
    prompt_report = prompt_length_report(items, processor, config["train"]["max_prompt_tokens"])
    grid_report = None
    if runtime["generation_backend"] == "vllm":  # S3 design section 8: vLLM cannot take our max_pixels
        from src.training.vllm_guard import check_training_images

        grid_report = check_training_images(items, config, model_path)
    lora = config["lora"]
    model, targets, params = attach_language_lora(model, lora["r"], lora["alpha"], lora["dropout"])
    cache = None
    if runtime.get("vision_cache") and config["arm"]["train_with_image"]:
        from src.training.vision_cache import FrozenVisionCache

        cache = FrozenVisionCache(model)
    identity = {
        "schema": IDENTITY_SCHEMA,
        "checkpoint_payload_manifest": CHECKPOINT_MANIFEST,
        "config_sha256": config["config_sha256"],
        "config": config,
        "runtime": {k: v for k, v in runtime.items() if k not in {"measured", "notes"}},
        "versions": package_versions(),
        "git_commit": git_commit(),
        "source_sha256": {p: sha256_file(ROOT / p) for p in SOURCE_FILES if (ROOT / p).is_file()},
        "data_sha256": data_hashes,
        "rows": len(rows),
        "placebo_mapping_sha256": canonical_sha256(mapping),
        "prompt_report": prompt_report,
        "lora_targets_sha256": canonical_sha256(targets),
        "parameters": {k: v for k, v in params.items() if k != "trainable_names"},
        "model_source": f"local:{local_snapshot['snapshot_sha256']}" if local_snapshot else f"{config['model']['id']}@{config['model']['revision']}",
        "model_config_ref": f"{config['model']['id']}@{config['model']['revision']}",
        "model_local_path": str(model_path) if model_path else None,
        "model_local_snapshot_sha256": local_snapshot["snapshot_sha256"] if local_snapshot else None,
        "model_local_snapshot": local_snapshot,
    }
    identity_path = out / "run_identity.json"
    if prior is not None:
        changed = [k for k in identity if k != "git_commit" and prior.get(k) != identity[k]]
        if changed:
            raise ValueError(f"Checkpoint identity mismatch in {changed}; start a new output directory")
    elif list(out.glob("checkpoint-*")):
        raise ValueError("Output directory already has checkpoints; pass --resume or use a new output directory")
    identity_path.write_text(json.dumps(identity, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "trainable_parameters.json").write_text(json.dumps(params, indent=2), encoding="utf-8")

    weights = {"answer": config["rewards"]["answer_weight"], "format": config["rewards"]["format_weight"],
               "perception": config["arm"]["perception_weight"]}
    from src.rewards.answer import AnswerVerifier

    bank = RewardBank(config["arm"], weights, V5Config.from_dict(config["perception_v5"]), out / "rollouts.jsonl",
                      AnswerVerifier(config["rewards"]["verifier_workers"], config["rewards"]["verifier_timeout"]),
                      run_meta={"arm": config["arm"]["name"], "seed": config["seed"], "run": config["run_name"]},
                      protocol=config["protocol"])
    reward_funcs = bank.reward_funcs() + list(extra_reward_funcs or [])
    reward_weights = bank.reward_weights() + [1.0] * len(extra_reward_funcs or [])

    class IdentityCallback(TrainerCallback):
        def on_save(self, args, state, control, **kwargs):
            folder = Path(args.output_dir) / f"checkpoint-{state.global_step}"
            target = folder / "run_identity.json"
            target.write_text(json.dumps(identity, ensure_ascii=False, indent=2), encoding="utf-8")
            files = checkpoint_files(folder, config["train"]["max_steps"])
            pending = folder / (CHECKPOINT_MANIFEST + ".tmp")
            pending.write_text(json.dumps({name: sha256_file(folder / name) for name in sorted(files)}, indent=2),
                               encoding="utf-8")
            pending.replace(folder / CHECKPOINT_MANIFEST)
            print(json.dumps({"event": "checkpoint_saved", "step": state.global_step, "path": str(folder),
                              "config_sha256": config["config_sha256"]}), flush=True)

    class ProgressCallback(TrainerCallback):
        def on_log(self, args, state, control, logs=None, **kwargs):
            keep = {k: round(v, 4) if isinstance(v, float) else v for k, v in (logs or {}).items()
                    if k.startswith(("p3/", "reward", "kl", "loss", "completions/", "entropy", "step_time", "grad_norm"))}
            print(json.dumps({"event": "train_log", "step": state.global_step, "max_steps": state.max_steps, **keep}),
                  flush=True)

    class NonFiniteStop(TrainerCallback):
        """Stop at the first NaN/inf loss or grad norm, before the next checkpoint and before ``final/`` is written."""

        def on_log(self, args, state, control, logs=None, **kwargs):
            bad = non_finite(logs)
            if bad:
                raise FloatingPointError("non-finite %s at step %d; the run stops (S4 pre-registration, section 7)"
                                         % (bad, state.global_step))

    trainer = GRPOTrainer(model=model, args=grpo_args(config, runtime, out, cuda, reward_weights),
                          train_dataset=Dataset.from_list(items), processing_class=processor,
                          reward_funcs=reward_funcs, callbacks=[IdentityCallback(), ProgressCallback(), NonFiniteStop()])
    parameter_identity(trainer.model)
    guard = MultimodalAlignmentGuard(trainer.model)
    started = time.time()
    try:
        trainer.train(resume_from_checkpoint=resume)
    finally:
        bank.close()
        guard.remove()
        # written on failure too, so a stopped run still shows its last logged steps
        (out / "log_history.json").write_text(json.dumps(trainer.state.log_history, indent=1), encoding="utf-8")
    if trainer.state.global_step != config["train"]["max_steps"]:
        raise RuntimeError(f"Training stopped at step {trainer.state.global_step}; "
                           f"expected {config['train']['max_steps']} before publishing final")
    trainer.save_model(str(out / "final"))
    processor.save_pretrained(str(out / "final"))
    summary = {
        "run": config["run_name"],
        "config_sha256": config["config_sha256"],
        "global_step": trainer.state.global_step,
        "max_steps": config["train"]["max_steps"],
        "wall_seconds": time.time() - started,
        "peak_gpu_memory_gb": (torch.cuda.max_memory_allocated() / 1e9) if cuda else None,
        "vision_cache": cache.stats() if cache else None,
        "mm_alignment": guard.stats(),
        "vllm_image_grid": grid_report,
        "generation_backend": runtime["generation_backend"],
        "registration": registration,
        "python": sys.version.split()[0],
    }
    (out / "train_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps({"event": "train_done", **summary}), flush=True)
    return summary


__all__ = ["ALGORITHM_NEUTRAL_RUNTIME_KEYS", "DEFAULT_RUNTIME", "NON_FINITE_KEYS", "RUNTIME_META_KEYS", "apply_runtime",
           "data_sha256", "finalize_budget", "grpo_args", "load_model_and_processor", "load_runtime",
           "local_model_snapshot_identity", "non_finite", "run", "verify_pinned_local_model"]
