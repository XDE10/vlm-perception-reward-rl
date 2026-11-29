# 数据接入说明（Data Setup）

本仓库通过 `.gitignore` 将大型数据文件排除在 Git 之外，所有脚本默认读写 `./data/`（可通过环境变量 `VLM_GEO_DATA_DIR` 覆盖）。

## 1. `CF-Geo` 与视觉依赖探针（全自动下载）

直接运行 `bash scripts/run_probe.sh base_3b` 时，[`scripts/run_cfgeo_probe.py`](../scripts/run_cfgeo_probe.py) 会自动从 Hugging Face Hub 下载 `hiyouga/geometry3k` 的 `validation` 与 `test` Parquet 文件到 `./data/project3_sources/geometry3k/data/`，并结合仓库自带的无版权补丁 [`configs/evaluation/cfgeo.json`](../configs/evaluation/cfgeo.json) 原位重构 `cf_k1` / `cf_k2` 图像。

## 2. 协议 v3 批准数据包（609 训练 + 82 验证）

将批准数据包解压至 `./data/`，保留以下相对路径：
- `data/portable_release/manifest.json` 与 `project3_train_fact_pruned.jsonl`
- `data/project3_audit/intergps_annotations.jsonl`
- 清单中引用的相对图像路径

核对数据与登记表完整性：

```bash
vlm-geo doctor
python -m scripts.training.register_runs --check
```

## 3. Shuffle-R1 去污训练集（27,436 训练 + 256 内部 dev）

将冻结后的 `train.parquet`、`dev.parquet` 放入 `./data/shuffle_r1/`（SHA-256 校验值见 [`shuffle_r1/split_manifest.json`](../shuffle_r1/split_manifest.json)），随后按 [`shuffle_r1/README.md`](../shuffle_r1/README.md) 启动单卡训练。
