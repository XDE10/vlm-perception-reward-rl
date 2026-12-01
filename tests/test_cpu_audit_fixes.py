import hashlib
from io import BytesIO
import json
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace

import pytest

from src.cli import main
from src.data.intergps_index import Geometry
from src.evaluation.generate_v3 import verify_answers
from src.training import rl_entry
from src.training.rl_config import resolve
from src.training.rl_rewards import RewardBank


def test_reward_cache_is_bound_to_completions_and_metadata():
    class Verifier:
        calls = 0

        def verify_many(self, answers, refs):
            self.calls += 1
            return [{"correct": answer == ref} for answer, ref in zip(answers, refs, strict=True)]

    verifier = Verifier()
    bank = RewardBank({"perception_reward": "none"}, {"answer": 1, "format": 0.05, "perception": 0},
                      verifier=verifier)
    text = "<perception></perception><think>t</think><answer>5</answer>"
    completions = [text]
    geometry = Geometry(original_id="o", split="train", point_names=()).to_json()
    meta = {field: ["[]"] for field in ("gold_reward", "neg_reward", "gold_own", "neg_own")}
    meta.update(geom_reward=[geometry], geom_own=[geometry], original_id=["o"], meta_source=["s"],
                reference_answer=["5"], sample_id=["s"])
    assert bank.answer_reward(completions, **meta) == [1.0]
    bank.format_reward(completions, **meta)
    bank.perception_reward(completions, **meta)
    assert verifier.calls == 1
    meta.update(reference_answer=["6"], sample_id=["next"])
    result = bank.compute(completions, meta)[0]
    assert result["sample_id"] == "next" and result["rewards"]["answer"] == 0
    assert bank.compute([text], meta)[0]["sample_id"] == "next"
    assert verifier.calls == 3


def test_resume_and_final_publication_guards(tmp_path, monkeypatch):
    state = SimpleNamespace(global_step=0, max_steps=2, log_history=[])
    calls = []

    class Trainer:
        def __init__(self, model, args, callbacks, **kwargs):
            self.model, self.args, self.callbacks = model, args, callbacks
            self.state = state

        def train(self, resume_from_checkpoint):
            calls.append(resume_from_checkpoint)
            if state.global_step == 2 and resume_from_checkpoint is None:
                folder = tmp_path / "output" / "checkpoint-2"
                folder.mkdir(parents=True)
                for name in ("adapter_model.safetensors", "adapter_config.json", "optimizer.pt",
                             "scheduler.pt", "rng_state.pth"):
                    (folder / name).write_bytes(b"checkpoint payload")
                (folder / "trainer_state.json").write_text(json.dumps(vars(state)), encoding="utf-8")
                self.callbacks[0].on_save(self.args, state, None)

        def save_model(self, path):
            Path(path).mkdir(exist_ok=True)

    def noop(*args, **kwargs):
        pass

    modules = dict(torch=SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False)),
                   datasets=SimpleNamespace(Dataset=SimpleNamespace(from_list=list)),
                   transformers=SimpleNamespace(TrainerCallback=object, set_seed=noop),
                   trl=SimpleNamespace(GRPOTrainer=Trainer))
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    bank = SimpleNamespace(reward_funcs=list, reward_weights=list, close=noop)
    guard = SimpleNamespace(remove=noop, stats=dict)
    stubs = dict(load_training_rows=lambda *a: ([1], None), data_sha256=lambda *a: {},
                 left_pad_processor=noop, build_items=lambda *a: ([{}], {}), prompt_length_report=lambda *a: {},
                 attach_language_lora=lambda model, *a: (model, [], {}), parameter_identity=noop,
                 RewardBank=lambda *a, **kw: bank, MultimodalAlignmentGuard=lambda *a: guard,
                 grpo_args=lambda config, runtime, out, cuda, weights: SimpleNamespace(output_dir=out))
    for name, stub in stubs.items():
        monkeypatch.setattr(rl_entry, name, stub)
    config = resolve(rl_entry.ROOT / "configs/experiments/rl_v3_p1_20261110.json",
                     "rl_v5", 1, smoke={"max_steps": 2})
    config["output_dir"] = str(tmp_path / "output")
    args = dict(root=tmp_path, model=object(), processor=SimpleNamespace(save_pretrained=noop))
    with pytest.raises(RuntimeError, match="stopped at step 0"):
        rl_entry.run(config, **args)
    assert not (tmp_path / "output" / "final").exists()
    assert not (tmp_path / "output" / "train_summary.json").exists()

    partial = tmp_path / "checkpoint-1"
    partial.mkdir()
    (partial / "run_identity.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="adapter weight"):
        rl_entry.run(config, resume=str(partial), **args)
    assert calls == [None]

    state.global_step = 2
    assert rl_entry.run(config, **args)["global_step"] == 2
    folder = tmp_path / "output" / "checkpoint-2"
    assert rl_entry.validate_resume_checkpoint(folder, 2)["checkpoint_payload_manifest"]
    assert rl_entry.run(config, resume=str(folder), **args)["global_step"] == 2
    assert calls == [None, None, str(folder)]
    (folder / "optimizer.pt").write_bytes(b"modified optimizer")
    with pytest.raises(ValueError, match="checksum"):
        rl_entry.run(config, resume=str(folder), **args)
    (folder / rl_entry.CHECKPOINT_MANIFEST).unlink()
    with pytest.raises(ValueError, match="Missing checkpoint payload manifest"):
        rl_entry.run(config, resume=str(folder), **args)


def test_ungradable_reference_is_unknown_even_for_blank_prediction(monkeypatch):
    import math_verify
    from src.rewards.answer import AnswerVerifier, _check

    monkeypatch.setattr(math_verify, "parse", lambda text, **kw: [text, 5] if "boxed{5}" in text else [])
    monkeypatch.setattr(math_verify, "verify", lambda *a, **kw: True)
    worker = rl_entry.ROOT / "scripts/training"
    pilot = runpy.run_path(str(worker / "math_verify_pilot_worker.py"))
    monkeypatch.setitem(sys.modules, "scripts.training.math_verify_pilot_worker", SimpleNamespace(**pilot))
    strict = runpy.run_path(str(worker / "math_verify_v3_strict_worker.py"))
    monkeypatch.setitem(sys.modules, "scripts.training.math_verify_v3_strict_worker", SimpleNamespace(**strict))
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor() as pool:
        verifier = AnswerVerifier()
        assert verifier._worker_fn is _check
        monkeypatch.setattr(verifier, "_ensure", lambda: pool)
        predictions = [None, "5", None, "5", r"\boxed{5", "invalid"]
        results = verify_answers(predictions, [{"answer": ref} for ref in ("invalid", "invalid", "5", "5", "5", "5")],
                                 verifier)
    assert [(r["correct"], r["status"]) for r in results] == [
        (None, "unparsed_reference"), (None, "unparsed_reference"), (False, "no_answer"), (True, "equivalent"),
        (False, "unclosed_box"), (False, "unparsed_prediction"),
    ]


def test_backend_exception_is_ungraded_and_trips_reward_breaker(monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from src.rewards.answer import AnswerVerifier

    def fail(_payload):
        raise RuntimeError("synthetic verifier backend outage")

    monkeypatch.setitem(sys.modules, "scripts.training.math_verify_v3_strict_worker", SimpleNamespace(check=fail))
    with ThreadPoolExecutor() as pool:
        verifier = AnswerVerifier()
        monkeypatch.setattr(verifier, "_ensure", lambda: pool)
        verdict = verify_answers(["5"], [{"answer": "5"}], verifier)[0]
        assert verdict["correct"] is None and verdict["infra_error"]
        assert verdict["status"] == "verifier_crashed"
        assert "synthetic verifier backend outage" in verdict["error"]

        bank = RewardBank({"perception_reward": "none"}, {"answer": 1, "format": 0.05, "perception": 0},
                          log_path=tmp_path / "rollouts.jsonl", verifier=verifier)
        geom = Geometry(original_id="o", split="train", point_names=()).to_json()
        meta = {k: ["[]"] * 2 for k in ("gold_reward", "neg_reward", "gold_own", "neg_own")}
        meta.update(reference_answer=["5", "5"], sample_id=["s1", "s2"], original_id=["o", "o"],
                    meta_source=["s1", "s2"], geom_reward=[geom, geom], geom_own=[geom, geom])
        with pytest.raises(RuntimeError, match="breaker tripped before TRL update"):
            bank.answer_reward(["", ""], **meta)
    diagnostic = json.loads((tmp_path / "verifier_breaker.json").read_bytes())
    assert diagnostic["submitted"] == diagnostic["infra_errors"] == 2
    assert diagnostic["infra_error_rate"] == 1.0


@pytest.mark.parametrize("fault,status", [("crash", "verifier_crashed"), ("timeout", "verifier_timeout")])
def test_math_verify_comparison_fault_is_infrastructure_error(monkeypatch, tmp_path, fault, status):
    from concurrent.futures import ThreadPoolExecutor
    from math_verify import grader
    from math_verify.errors import TimeoutException
    from src.rewards.answer import AnswerVerifier

    def fail(*args, **kwargs):
        error = RuntimeError if fault == "crash" else TimeoutException
        raise error("comparison backend failed")

    with ThreadPoolExecutor() as pool:
        verifier = AnswerVerifier()
        monkeypatch.setattr(verifier, "_ensure", lambda: pool)
        refs = [{"answer": "5"}, {"answer": "5"}]
        baseline = verify_answers(["5.0", "4"], refs, verifier)
        assert [(v["correct"], v["status"]) for v in baseline] == [(True, "equivalent"), (False, "mismatch")]

        monkeypatch.setattr(grader, "sympy_expr_eq", fail)
        verdict = verify_answers(["5.0"], refs[:1], verifier)[0]
        assert (verdict["correct"], verdict["infra_error"], verdict["status"]) == (None, True, status)

        bank = RewardBank({"perception_reward": "none"}, {"answer": 1, "format": 0, "perception": 0},
                          log_path=tmp_path / "rollouts.jsonl", verifier=verifier)
        geom = Geometry(original_id="o", split="train", point_names=()).to_json()
        meta = {k: ["[]"] * 2 for k in ("gold_reward", "neg_reward", "gold_own", "neg_own")}
        meta.update(reference_answer=["5", "5"], sample_id=["s1", "s2"], original_id=["o", "o"],
                    meta_source=["s1", "s2"], geom_reward=[geom, geom], geom_own=[geom, geom])
        with pytest.raises(RuntimeError, match="breaker tripped before TRL update"):
            bank.answer_reward(["<answer>5.0</answer>"] * 2, **meta)

    diagnostic = json.loads((tmp_path / "verifier_breaker.json").read_bytes())
    assert diagnostic["submitted"] == diagnostic["infra_errors"] == 2


def test_score_probe_rejects_incomplete_old_answer_diagnostic_and_unknown_flag(tmp_path, capsys):
    for side in ("a", "b"):
        condition = tmp_path / side / "cf_k2"
        condition.mkdir(parents=True)
        row = {"item": "test:1", "cluster": "c", "reference": {"answer": "5"}, "correct": True,
               "old_infra_error": side == "a", "old_answer_only": None if side == "a" else False}
        (condition / "predictions.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    command = ["score-probe", str(tmp_path / "a"), str(tmp_path / "b"), "--conditions", "cf_k2"]
    assert main(command + ["--strict"]) == 1
    assert "old-answer verifier errors" in capsys.readouterr().err
    assert main(command) == 0
    result = json.loads(capsys.readouterr().out)["cf_k2"]
    assert result["incomplete"] and result["old_answer_verifier_errors_a"] == 1 and result["acc_a"] == 1
    with pytest.raises(SystemExit) as error:
        main(command + ["--strcit"])
    assert error.value.code == 2


def test_full_probe_exclusion_cache_and_strict_comparison(tmp_path, monkeypatch, capsys):
    from scripts import run_cfgeo_probe as probe
    from src.evaluation import harness
    from src.rewards.answer import AnswerVerifier

    registry = json.loads((probe.ROOT / "configs/evaluation/probe_ungradable.json").read_bytes())
    known = registry["geometry3k_test"]["test:376"]
    items = [{"id": f"test:{index}", "cluster": f"c{index}", "answer": "5"} for index in range(601)]
    items[376].update(cluster=known["cluster"], answer=known["answer"])
    with pytest.raises(ValueError, match="no longer matches"):
        wrong = [dict(item, answer="changed") if item["id"] == "test:376" else item for item in items]
        probe.exclude_known_ungradable(wrong, registry)

    monkeypatch.setattr(harness, "wrapper_items", lambda *args: items)
    monkeypatch.setattr(harness, "cfgeo_items", lambda *args: [])
    monkeypatch.setattr(probe, "ensure_geometry3k", lambda *args: {"test": "a" * 64})
    monkeypatch.setattr(AnswerVerifier, "close", lambda self: None)
    loads = []
    monkeypatch.setattr(probe, "load_vlm", lambda *args: (loads.append(args), object()))
    faults = {}

    def run_condition(model, processor, requested, condition, swap, verifier, *args, swap_pool):
        assert len(requested) == 600
        assert all(it["id"] != "test:376" for it in requested)
        if condition == "swap":
            assert swap_pool["test:376"] == items[376]
        return [dict(item=it["id"], cluster=it["cluster"], reference={"answer": it["answer"]},
                     extracted="5", truncated=False, correct=None if it["id"] in faults else True,
                     infra_error=it["id"] in faults, status=faults.get(it["id"], "equivalent"))
                for it in requested]

    monkeypatch.setattr(probe, "run_condition", run_condition)
    conditions = ",".join(probe.TEST_CONDITIONS)
    base = ["--model", "base_3b", "--output-dir", str(tmp_path), "--conditions", conditions]
    for name in ("a", "b"):
        assert probe.main(base + ["--name", name]) == 0
        first = (tmp_path / name / "test_original/run_meta.json").read_bytes()
        assert probe.main(base + ["--name", name]) == 0
        assert (tmp_path / name / "test_original/run_meta.json").read_bytes() == first
    assert len(loads) == 2
    capsys.readouterr()
    strict = ["--conditions", conditions, "--strict", "--require-metadata"]
    assert main(["score-probe", str(tmp_path / "a"), str(tmp_path / "b"), *strict]) == 0
    scores = json.loads(capsys.readouterr().out)
    for cond in probe.TEST_CONDITIONS:
        assert scores[cond]["n"] == 600 and scores[cond]["protocol_verified"] is True
        assert scores[cond]["known_ungradable_ids"] == ["test:376"]

    meta_path = tmp_path / "b/test_original/run_meta.json"
    original_meta = meta_path.read_text(encoding="utf-8")
    meta = json.loads(original_meta)
    meta["identity"]["known_ungradable_ids"] = []
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    assert main(["score-probe", str(tmp_path / "a"), str(tmp_path / "b"), *strict]) == 1
    assert "known_ungradable_ids" in capsys.readouterr().err
    meta_path.write_text(original_meta, encoding="utf-8")

    faults.update({"test:0": "verifier_timeout", "test:1": "verifier_crashed"})
    assert probe.main(base + ["--name", "fault"]) == 1
    meta = json.loads((tmp_path / "fault/test_original/run_meta.json").read_bytes())
    assert not meta["completed"] and meta["verifier_errors"] == 2
    with pytest.raises(RuntimeError, match="incomplete"):
        probe.main(base + ["--name", "fault"])
    assert len(loads) == 3
    assert main(["score-probe", str(tmp_path / "a"), str(tmp_path / "fault"), *strict]) == 1


def test_shuffle_digest_supports_python_310_hashlib(monkeypatch, tmp_path):
    monkeypatch.delattr(hashlib, "file_digest", raising=False)
    impl = runpy.run_path(str(rl_entry.ROOT / "shuffle_r1/run.py"))
    data = b"x" * ((1 << 20) + 17)
    path = tmp_path / "payload"
    path.write_bytes(data)
    expected = hashlib.sha256(data).hexdigest()
    assert impl["digest"](path) == expected
    assert impl["stream_digest"](BytesIO(data)) == expected


def test_shuffle_resume_requires_independently_trusted_manifest(tmp_path, monkeypatch):
    impl = runpy.run_path(str(rl_entry.ROOT / "shuffle_r1/run.py"))
    resume = tmp_path / "global_step_1"
    resume.mkdir()
    manifest = resume / "manifest.json"
    manifest.write_bytes(b'{"schema": 1}')
    trusted_sha256 = hashlib.sha256(manifest.read_bytes()).hexdigest()
    calls = []
    run_globals = impl["main"].__globals__

    monkeypatch.setitem(run_globals, "restore_source",
                        lambda work: calls.append(("restore", work)) or tmp_path / "source")
    monkeypatch.setitem(run_globals, "train", lambda args, source: calls.append(("train", args.resume, source)))
    monkeypatch.setattr(sys, "argv", [
        "run.py", "train", "--work-dir", str(tmp_path / "work"),
        "--resume", str(resume), "--resume-manifest-sha256", trusted_sha256,
    ])
    impl["main"]()
    assert calls[-1] == ("train", resume.resolve(), tmp_path / "source")
    assert impl["resume_override"](resume.resolve()) == (
        f"trainer.load_checkpoint_path={json.dumps(str(resume.resolve()))}"
    )

    with pytest.raises(ValueError, match="interpolation"):
        impl["resume_override"](tmp_path / "${oc.env:UNTRUSTED_CHECKPOINT}")

    calls.clear()
    monkeypatch.setattr(sys, "argv", [
        "run.py", "train", "--work-dir", str(tmp_path / "work"),
        "--resume", str(resume), "--resume-manifest-sha256", "0" * 64,
    ])
    with pytest.raises(SystemExit) as rejected:
        impl["main"]()
    assert rejected.value.code == 1
    assert calls == []

    monkeypatch.setattr(sys, "argv", [
        "run.py", "train", "--work-dir", str(tmp_path / "work"), "--resume", str(resume),
    ])
    with pytest.raises(SystemExit) as missing_digest:
        impl["main"]()
    assert missing_digest.value.code == 2


@pytest.mark.parametrize(
    "relative_name",
    (
        "model.safetensors",
        "processor_config.json",
        "special_tokens_map.json",
        "chat_template.jinja",
        "chat_templates/alternate.jinja",
        "modeling_qwen.py",
    ),
)
def test_shuffle_model_verification_rejects_shadow_artifacts(tmp_path, relative_name):
    impl = runpy.run_path(str(rl_entry.ROOT / "shuffle_r1/run.py"))
    model = tmp_path / "model"
    model.mkdir()
    config = b'{"model_type":"qwen2_5_vl"}'
    shard = b"PINNED_SHARD"
    (model / "config.json").write_bytes(config)
    (model / "model-00001-of-00001.safetensors").write_bytes(shard)
    (model / "README.md").write_text("benign repository metadata", encoding="utf-8")
    identity = {
        "files": {
            "config.json": {
                "bytes": len(config),
                "git_blob_sha1": hashlib.sha1(f"blob {len(config)}\0".encode() + config).hexdigest(),
            },
            "model-00001-of-00001.safetensors": {
                "bytes": len(shard),
                "sha256": hashlib.sha256(shard).hexdigest(),
            },
        },
    }

    # The authenticated snapshot remains valid, including non-loader repository metadata.
    impl["verify_model"](model, identity)
    rogue = model / relative_name
    rogue.parent.mkdir(parents=True, exist_ok=True)
    rogue.write_bytes(b"UNVERIFIED")
    with pytest.raises(ValueError, match="unexpected model/config files"):
        impl["verify_model"](model, identity)


def test_shuffle_model_verification_rejects_symlinked_artifact_directory(tmp_path, monkeypatch):
    impl = runpy.run_path(str(rl_entry.ROOT / "shuffle_r1/run.py"))
    model = tmp_path / "model"
    model.mkdir()
    config = b'{"model_type":"qwen2_5_vl"}'
    (model / "config.json").write_bytes(config)
    identity = {
        "files": {
            "config.json": {
                "bytes": len(config),
                "git_blob_sha1": hashlib.sha1(f"blob {len(config)}\0".encode() + config).hexdigest(),
            },
        },
    }
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "alternate.jinja").write_text("{{ messages }}", encoding="utf-8")
    link = model / "chat_templates"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        link.mkdir()
        orig_is_symlink = Path.is_symlink
        monkeypatch.setattr(Path, "is_symlink", lambda self: True if self == link else orig_is_symlink(self))

    with pytest.raises(ValueError, match="unverified symlinked directories"):
        impl["verify_model"](model, identity)


def test_shuffle_ray_network_namespace_is_fail_closed(monkeypatch):
    import shutil
    import socket
    import subprocess

    root = rl_entry.ROOT / "shuffle_r1"
    launcher = runpy.run_path(str(root / "run.py"))
    command = launcher["isolated_network_command"](
        ["python", "run_main.py"], unshare="unshare"
    )
    assert command == [
        "unshare", "--user", "--map-root-user", "--net", "--", "python", "run_main.py"
    ]
    with pytest.raises(ValueError, match="unshare"):
        launcher["isolated_network_command"](["python"], unshare="")

    isolation = runpy.run_path(str(root / "network_isolation.py"))
    validate = isolation["validate_loopback_only"]
    assert validate({"lo"}) == "127.0.0.1"
    for exposed in (set(), {"lo", "eth0"}):
        with pytest.raises(RuntimeError, match="loopback-only"):
            validate(exposed)

    monkeypatch.setattr(socket, "if_nameindex", lambda: [(1, "lo"), (2, "eth0")])
    with pytest.raises(RuntimeError, match="eth0"):
        isolation["require_loopback_only"]()

    unshare_bin = shutil.which("unshare")
    if sys.platform.startswith("linux") and unshare_bin:
        probe = subprocess.run(
            [unshare_bin, "--user", "--map-root-user", "--net", "--", "true"],
            capture_output=True,
        )
        if probe.returncode == 0:
            code = (
                "import socket; "
                "from network_isolation import require_loopback_only; "
                "addr = require_loopback_only(); "
                "assert addr == '127.0.0.1'; "
                "srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM); "
                "srv.bind((addr, 0)); srv.listen(1); "
                "cli = socket.create_connection(srv.getsockname(), timeout=2.0); "
                "conn, _ = srv.accept(); cli.close(); conn.close(); srv.close()"
            )
            subprocess.run(
                launcher["isolated_network_command"]([sys.executable, "-c", code], unshare=unshare_bin),
                cwd=root,
                check=True,
            )


def test_shuffle_ray_starts_locally_without_dashboard(monkeypatch):
    calls = []
    fake_ray = SimpleNamespace(
        init=lambda **kwargs: calls.append(("init", kwargs)),
        shutdown=lambda: calls.append(("shutdown", None)),
    )
    monkeypatch.setitem(sys.modules, "ray", fake_ray)
    monkeypatch.setitem(
        sys.modules,
        "network_isolation",
        SimpleNamespace(require_loopback_only=lambda: "127.0.0.1"),
    )
    monkeypatch.setitem(
        sys.modules,
        "shuffle_r1.main",
        SimpleNamespace(main=lambda: calls.append(("main", None))),
    )

    runpy.run_path(str(rl_entry.ROOT / "shuffle_r1/run_main.py"))

    assert calls[0][0] == "init"
    assert calls[0][1]["address"] == "local"
    assert calls[0][1]["_node_ip_address"] == "127.0.0.1"
    assert calls[0][1]["include_dashboard"] is False
    assert calls[0][1]["dashboard_host"] == "127.0.0.1"
    assert calls[0][1]["runtime_env"] == {
        "env_vars": {"TOKENIZERS_PARALLELISM": "true", "NCCL_DEBUG": "WARN"},
        "worker_process_setup_hook": "configure_determinism.apply",
    }
    assert [name for name, _ in calls] == ["init", "main", "shutdown"]
