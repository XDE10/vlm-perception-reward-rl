"""Core CPU release checks: Protocol v3, language-only LoRA guards, CLI doctor, and zero hardcodes."""
from pathlib import Path
import subprocess
import sys

from src.cli import ROOT, check_hardcodes, cmd_doctor
from src.training.lora_language import is_vision_name
from src.training.protocol_v3 import extract_answer, format_reward, parse_completion


def test_zero_hardcodes_across_repo():
    assert check_hardcodes(ROOT) == []


def test_cli_doctor_passes():
    assert cmd_doctor(None) == 0


def test_protocol_v3_parse_and_format():
    good = (
        "<perception>Length(A,B)=5; Angle(A,B,C)=60 deg</perception>"
        "<think>By right triangle geometry, x = 10.</think>"
        "<answer>10</answer>"
    )
    parsed = parse_completion(good)
    assert parsed["protocol_ok"] is True
    assert extract_answer(good) == ("10", "ok")
    assert format_reward(good) == 1.0

    empty_perc = "<perception></perception><think>guess</think><answer>10</answer>"
    assert format_reward(empty_perc) == 0.0


def test_language_lora_vision_marker_guard():
    assert is_vision_name("model.visual.blocks.0.mlp.gate_proj") is True
    assert is_vision_name("model.visual.merger.mlp.0") is True
    assert is_vision_name("model.language_model.layers.0.mlp.gate_proj") is False
    assert is_vision_name("model.language_model.layers.0.self_attn.q_proj") is False


def test_shuffle_r1_prepare_bundle(tmp_path: Path):
    work = tmp_path / "shuffle_work"
    res = subprocess.run(
        [sys.executable, str(ROOT / "shuffle_r1" / "run.py"), "prepare", "--work-dir", str(work)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Prepared" in res.stdout
    assert (work / "source" / ".git").exists()
