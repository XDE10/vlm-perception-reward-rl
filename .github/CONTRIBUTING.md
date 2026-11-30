# Contributing

Use [GitHub Issues](https://github.com/XDE10/vlm-perception-reward-rl/issues) for bugs, reproducibility questions, and proposals. Include the commit, operating system, Python version, command, and the shortest relevant error output. For evaluation changes, include the condition, input identity, and scoring protocol. Please report vulnerabilities privately through the [security policy](SECURITY.md).

From the repository root, install the development extras and run the CPU checks.

```bash
python -m pip install -e ".[dev]"
vlm-geo doctor
python -m scripts.training.register_runs --check
python -m pytest -q
```

In pull requests, describe what changed and the checks you ran. Keep frozen experiment identities and historical results traceable. Leave generated outputs, checkpoints, credentials, and large datasets outside Git. Document external inputs and hardware requirements for any reproduction claim.

简体中文和英文的上手说明均在 [仓库首页](../README.md)。报告问题时请附提交号、环境、命令和最短错误信息。漏洞请走私密报告入口。
