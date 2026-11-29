"""Unified CLI entrypoint (``vlm-geo``) for vlm-perception-reward-rl.

All paths default to portable repository-relative locations or environment overrides
(``VLM_GEO_DATA_DIR``, ``VLM_GEO_OUTPUT_DIR``, ``HF_ENDPOINT``) with zero hardcoded
local/cloud paths.
"""
from __future__ import annotations

import argparse
import importlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

FORBIDDEN_PATTERNS = [
    re.compile(r"/home/xde10", re.I),
    re.compile(r"/content/"),
    re.compile(r"mydrive:", re.I),
    re.compile(r"p1drive:", re.I),
    re.compile(r"ColabProjects", re.I),
    re.compile(r"[A-Za-z0-9._%+-]+@gmail\.com", re.I),
]

SCAN_SUFFIXES = {".py", ".json", ".yaml", ".yml", ".sh", ".md", ".txt", ".toml"}


def default_data_dir() -> Path:
    return Path(os.environ.get("VLM_GEO_DATA_DIR", str(ROOT / "data"))).resolve()


def default_output_dir() -> Path:
    return Path(os.environ.get("VLM_GEO_OUTPUT_DIR", str(ROOT / "outputs"))).resolve()


def check_hardcodes(repo: Path) -> list[str]:
    violations: list[str] = []
    scan_roots = ["src", "scripts", "configs", "shuffle_r1", "docs", "requirements"]
    root_files = ["README.md", "README.zh-CN.md", "AGENTS.md", "pyproject.toml"]
    candidates: list[Path] = [repo / f for f in root_files if (repo / f).is_file()]
    for folder in scan_roots:
        base = repo / folder
        if base.is_dir():
            for p in base.rglob("*"):
                if p.is_file() and p.suffix in SCAN_SUFFIXES and "__pycache__" not in p.parts:
                    candidates.append(p)
    for path in sorted(candidates):
        if path.name == "cli.py":
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for lineno, line in enumerate(text.splitlines(), 1):
            for pat in FORBIDDEN_PATTERNS:
                if pat.search(line):
                    violations.append(f"{path.relative_to(repo).as_posix()}:{lineno}: matched {pat.pattern!r}")
    return violations


def cmd_doctor(_args: argparse.Namespace) -> int:
    core_modules = [
        "src.rewards.claims",
        "src.rewards.geometry_oracle",
        "src.rewards.perception_v5",
        "src.evaluation.cfgeo",
        "src.evaluation.stats",
        "src.training.protocol_v3",
        "src.training.lora_language",
        "src.training.rl_config",
    ]
    import_errors = []
    for mod in core_modules:
        try:
            importlib.import_module(mod)
        except Exception as exc:
            import_errors.append(f"{mod}: {exc}")

    required_configs = [
        "configs/evaluation/cfgeo.json",
        "configs/evaluation/eval_sets.json",
        "configs/experiments/arms.json",
        "configs/experiments/rl_v3.json",
        "configs/experiments/rl_v3_p1_20261110.json",
        "configs/experiments/runtime_frozen_20261109.json",
        "configs/experiments/s4_runs_20261110.json",
        "shuffle_r1/split_manifest.json",
        "shuffle_r1/model-identity.json",
    ]
    config_errors = []
    for rel in required_configs:
        p = ROOT / rel
        if not p.is_file():
            config_errors.append(f"missing {rel}")
        else:
            try:
                json.loads(p.read_text(encoding="utf-8"))
            except Exception as exc:
                config_errors.append(f"invalid JSON {rel}: {exc}")

    hardcodes = check_hardcodes(ROOT)

    gpu_info = {"available": False, "device": None}
    try:
        import torch  # type: ignore

        if torch.cuda.is_available():
            gpu_info = {"available": True, "device": torch.cuda.get_device_name(0)}
    except Exception:
        pass

    data_dir = default_data_dir()
    report = {
        "python": sys.version.split()[0],
        "repo_root": str(ROOT),
        "data_dir": str(data_dir),
        "output_dir": str(default_output_dir()),
        "gpu": gpu_info,
        "core_imports_ok": not import_errors,
        "configs_ok": not config_errors,
        "zero_hardcodes_ok": not hardcodes,
        "shuffle_r1_bundle_present": (ROOT / "shuffle_r1" / "source.bundle").is_file(),
        "geometry3k_local_present": (data_dir / "project3_sources" / "geometry3k" / "data" / "test-00000-of-00001.parquet").is_file(),
    }
    if import_errors:
        report["import_errors"] = import_errors
    if config_errors:
        report["config_errors"] = config_errors
    if hardcodes:
        report["hardcode_violations"] = hardcodes[:20]

    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if (not import_errors and not config_errors and not hardcodes) else 1


def cmd_score_probe(args: argparse.Namespace) -> int:
    from src.evaluation.stats import align, mcnemar_exact, paired_ratio

    dir_a, dir_b = Path(args.dir_a), Path(args.dir_b)
    conditions = [c.strip() for c in args.conditions.split(",") if c.strip()]
    summary = {}
    for cond in conditions:
        pa = dir_a / cond / "predictions.jsonl"
        pb = dir_b / cond / "predictions.jsonl"
        if not pa.is_file() or not pb.is_file():
            continue
        rows_a = {r["item"]: r for r in (json.loads(x) for x in pa.read_text(encoding="utf-8").splitlines() if x.strip())}
        rows_b = {r["item"]: r for r in (json.loads(x) for x in pb.read_text(encoding="utf-8").splitlines() if x.strip())}
        map_a = {k: (1.0 if v["correct"] else 0.0, 1.0, v["cluster"]) for k, v in rows_a.items()}
        map_b = {k: (1.0 if v["correct"] else 0.0, 1.0, v["cluster"]) for k, v in rows_b.items()}
        na, da, nb, db, cl = align(map_a, map_b)
        pr = paired_ratio(na, da, nb, db, cl)
        items = sorted(map_a)
        mc = mcnemar_exact([rows_a[i]["correct"] for i in items], [rows_b[i]["correct"] for i in items])
        summary[cond] = {
            "n": len(items),
            "acc_a": round(pr["a"], 6),
            "acc_b": round(pr["b"], 6),
            "diff_a_minus_b": round(pr["estimate"], 6),
            "cluster_ci95": [round(x, 6) for x in pr["ci95"]],
            "cluster_perm_p": round(pr["p_value"], 6),
            "mcnemar": {**mc, "p_value": round(mc["p_value"], 6)},
        }
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


def cmd_eval_probe(args: argparse.Namespace, extra: list[str]) -> int:
    cmd = [sys.executable, str(ROOT / "scripts" / "run_cfgeo_probe.py"), *extra]
    return subprocess.call(cmd, cwd=ROOT)


def cmd_train_v3(args: argparse.Namespace, extra: list[str]) -> int:
    cmd = [sys.executable, "-m", "scripts.training.train_rl", *extra]
    return subprocess.call(cmd, cwd=ROOT)


def cmd_shuffle(subcmd: str, extra: list[str]) -> int:
    cmd = [sys.executable, str(ROOT / "shuffle_r1" / "run.py"), subcmd, *extra]
    return subprocess.call(cmd, cwd=ROOT)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="vlm-geo",
        description="Unified CLI for vlm-perception-reward-rl (Protocol v3 + CF-Geo probe + Shuffle-R1).",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="Run zero-GPU environment, config, and zero-hardcoding self-check")
    sc = sub.add_parser("score-probe", help="CPU paired McNemar & cluster-bootstrap comparison of two probe outputs")
    sc.add_argument("dir_a", help="Directory containing <condition>/predictions.jsonl for model A")
    sc.add_argument("dir_b", help="Directory containing <condition>/predictions.jsonl for model B")
    sc.add_argument("--conditions", default="test_original,test_blind,test_swap,cf_original,cf_k1,cf_k2")
    sub.add_parser("eval-probe", help="Run CF-Geo & visual-dependence probe (forwards flags to scripts/run_cfgeo_probe.py)")
    sub.add_parser("train-v3", help="Run Protocol v3 GRPO training (forwards flags to scripts.training.train_rl)")
    sub.add_parser("prepare-shuffle", help="Restore pinned single-GPU Shuffle-R1 source bundle")
    sub.add_parser("train-shuffle", help="Run single-GPU Shuffle-R1 training (forwards flags to shuffle_r1/run.py train)")

    args, extra = parser.parse_known_args(argv)
    if args.command == "doctor":
        return cmd_doctor(args)
    if args.command == "score-probe":
        return cmd_score_probe(args)
    if args.command == "eval-probe":
        return cmd_eval_probe(args, extra)
    if args.command == "train-v3":
        return cmd_train_v3(args, extra)
    if args.command == "prepare-shuffle":
        return cmd_shuffle("prepare", extra)
    if args.command == "train-shuffle":
        return cmd_shuffle("train", extra)
    parser.error(f"Unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
