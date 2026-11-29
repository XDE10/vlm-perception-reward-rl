# 数据接入与复现分层说明（Data Setup）

本仓库通过 `.gitignore` 将大型数据文件排除在 Git 之外，默认读写 `./data/`（可通过环境变量 `VLM_GEO_DATA_DIR` 覆盖，[`scripts/run_cfgeo_probe.py`](../scripts/run_cfgeo_probe.py) 与 `vlm-geo` CLI 均已贯通该环境变量）。

不同复现层次所需外部输入如下：

## 1. 用冻结题单跑 `CF-Geo` 与视觉依赖探针（公开自动下载）

直接运行 `bash scripts/run_probe.sh base_3b` 时，[`scripts/run_cfgeo_probe.py`](../scripts/run_cfgeo_probe.py) 会按固定 revision 自动从 Hugging Face Hub 下载 `hiyouga/geometry3k` 的 `validation` 与 `test` Parquet 到 `$VLM_GEO_DATA_DIR/project3_sources/geometry3k/data/`，并对照 [`configs/public_sources_ledger.json`](../configs/public_sources_ledger.json) 校验字节大小与 SHA-256，随后结合仓库自带的无版权补丁 [`configs/evaluation/cfgeo.json`](../configs/evaluation/cfgeo.json) 在白底 RGB 画布上原位重构 `cf_k1` / `cf_k2` 图像。

## 2. 从公开原料重建评测题单 `eval_sets.json`

运行 `python -m scripts.data.build_eval_sets --sources data/project3_sources --out <out.json>` 需要：
1. 提前备齐 [`configs/public_sources_ledger.json`](../configs/public_sources_ledger.json) 中锁定的 **6 个公开文件**（2 份 Geometry3K Parquet + 4 份 InterGPS ZIP：`train.zip`、`val.zip`、`test.zip`、`logic_forms.zip`），脚本会在构建前校验全部文件摘要；
2. 环境中已安装 `math-verify`（属于 `requirements/train-gpu.txt`，不包含在纯 CPU `pip install -e ".[dev]"` 中，用于候选参考答案等价性校验）。

## 3. 复算历史分数与启动完整训练（需外部批准包 / 归档产物）

- **协议 v3 批准数据包（609 训练 + 82 验证）**：将维护者批准数据包解压至 `./data/`，保留以下相对路径：
  - `data/portable_release/manifest.json` 与 `project3_train_fact_pruned.jsonl`
  - `data/project3_audit/intergps_annotations.jsonl`
  - 清单中引用的相对图像路径

  核对数据与登记表完整性：

  ```bash
  vlm-geo doctor
  python -m scripts.training.register_runs --check
  ```

- **Shuffle-R1 去污训练集（27,436 训练 + 256 内部 dev）**：将冻结后的 `train.parquet`、`dev.parquet` 放入 `./data/shuffle_r1/`（SHA-256 校验值见 [`shuffle_r1/split_manifest.json`](../shuffle_r1/split_manifest.json)），随后按 [`shuffle_r1/README.md`](../shuffle_r1/README.md) 启动单卡训练。
- **历史六基准判分与三方泄露分层主表**：[`shuffle_r1/evaluate.py`](../shuffle_r1/evaluate.py) 交付原始生成 JSONL；历史外部判分、离线复核及三方重合分层逐题标签存于归档产物中，未打包在最小公开仓库内。
