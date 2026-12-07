> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 组培兰花瓶苗多路召回与寒潮冻害及检疫禁运履约联动 (`orchid_flask_recall`)

面向花卉组培基地调度员与温室采购方的瓶苗检索、履约拦截与出瓶配额引擎，采用 Python 3.11 纯标准库实现，无第三方运行时依赖。

## 核心能力

- **查询清洗与缺省兜底 (`flask_query_intake`)**：去除 BOM/零宽字符、执行全半角 NFKC 归一、保留原始字符与 UTF-8 字节偏移，并补全组培代数（默认 `F3`）、培养基（默认 `1/2MS`）与目的温区参数。
- **三路异构召回与尺度不变融合 (`nursery_multi_recall`)**：结合品种词项 Okapi BM25、6 维温光适宜度余弦匹配与货架期协同亲和度，采用 RRF 秩融合与分位数校准避免单路尺度放大垄断排序。
- **寒潮冻害与检疫禁运仲裁 (`frost_quarantine_gate`)**：按 `疫区禁运 (100) > 寒潮锁仓 (70) > 货架期保护 (50) > 基线放行 (10)` 显式优先级裁决，基于 UTC 半开区间 `[effective_from, effective_until)` 判定且结果与规则输入顺序无关。
- **IPS 去偏、稳定校准与 OOD 拒识 (`orchid_ips_calibrator`)**：实施曝光位置逆倾向纠偏、局部极值平移 LogSumExp/Softmax 温度校准，并利用 Helmholtz 自由能阈值拦截分布外噪声查询。
- **苗床整数配额守恒 (`bench_quota_mixer`)**：按组培苗床产区库存上限与权重执行最大余额法（Largest Remainder）整数配额分配，保证舍入零漂移。
- **规则版本库与广播失效 (`quarantine_rule_hub`)**：基于 SQLite WAL `BEGIN IMMEDIATE` 乐观锁发布/回切寒潮与检疫规则版本，生成新 `config_hash` 并即时失效下游三模块缓存。
- **防篡改台账与原子导出 (`orchid_dispatch_log`)**：记录带 SHA-256 哈希链的放行/拦截凭证，通过同目录临时文件 + `fsync` + `os.replace` 原子导出 JSON 清单。
- **离线检索与拦截评测 (`flask_recall_eval`)**：计算 Recall@K、NDCG@K、MRR@K 与拦截精确率/召回率/F1，安全区分空正例、空命中与全负样本桶。

## 快速运行

```bash
# 运行完整单元测试（54+ 条）
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v

# 运行样例全链路演示与脏数据退化核验
PYTHONPATH=src python3 -m orchid_flask_recall.cli demo
PYTHONPATH=src python3 -m orchid_flask_recall.cli degraded

# 启动标准库 HTTP API（本地默认 8000，Compose 映射 19409:8000）
PYTHONPATH=src python3 -m orchid_flask_recall.api_handler --host 0.0.0.0 --port 8000
```

## 容器启动

```bash
docker compose up --build -d
curl -s http://127.0.0.1:19409/healthz
docker compose down --remove-orphans
```
