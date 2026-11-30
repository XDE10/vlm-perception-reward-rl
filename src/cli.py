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
        "configs/evaluation/probe_ungradable.json",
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


def _load_probe_jsonl(path: Path, require_reference: bool = False) -> tuple[dict[str, dict], list[str], int]:
    from src.rewards.answer import INFRA_ERROR_STATUSES

    if not path.is_file():
        raise ValueError(f"Missing predictions file: {path}")
    lines = [x for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    if not lines:
        raise ValueError(f"Empty predictions file: {path}")
    rows: dict[str, dict] = {}
    item_order: list[str] = []
    infra_errors = 0
    for idx, line in enumerate(lines, start=1):
        rec = json.loads(line)
        if not isinstance(rec, dict):
            raise ValueError(f"{path}:{idx}: expected JSON object")
        for req in ("item", "cluster", "correct"):
            if req not in rec:
                raise ValueError(f"{path}:{idx}: missing required field {req!r}")
        item_id = rec["item"]
        if not isinstance(item_id, str) or not item_id.strip():
            raise ValueError(f"{path}:{idx}: invalid item id {item_id!r}")
        cluster = rec["cluster"]
        if not isinstance(cluster, str) or not cluster.strip():
            raise ValueError(f"{path}:{idx}: invalid cluster {cluster!r} (must be non-empty string)")
        if require_reference:
            if "reference" not in rec or rec["reference"] is None:
                raise ValueError(f"{path}:{idx}: missing required 'reference' field in formal/strict mode")
        if item_id in rows:
            raise ValueError(f"{path}:{idx}: duplicate item id {item_id!r}")
        corr = rec["correct"]
        infra = bool(rec.get("infra_error")) or (rec.get("status") in INFRA_ERROR_STATUSES) or (corr is None)
        if corr is not None and not isinstance(corr, bool):
            raise ValueError(f"{path}:{idx}: 'correct' must be bool or null, got {type(corr).__name__}")
        if infra:
            infra_errors += 1
        rec = dict(rec, _infra_error=infra)
        rows[item_id] = rec
        item_order.append(item_id)
    return rows, item_order, infra_errors


def _is_nonempty_str(val) -> bool:
    return isinstance(val, str) and bool(val.strip())


def _is_hex_digest(val, length: int) -> bool:
    return isinstance(val, str) and len(val) == length and all(c in "0123456789abcdefABCDEF" for c in val)


def _is_pos_int(val) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val > 0


def _validate_single_side_meta(
    label: str,
    pdir: Path,
    cond: str,
    item_order: list[str],
    require_completed: bool,
) -> dict:
    import hashlib
    from src.evaluation.public_sources import sha256_file

    meta_path = pdir / cond / "run_meta.json"
    pred_file = pdir / cond / "predictions.jsonl"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if not isinstance(meta, dict):
        raise ValueError(f"{cond} ({label}): run_meta.json must be a JSON object")
    if meta.get("schema") != "cfgeo-probe-run-meta-v1":
        raise ValueError(f"{cond} ({label}): unsupported run_meta schema {meta.get('schema')!r}")
    if not _is_hex_digest(meta.get("predictions_sha256"), 64) or sha256_file(pred_file) != meta.get("predictions_sha256"):
        raise ValueError(f"{cond} ({label}): predictions.jsonl digest does not match run_meta.json")
    ident = meta.get("identity")
    if not isinstance(ident, dict):
        raise ValueError(f"{cond} ({label}): run_meta.json missing required 'identity' object")
    if ident.get("schema") != "cfgeo-probe-run-meta-v1":
        raise ValueError(f"{cond} ({label}): invalid run_meta.identity.schema {ident.get('schema')!r}")
    for key in ("probe_impl_version", "verifier_version"):
        if not _is_nonempty_str(ident.get(key)):
            raise ValueError(f"{cond} ({label}): run_meta.identity.{key} must be a non-empty string")
    for key in ("prompt_sha256", "item_ids_sha256"):
        if not _is_hex_digest(ident.get(key), 64):
            raise ValueError(f"{cond} ({label}): run_meta.identity.{key} must be a 64-char hex SHA-256")
    if ident.get("condition") != cond:
        raise ValueError(f"{cond} ({label}): run_meta condition {ident.get('condition')!r} != requested {cond!r}")
    exclusions = ident.get("known_ungradable_ids", [])
    if (not isinstance(exclusions, list) or not all(_is_nonempty_str(item) for item in exclusions)
            or exclusions != sorted(set(exclusions)) or set(exclusions).intersection(item_order)):
        raise ValueError(f"{cond} ({label}): invalid known_ungradable_ids in run metadata")

    model_id = ident.get("model_identity")
    if not isinstance(model_id, dict) or model_id.get("kind") not in ("local", "remote"):
        raise ValueError(f"{cond} ({label}): run_meta.identity.model_identity must be a valid local/remote descriptor")
    if model_id["kind"] == "local":
        if not _is_hex_digest(model_id.get("snapshot_sha256"), 64) or not isinstance(model_id.get("files"), dict) or not model_id["files"]:
            raise ValueError(f"{cond} ({label}): invalid local model_identity in run_meta.json")
    else:
        if not _is_nonempty_str(model_id.get("repo_id")) or not _is_hex_digest(model_id.get("resolved_revision"), 40):
            raise ValueError(f"{cond} ({label}): invalid remote model_identity (requires repo_id and 40-char resolved_revision)")

    for map_key in ("sources_sha256", "specs_sha256"):
        mapping = ident.get(map_key)
        if not isinstance(mapping, dict) or not mapping or not all(_is_nonempty_str(k) and _is_hex_digest(v, 64) for k, v in mapping.items()):
            raise ValueError(f"{cond} ({label}): run_meta.identity.{map_key} must be a non-empty dict of 64-char SHA-256 digests")

    decoding = ident.get("decoding")
    if (
        not isinstance(decoding, dict)
        or not isinstance(decoding.get("do_sample"), bool)
        or not all(_is_pos_int(decoding.get(k)) for k in ("batch_size", "max_new_tokens", "min_pixels", "max_pixels"))
    ):
        raise ValueError(f"{cond} ({label}): run_meta.identity.decoding has missing or invalid parameter types")

    expected_n = meta.get("n_planned")
    ident_n = ident.get("n_planned")
    if not _is_pos_int(expected_n) or not _is_pos_int(ident_n) or expected_n != len(item_order) or ident_n != len(item_order):
        raise ValueError(f"{cond} ({label}): planned row count ({expected_n}) != actual predictions ({len(item_order)})")
    actual_items_sha = hashlib.sha256(json.dumps(item_order, separators=(",", ":")).encode("utf-8")).hexdigest()
    if ident["item_ids_sha256"] != actual_items_sha:
        raise ValueError(f"{cond} ({label}): item_ids_sha256 does not match predictions.jsonl order")
    if require_completed:
        if meta.get("completed") is not True or int(meta.get("verifier_errors", 0)) != 0:
            raise ValueError(
                f"{cond} ({label}): run_meta.json marks run incomplete (completed={meta.get('completed')!r}, "
                f"verifier_errors={meta.get('verifier_errors')!r})"
            )
    return meta


def _verify_condition_meta(
    dir_a: Path,
    dir_b: Path,
    cond: str,
    order_a: list[str],
    order_b: list[str],
    require_metadata: bool,
    strict: bool,
) -> tuple[bool, list[str], dict | None, dict | None]:
    ma_path = dir_a / cond / "run_meta.json"
    mb_path = dir_b / cond / "run_meta.json"
    warnings: list[str] = []
    require_completed = require_metadata or strict

    # Always validate whichever side has run_meta.json, even when the counterpart is a legacy directory.
    ma = _validate_single_side_meta("A", dir_a, cond, order_a, require_completed) if ma_path.is_file() else None
    mb = _validate_single_side_meta("B", dir_b, cond, order_b, require_completed) if mb_path.is_file() else None

    if ma is None or mb is None:
        missing = [str(p) for p, m in ((ma_path, ma), (mb_path, mb)) if m is None]
        if require_metadata:
            raise ValueError(f"Missing required run_meta.json for {cond}: {missing}")
        warnings.append(f"{cond}: missing run_meta.json on at least one side (legacy directory); protocol_verified=false")
        return False, warnings, ma, mb

    id_a = ma["identity"]
    id_b = mb["identity"]
    compat_keys = (
        "probe_impl_version",
        "condition",
        "item_ids_sha256",
        "prompt_sha256",
        "decoding",
        "verifier_version",
        "sources_sha256",
        "specs_sha256",
    )
    for key in compat_keys:
        if id_a[key] != id_b[key]:
            raise ValueError(f"{cond}: incompatible run protocol between A and B on {key!r}")
    if id_a.get("known_ungradable_ids", []) != id_b.get("known_ungradable_ids", []):
        raise ValueError(f"{cond}: incompatible run protocol between A and B on 'known_ungradable_ids'")
    if ma.get("completed") is not True or mb.get("completed") is not True:
        warnings.append(f"{cond}: run_meta reports incomplete run; protocol_verified=false")
        return False, warnings, ma, mb
    return True, warnings, ma, mb


def _verify_cross_condition_side_consistency(label: str, metas: dict[str, dict], conds: list[str]) -> None:
    """Verify all participating conditions on one side belong to the same model identity and compatible protocol."""
    present = [(c, metas[c]) for c in conds if metas.get(c) is not None]
    if len(present) < 2:
        return
    test_exclusions = [m["identity"].get("known_ungradable_ids", []) for c, m in present
                       if c in ("test_original", "test_blind", "test_swap")]
    if test_exclusions and any(ids != test_exclusions[0] for ids in test_exclusions[1:]):
        raise ValueError(f"Model {label} cross-condition mismatch on 'known_ungradable_ids'")
    ref_cond, ref_meta = present[0]
    ref_id = ref_meta["identity"]
    same_side_keys = (
        "model_identity",
        "probe_impl_version",
        "prompt_sha256",
        "decoding",
        "verifier_version",
        "sources_sha256",
        "specs_sha256",
    )
    for cond, meta in present[1:]:
        cur_id = meta["identity"]
        for key in same_side_keys:
            if cur_id.get(key) != ref_id.get(key):
                raise ValueError(
                    f"Model {label} cross-condition mismatch between {ref_cond!r} and {cond!r} on {key!r}; "
                    "refusing to combine predictions from different runs/checkpoints"
                )


def _cf_transition_summary(
    k1_rows: dict[str, dict],
    k2_rows: dict[str, dict],
    orig_rows: dict[str, dict] | None,
) -> tuple[dict, dict[str, tuple[float, float, str]]]:
    if set(k1_rows) != set(k2_rows):
        raise ValueError("CF-Geo transition requires identical item sets across cf_k1 and cf_k2")
    if orig_rows is not None and set(orig_rows) != set(k1_rows):
        raise ValueError("CF-Geo transition requires identical item sets across cf_original, cf_k1, and cf_k2")
    both = k1_only = k2_only = neither = 0
    k1_only_old_hits = 0
    k1_only_old_denom = 0
    k12_excluded_infra = 0
    all3 = 0
    all3_eval = 0
    all3_excluded_infra = 0
    both_map: dict[str, tuple[float, float, str]] = {}
    for item_id in sorted(k1_rows):
        r1, r2 = k1_rows[item_id], k2_rows[item_id]
        if r1["cluster"] != r2["cluster"]:
            raise ValueError(f"CF-Geo cluster mismatch between cf_k1 and cf_k2 for {item_id}")
        r0 = orig_rows[item_id] if orig_rows is not None else None
        if r0 is not None and r0["cluster"] != r1["cluster"]:
            raise ValueError(f"CF-Geo cluster mismatch between cf_original and cf_k1 for {item_id}")
        k12_err = r1["_infra_error"] or r2["_infra_error"]
        if not k12_err:
            c1, c2 = bool(r1["correct"]), bool(r2["correct"])
            if c1 and c2:
                both += 1
            elif c1 and not c2:
                k1_only += 1
                if (
                    not r2.get("old_infra_error")
                    and "old_answer_only" in r2
                    and isinstance(r2["old_answer_only"], bool)
                ):
                    k1_only_old_denom += 1
                    if r2["old_answer_only"]:
                        k1_only_old_hits += 1
            elif (not c1) and c2:
                k2_only += 1
            else:
                neither += 1
            both_map[item_id] = (1.0 if (c1 and c2) else 0.0, 1.0, r1["cluster"])
        else:
            k12_excluded_infra += 1
        if r0 is not None:
            if k12_err or r0["_infra_error"]:
                all3_excluded_infra += 1
            else:
                all3_eval += 1
                if bool(r0["correct"]) and bool(r1["correct"]) and bool(r2["correct"]):
                    all3 += 1
    n_eval = both + k1_only + k2_only + neither
    out = {
        "n_evaluated": n_eval,
        "excluded_infra_errors": k12_excluded_infra,
        "both": both,
        "k1_only": k1_only,
        "k2_only": k2_only,
        "neither": neither,
        "both_rate": round(both / n_eval, 6) if n_eval else None,
        "k1_only_old_answer_hits": k1_only_old_hits if k1_only_old_denom > 0 else None,
        "k1_only_old_answer_denom": k1_only_old_denom,
        "k1_only_old_answer_rate": round(k1_only_old_hits / k1_only_old_denom, 6) if k1_only_old_denom > 0 else None,
    }
    if orig_rows is not None:
        out["all3"] = all3
        out["all3_evaluated"] = all3_eval
        out["all3_excluded_infra_errors"] = all3_excluded_infra
        out["all3_rate"] = round(all3 / all3_eval, 6) if all3_eval else None
    return out, both_map


def cmd_score_probe(args: argparse.Namespace) -> int:
    from src.evaluation.stats import align, mcnemar_exact, paired_ratio

    dir_a, dir_b = Path(args.dir_a), Path(args.dir_b)
    conditions = [c.strip() for c in args.conditions.split(",") if c.strip()]
    if not conditions:
        print("score-probe error: at least one condition is required", file=sys.stderr)
        return 1
    strict = bool(getattr(args, "strict", False))
    require_meta = bool(getattr(args, "require_metadata", False))

    summary: dict[str, dict] = {}
    loaded_a: dict[str, dict[str, dict]] = {}
    loaded_b: dict[str, dict[str, dict]] = {}
    metas_a: dict[str, dict | None] = {}
    metas_b: dict[str, dict | None] = {}
    all_warnings: list[str] = []
    try:
        for cond in conditions:
            pa = dir_a / cond / "predictions.jsonl"
            pb = dir_b / cond / "predictions.jsonl"
            rows_a, order_a, err_a = _load_probe_jsonl(pa, require_reference=(strict or require_meta))
            rows_b, order_b, err_b = _load_probe_jsonl(pb, require_reference=(strict or require_meta))
            old_err_a, old_err_b = (sum(bool(row.get("old_infra_error")) for row in rows.values())
                                    if cond == "cf_k2" else 0 for rows in (rows_a, rows_b))
            if old_err_a or old_err_b:
                msg = f"{cond}: unresolved old-answer verifier errors (A={old_err_a}, B={old_err_b}); diagnostic incomplete"
                if strict:
                    raise ValueError(msg)
                all_warnings.append(msg)
            proto_ok, warns, ma, mb = _verify_condition_meta(dir_a, dir_b, cond, order_a, order_b, require_meta, strict)
            metas_a[cond] = ma
            metas_b[cond] = mb
            all_warnings.extend(warns)

            if set(rows_a) != set(rows_b):
                missing = sorted(set(rows_a) ^ set(rows_b))[:5]
                raise ValueError(f"{cond}: models were not evaluated on identical items (e.g. {missing})")
            for item_id in sorted(rows_a):
                if rows_a[item_id]["cluster"] != rows_b[item_id]["cluster"]:
                    raise ValueError(f"{cond}: cluster mismatch for item {item_id}")
                if "reference" in rows_a[item_id] and "reference" in rows_b[item_id]:
                    if rows_a[item_id]["reference"] != rows_b[item_id]["reference"]:
                        raise ValueError(f"{cond}: reference mismatch for item {item_id}")

            incomplete = (err_a > 0) or (err_b > 0)
            if incomplete:
                msg = f"{cond}: unresolved verifier infra errors (A={err_a}, B={err_b}); result incomplete"
                if strict:
                    raise ValueError(msg)
                all_warnings.append(msg)

            loaded_a[cond] = rows_a
            loaded_b[cond] = rows_b
            valid_items = sorted(k for k in rows_a if not rows_a[k]["_infra_error"] and not rows_b[k]["_infra_error"])
            if not valid_items:
                raise ValueError(f"{cond}: zero items with resolved verdicts on both models")
            map_a = {k: (1.0 if rows_a[k]["correct"] else 0.0, 1.0, rows_a[k]["cluster"]) for k in valid_items}
            map_b = {k: (1.0 if rows_b[k]["correct"] else 0.0, 1.0, rows_b[k]["cluster"]) for k in valid_items}
            na, da, nb, db, cl = align(map_a, map_b)
            pr = paired_ratio(na, da, nb, db, cl)
            mc = mcnemar_exact([rows_a[i]["correct"] for i in valid_items], [rows_b[i]["correct"] for i in valid_items])
            summary[cond] = {
                "n_planned": len(rows_a),
                "n": len(valid_items),
                "known_ungradable_ids": ma["identity"].get("known_ungradable_ids", []) if proto_ok else None,
                "verifier_errors_a": err_a,
                "verifier_errors_b": err_b,
                "old_answer_verifier_errors_a": old_err_a,
                "old_answer_verifier_errors_b": old_err_b,
                "incomplete": incomplete or bool(old_err_a or old_err_b),
                "protocol_verified": proto_ok,
                "acc_a": round(pr["a"], 6) if pr["defined"] else None,
                "acc_b": round(pr["b"], 6) if pr["defined"] else None,
                "diff_a_minus_b": round(pr["estimate"], 6) if pr["defined"] else None,
                "cluster_ci95": [round(x, 6) if x is not None else None for x in pr["ci95"]],
                "cluster_perm_p": round(pr["p_value"], 6) if pr["p_value"] is not None else None,
                "mcnemar": {**mc, "p_value": round(mc["p_value"], 6)},
            }

        _verify_cross_condition_side_consistency("A", metas_a, conditions)
        _verify_cross_condition_side_consistency("B", metas_b, conditions)

        if "cf_k1" in loaded_a and "cf_k2" in loaded_a:
            orig_a = loaded_a.get("cf_original")
            orig_b = loaded_b.get("cf_original")
            tr_a, bmap_a = _cf_transition_summary(loaded_a["cf_k1"], loaded_a["cf_k2"], orig_a)
            tr_b, bmap_b = _cf_transition_summary(loaded_b["cf_k1"], loaded_b["cf_k2"], orig_b)
            shared_cf = sorted(set(bmap_a) & set(bmap_b))
            paired_both = None
            if shared_cf:
                na, da, nb, db, cl = align({k: bmap_a[k] for k in shared_cf}, {k: bmap_b[k] for k in shared_cf})
                pr_both = paired_ratio(na, da, nb, db, cl)
                mc_both = mcnemar_exact(
                    [bool(bmap_a[k][0]) for k in shared_cf],
                    [bool(bmap_b[k][0]) for k in shared_cf],
                )
                paired_both = {
                    "n": len(shared_cf),
                    "both_a": round(pr_both["a"], 6) if pr_both["defined"] else None,
                    "both_b": round(pr_both["b"], 6) if pr_both["defined"] else None,
                    "diff_a_minus_b": round(pr_both["estimate"], 6) if pr_both["defined"] else None,
                    "cluster_ci95": [round(x, 6) if x is not None else None for x in pr_both["ci95"]],
                    "cluster_perm_p": round(pr_both["p_value"], 6) if pr_both["p_value"] is not None else None,
                    "mcnemar": {**mc_both, "p_value": round(mc_both["p_value"], 6)},
                }
            summary["cf_transitions"] = {"model_a": tr_a, "model_b": tr_b, "paired_both": paired_both}
    except (ValueError, KeyError, json.JSONDecodeError) as exc:
        print(f"score-probe error: {exc}", file=sys.stderr)
        return 1

    if all_warnings:
        summary["_warnings"] = all_warnings
        for w in all_warnings:
            print(f"[score-probe WARNING] {w}", file=sys.stderr)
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
    sc.add_argument("--strict", action="store_true", help="Fail if any requested condition contains unresolved verifier errors")
    sc.add_argument("--require-metadata", action="store_true", help="Fail if either side lacks verified run_meta.json")
    sub.add_parser("eval-probe", help="Run CF-Geo & visual-dependence probe (forwards flags to scripts/run_cfgeo_probe.py)")
    sub.add_parser("train-v3", help="Run Protocol v3 GRPO training (forwards flags to scripts.training.train_rl)")
    sub.add_parser("prepare-shuffle", help="Restore pinned single-GPU Shuffle-R1 source bundle")
    sub.add_parser("train-shuffle", help="Run single-GPU Shuffle-R1 training (forwards flags to shuffle_r1/run.py train)")

    args, extra = parser.parse_known_args(argv)
    if extra and args.command in {"doctor", "score-probe"}:
        parser.error("unrecognized arguments: " + " ".join(extra))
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
