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
    from src.rewards.answer import AnswerVerifier, _check

    fake_math = SimpleNamespace(parse=lambda text, **kw: [text, 5] if "boxed{5}" in text else [],
                                verify=lambda *a, **kw: True, LatexExtractionConfig=object)
    monkeypatch.setitem(sys.modules, "math_verify", fake_math)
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
        results = verify_answers([None, "5", None, "5"], [{"answer": ref} for ref in ("invalid", "invalid", "5", "5")],
                                 verifier)
    assert [(r["correct"], r["status"]) for r in results] == [
        (None, "unparsed_reference"), (None, "unparsed_reference"), (False, "no_answer"), (True, "equivalent"),
    ]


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


def test_shuffle_digest_supports_python_310_hashlib(monkeypatch, tmp_path):
    monkeypatch.delattr(hashlib, "file_digest", raising=False)
    impl = runpy.run_path(str(rl_entry.ROOT / "shuffle_r1/run.py"))
    data = b"x" * ((1 << 20) + 17)
    path = tmp_path / "payload"
    path.write_bytes(data)
    expected = hashlib.sha256(data).hexdigest()
    assert impl["digest"](path) == expected
    assert impl["stream_digest"](BytesIO(data)) == expected
