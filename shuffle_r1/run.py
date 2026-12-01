"""Restore and run the pinned single-GPU Shuffle-R1 experiment on Linux."""
import argparse
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
SOURCE = "1a7fb4b67e02a6b41cde437d7edc074ddd5a22e6"
SOURCE_BRANCH = "g4-logical-batch-prep-20261115"
MODEL_LOADER_PATTERNS = (
    "*.safetensors",
    "*.bin",
    "*.pt",
    "*.pth",
    "*.ckpt",
    "*.h5",
    "*.msgpack",
    "*.onnx",
    "*.gguf",
    "*.json",
    "*.jinja",
    "*.py",
    "*.model",
    "*.tiktoken",
    "merges.txt",
    "vocab.*",
)
IGNORED_MODEL_DIRS = {".git", "__pycache__"}


def stream_digest(stream, algorithm="sha256"):
    digest = hashlib.new(algorithm)
    for block in iter(lambda: stream.read(1 << 20), b""):
        digest.update(block)
    return digest.hexdigest()


def digest(path, algorithm="sha256"):
    with path.open("rb") as stream:
        return stream_digest(stream, algorithm)


def sha256_digest(value):
    if len(value) != 64 or any(character not in "0123456789abcdefABCDEF" for character in value):
        raise argparse.ArgumentTypeError("expected exactly 64 hexadecimal SHA-256 characters")
    return value.lower()


def verify_resume_manifest(resume, expected_sha256):
    resume = resume.resolve()
    manifest = resume / "manifest.json"
    if not resume.is_dir() or not manifest.is_file():
        raise ValueError(f"Resume checkpoint lacks manifest.json: {resume}")
    if digest(manifest) != expected_sha256:
        raise ValueError(f"Resume checkpoint manifest differs from the independently trusted SHA-256: {manifest}")
    return resume


def resume_override(resume):
    value = str(resume)
    if "${" in value:
        raise ValueError(f"Resume checkpoint path must not contain config interpolation syntax: {resume}")
    return f"trainer.load_checkpoint_path={json.dumps(value)}"


def restore_source(work):
    source = work / "source"
    if not source.exists():
        work.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "-c", "core.autocrlf=false", "--branch", SOURCE_BRANCH, str(HERE / "source.bundle"),
                        str(source)], check=True)
    head = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    dirty = subprocess.check_output(["git", "-C", str(source), "status", "--porcelain"], text=True)
    if head != SOURCE or dirty:
        raise ValueError(f"Expected an unmodified checkout of {SOURCE}: {source}")
    return source


def verify_inputs(inputs, manifest):
    for name in ("train.parquet", "dev.parquet"):
        path = inputs / name
        if not path.is_file() or digest(path) != manifest["files"][name]["sha256"]:
            raise ValueError(f"Missing or changed frozen input: {path}")


def model_loader_files(model):
    """Return every model/processor artifact that local loaders can select."""
    names = set()
    symlink_dirs = []
    for path in model.rglob("*"):
        relative = path.relative_to(model)
        if any(part in IGNORED_MODEL_DIRS for part in relative.parts):
            continue
        if path.is_symlink() and path.is_dir():
            symlink_dirs.append(relative.as_posix())
            continue
        if path.is_file() and any(fnmatch.fnmatchcase(path.name, pattern) for pattern in MODEL_LOADER_PATTERNS):
            names.add(relative.as_posix())
    if symlink_dirs:
        raise ValueError(f"Model directory contains unverified symlinked directories: {sorted(symlink_dirs)}")
    return names


def verify_model(model, identity):
    expected_names = set(identity["files"])
    extra_names = sorted(model_loader_files(model) - expected_names)
    if extra_names:
        raise ValueError(
            "Model directory contains unexpected model/config files that could shadow pinned artifacts: "
            f"{extra_names}"
        )
    for name, expected in identity["files"].items():
        path = model / name
        if not path.is_file() or path.stat().st_size != expected["bytes"]:
            raise ValueError(f"Missing or changed model file: {path}")
        if "sha256" in expected:
            matches = digest(path) == expected["sha256"]
        else:
            content = path.read_bytes()
            matches = hashlib.sha1(f"blob {len(content)}\0".encode() + content).hexdigest() == expected["git_blob_sha1"]
        if not matches:
            raise ValueError(f"Model digest differs from the pinned revision: {path}")


def isolated_network_command(command, unshare=None):
    """Run a command in a fresh namespace whose only interface is loopback."""
    if unshare is None:
        unshare = shutil.which("unshare")
    if not unshare:
        raise ValueError("Training requires util-linux unshare for Ray network isolation")
    return [unshare, "--user", "--map-root-user", "--net", "--", *command]


def train(args, source):
    manifest = json.loads((HERE / "split_manifest.json").read_text(encoding="utf-8"))
    inputs = (args.inputs or args.work_dir / "data").resolve()
    verify_inputs(inputs, manifest)
    identity = json.loads((HERE / "model-identity.json").read_text(encoding="utf-8"))
    model = (args.model or args.work_dir / "model-snapshot").absolute()
    if args.model is None and not model.exists():
        from huggingface_hub import snapshot_download

        snapshot = snapshot_download(identity["repo"], revision=identity["revision"],
                                     allow_patterns=list(identity["files"]))
        model.symlink_to(snapshot, target_is_directory=True)
    verify_model(model, identity)

    manifest["processor"]["model"] = str(model)
    local_manifest = args.work_dir / "data" / "split_manifest.json"
    local_manifest.parent.mkdir(parents=True, exist_ok=True)
    if local_manifest.exists():
        if json.loads(local_manifest.read_text(encoding="utf-8")) != manifest:
            raise ValueError(f"Existing split manifest differs: {local_manifest}")
    else:
        local_manifest.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    checkpoints = args.work_dir / "checkpoints" / "qwen25vl3b_b512_seed1"
    if args.resume is None and checkpoints.is_dir() and any(checkpoints.iterdir()):
        raise ValueError(f"Existing checkpoints in {checkpoints}. Supply --resume or use a different --work-dir.")
    command = [sys.executable, "-u", str(HERE / "run_main.py"), f"config={HERE / 'train.yaml'}",
               f"data.train_files={inputs / 'train.parquet'}", f"data.val_files={inputs / 'dev.parquet'}",
               f"data.split_manifest={local_manifest}", f"worker.actor.model.model_path={model}",
               f"worker.actor.model.tokenizer_path={model}", f"trainer.save_checkpoint_path={checkpoints}",
               f"trainer.stop_after_step={args.stop_after}"]
    if args.resume is not None:
        command.append(resume_override(args.resume))
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(source), str(HERE)]), PYTHONHASHSEED="0",
               HF_HUB_OFFLINE="1", FLASH_ATTENTION_DETERMINISTIC="1", CUBLAS_WORKSPACE_CONFIG=":4096:8",
               VLLM_USE_V1="1", VLLM_ENABLE_V1_MULTIPROCESSING="0", VLLM_ATTENTION_BACKEND="FLASH_ATTN",
               VLLM_USE_FLASHINFER_SAMPLER="0", RAY_DEDUP_LOGS="0", NCCL_SOCKET_IFNAME="lo",
               NCCL_IB_DISABLE="1", NCCL_P2P_DISABLE="1", TORCH_NCCL_AVOID_RECORD_STREAMS="1")
    for inherited_address in ("MY_HOST_IP", "MY_HOST_IPV6", "RAY_ADDRESS"):
        env.pop(inherited_address, None)
    subprocess.run(isolated_network_command(command), cwd=source, env=env, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "train"))
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--inputs", type=Path, help="directory with the frozen train.parquet and dev.parquet")
    parser.add_argument("--model", type=Path, help="existing pinned model snapshot")
    parser.add_argument("--resume", type=Path, help="full checkpoint made with the same model/data paths and config")
    parser.add_argument("--resume-manifest-sha256", type=sha256_digest,
                        help="independently trusted SHA-256 of the resume checkpoint's manifest.json")
    parser.add_argument("--stop-after", type=int, default=150, choices=range(1, 151), metavar="1..150")
    args = parser.parse_args()
    if (args.resume is None) != (args.resume_manifest_sha256 is None):
        parser.error("--resume and --resume-manifest-sha256 must be supplied together")
    args.work_dir = args.work_dir.resolve()
    try:
        if args.resume is not None:
            args.resume = verify_resume_manifest(args.resume, args.resume_manifest_sha256)
        source = restore_source(args.work_dir)
        if args.command == "prepare":
            print(f"Prepared {SOURCE} at {source}")
        else:
            train(args, source)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Shuffle-R1: {exc}\n")


if __name__ == "__main__":
    main()
