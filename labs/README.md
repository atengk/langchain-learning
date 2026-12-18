# 实验单元目录（Labs）

本目录按课程进度存放 16 个独立可运行的 Python 实验单元（`lab-01-structured-agent` 至 `lab-16-serving-and-resilience`），每个子目录均为根 `uv` workspace 的独立成员包。

## 标准目录结构

```text
labs/lab-XX-<slug>/
├── pyproject.toml           # 独立 workspace member（依赖 langchain-learning）
├── src/lab_XX_<slug>/       # 业务源码（含 # region <name> 切片供文档单一信源引用）
├── tests/                   # 默认离线单测 + @pytest.mark.live 真网冒烟
└── capture.py               # 供视觉资产流水线一键采集双模实跑截图的入口
```
