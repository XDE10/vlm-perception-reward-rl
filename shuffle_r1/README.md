# Shuffle-R1 单卡训练和公开评测

本路线使用 Qwen2.5-VL-3B-Instruct 固定 revision、审计去污后的 27,436 行训练和按图像家族隔离的 256 行内部 dev。逻辑更新批次与目标归一化保持为 B512/G128/n16（PTS 保留比 0.5、ABS replay=8），最多训练 `max_steps=150`（`drop_last=True` 下每轮 53 批，即 2 个完整 dataloader epoch 加 44 批，共 600 次优化器更新）。依赖为 Linux x86_64、Python 3.12、CUDA 12.8 和一张与正式运行同级的 Blackwell GPU。正式运行使用 Colab G4（RTX PRO 6000 Blackwell Server Edition）。[模型与数据身份](split_manifest.json) · [150 步结果](../docs/results.md)

> **与上游 8 卡配置的差异及边界披露**：
> - **保留内容**：逻辑更新批次（`B512/G128/n16`）、参考 DP=8 / 参考微批=4 的目标归一化分母、PTS/ABS、冻结视觉塔与 AdamW `1e-6`。该证据支持“逻辑更新与目标归一化一致”，不代表跨硬件 rollout 轨迹或逐步权重比特一致。
> - **像素上限差异**：本路线训练 `max_pixels=1,000,000`（上游 `examples/config.yaml` 默认 `4,194,304`）；六套公开基准评测 `evaluate.py` 使用 `4,194,304`；三方探针 `run_cfgeo_probe.py` 使用 `1,000,000`。
> - **执行与预算差异**：单卡改用 `micro_batch_size=1`、每 16 个 prompt 分块 rollout、`enforce_eager=true`、`use_torch_compile=false`、`use_orig_params=true`、`disable_kl=true`（关闭参考模型遥测）、`max_steps=150`（而非完整 20 epoch）；内部 dev 从第 25 步（`58.2%`）至第 150 步（`59.0%`）仅增加 `+0.8 pp`，后 125 步对公开六基准的边际收益尚未经第 25 步同口径对照验证。

## 安装和训练

```bash
python shuffle_r1/run.py prepare --work-dir runs/shuffle-r1
bash shuffle_r1/install.sh .venv-shuffle
source .venv-shuffle/bin/activate
export LD_PRELOAD="$VIRTUAL_ENV/nccl/nvidia/nccl/lib/libnccl.so.2"
```

第一条命令可单独执行，无需 GPU。它从 [source.bundle](source.bundle) 还原单卡源码提交 `1a7fb4b67e02a6b41cde437d7edc074ddd5a22e6`。外部软件包、模型缓存与 checkpoint 需要留出充足的本地空间，单张卡运行原方案预留约 140 GiB。

向仓库维护者取得冻结的 `train.parquet`、`dev.parquet`，放到 `runs/shuffle-r1/data/`。启动器按清单核对 Parquet SHA256 与固定模型快照，默认从 Hugging Face 下载模型。已有快照可用 `--model` 指定。训练的输出保存在 `runs/shuffle-r1/checkpoints/`。

```bash
python shuffle_r1/run.py train --work-dir runs/shuffle-r1
```

用同一工作目录和环境重新执行，加 `--resume /path/to/global_step_N --resume-manifest-sha256 <sha256>` 从完整 checkpoint 恢复。SHA-256 必须通过 checkpoint 目录及其提供方之外的可信渠道取得；不要根据待恢复目录自行计算，也不要接受同一低信任提供方附带的摘要。启动器会在载入训练源码前核对 `manifest.json`，内嵌训练器随后核对清单中的全部文件摘要、原绝对输入和模型路径及配置身份。可用 `--stop-after 1` 试验一次 checkpoint 写入，安全保存该 checkpoint 清单的 SHA-256，之后从该完整断点接着训练。

### Ray 网络隔离

Ray 控制面不提供可作为安全边界的应用层认证。`train` 启动器因此要求 Linux 提供 util-linux `unshare` 和用户命名空间支持，并在只包含 `lo` 的新网络命名空间中启动整个 Ray 进程树。`run_main.py` 会在导入或启动 Ray 前再次核对可见网卡，仅允许 `127.0.0.1` 作为节点地址，并关闭 Dashboard；Ray、GCS、agent 及 worker 的动态监听端口因而只能从该命名空间内部访问。无法建立或验证这一隔离边界时，训练会直接失败，不应绕过该检查或将 `run_main.py` 放到带非回环网卡的命名空间中单独运行。

## 公开评测生成

下载 [固定版本的 MM_Eval.zip](https://huggingface.co/datasets/XenoZLH/MM_Eval/resolve/476ee7d0d3919299eeeca135548a13440bc0751c/MM_Eval.zip)，解包并定位包含 `mathverse/`、`ChartQA_test/` 等子目录的目录。准备本地 HF 格式权重目录。

> **历史导出器适用范围说明**：[export_step150.py](export_step150.py) **仅用于维护者归档的特定第 150 步 checkpoint**（脚本硬编码了该历史归档 `manifest.json` 的 SHA-256 与 825 tensor 布局），第三方自行重新训练（即使同样跑满 150 步）**不能直接使用该脚本导出**。

```bash
# 仅限维护者历史归档的特定 step-150 checkpoint：
python shuffle_r1/export_step150.py --source /path/to/archived_global_step_150 --manifest /path/to/archived_global_step_150/manifest.json --out runs/shuffle-r1/model-150
python shuffle_r1/evaluate.py --work-dir runs/shuffle-r1 --data /path/to/extracted/data --dataset-archive /path/to/MM_Eval.zip --suite mathverse --model runs/shuffle-r1/model-150 --out runs/shuffle-r1/mathverse.jsonl
```

评测支持 `mathverse`、`mathvision`、`mathvista`、`wemath`、`hallubench`、`chartqa`。用 `--check-only` 验证题库和提示输入，无需 GPU 或模型。用 `--start`、`--stop` 运行固定顺序的区间，每个区间使用新输出文件。**`evaluate.py` 的交付物是原始生成 JSONL**（保存题目 ID、种子、真实生成、参考答案、结束原因及输入哈希），供下游判分；历史六基准分数包含外部判分与仅应用于本项目模型的离线复核。另外，历史预处理 [`evaluation_prompts.py`](evaluation_prompts.py) 为保持与原 150 步评测一致而冻结了既有行为（文件路径分支通过 `.convert("RGB")` 丢弃 alpha，内存 `PIL.Image` 分支绕过 `load_image()`）。

上游出处为 [xiaomi-research/shuffle-r1](https://github.com/xiaomi-research/shuffle-r1/tree/b863694f25d38d0e118761363dc5897bb9625e82)。[上游许可证](UPSTREAM-LICENSE)随源码保留。
