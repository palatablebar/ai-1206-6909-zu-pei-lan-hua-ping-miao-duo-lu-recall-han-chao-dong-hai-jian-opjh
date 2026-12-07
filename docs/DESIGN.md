# 组培兰花瓶苗多路召回与寒潮冻害及检疫禁运履约联动 设计文档

## 1. 项目定位与核心目标
- **应用领域**：AI/ML - 搜索与推荐（花卉组培苗检索与冷链履约联动）
- **工程定位**：基于 Python 3.11 纯标准库构建 8 个独立业务子包、SQLite WAL 规则与台账存储、命令行工具及 JSON HTTP 接口，完成从采购检索清洗到可出瓶苗池配额与冻害疫区拦截的完整决策链路。
- **目标场景**：组培兰花基地调度员、温室采购员与植保合规人员在冬季寒潮与跨区检疫期间检索可用瓶苗批次，筛选出可安全出瓶的组合，并留存可核验的拦截凭证。

## 2. 系统模块划分与调用入口
| 子系统模块 | 核心职责 | 对外入口 | 核心实现 | 测试套件 |
|---|---|---|---|---|
| `flask_query_intake` | 花色/代数/培养基清洗、全半角归一与缺省兜底 | `POST /api/query/normalize` | `src/orchid_flask_recall/flask_query_intake/` | `tests/test_flask_query_intake.py` |
| `nursery_multi_recall` | BM25、温光向量、货架期协同三路召回与 RRF/分位数融合 | `POST /api/recall/search` | `src/orchid_flask_recall/nursery_multi_recall/` | `tests/test_nursery_multi_recall.py` |
| `frost_quarantine_gate` | 疫区禁运、寒潮锁仓、货架期与基线放行优先级仲裁 | `POST /api/gate/arbitrate` | `src/orchid_flask_recall/frost_quarantine_gate/` | `tests/test_frost_quarantine_gate.py` |
| `orchid_ips_calibrator` | IPS 位置逆倾向纠偏、平移 LogSumExp 校准与自由能拒识 | `POST /api/calibrate/score` | `src/orchid_flask_recall/orchid_ips_calibrator/` | `tests/test_orchid_ips_calibrator.py` |
| `bench_quota_mixer` | 苗床产区与品种整数配额最大余额法精确守恒分配 | `POST /api/quota/allocate` | `src/orchid_flask_recall/bench_quota_mixer/` | `tests/test_bench_quota_mixer.py` |
| `quarantine_rule_hub` | 规则版本发布/回切、WAL 乐观锁与三模块缓存广播失效 | `POST /api/rules/publish` / `rollback` | `src/orchid_flask_recall/quarantine_rule_hub/` | `tests/test_quarantine_rule_hub.py` |
| `orchid_dispatch_log` | 出瓶放行与拦截哈希链台账、`os.replace` 原子导出 | `GET /api/dispatch/ledger` / `POST /api/dispatch/export` | `src/orchid_flask_recall/orchid_dispatch_log/` | `tests/test_orchid_dispatch_log.py` |
| `flask_recall_eval` | Recall@K / NDCG@K / 拦截指标离线评测与空态防护 | `CLI eval` / `POST /api/eval/offline` | `src/orchid_flask_recall/flask_recall_eval/` | `tests/test_flask_recall_eval.py` |

## 3. 关键边界条件与防错设计
| 边界场景 | 潜在风险 | 本项目设计策略 | 代码实现 | 验证测试 |
|---|---|---|---|---|
| 异构召回通道分数尺度悬殊 | BM25 分值放大后吞没温光向量与货架期信号 | 采用秩倒数融合（RRF）与经验分位数校准，仅依赖通道内排序 | `src/orchid_flask_recall/nursery_multi_recall/service.py` | `tests/test_nursery_multi_recall.py` |
| 多条冻害与疫区规则同时命中 | 按列表书写顺序覆盖裁决，导致疫区苗误放行 | 固定 `疫区禁运(100) > 寒潮锁仓(70) > 货架期(50) > 基线(10)` 排序并记录被覆盖规则 | `src/orchid_flask_recall/frost_quarantine_gate/service.py` | `tests/test_frost_quarantine_gate.py` |
| 极端 Logits 与分布外噪声查询 | `exp` 溢出产生 `NaN` 或对无关噪词高置信放行 | 局部极值平移 LogSumExp/Softmax 稳定计算，结合 Helmholtz 自由能阈值拒识 | `src/orchid_flask_recall/orchid_ips_calibrator/service.py` | `tests/test_orchid_ips_calibrator.py` |
| 多苗床整数瓶数分摊舍入尾差 | 各区独立四舍五入导致总瓶数少发或超发 | 采用 `Decimal` 高精度最大余额法与产能上限重分配，保证零漂移 | `src/orchid_flask_recall/bench_quota_mixer/service.py` | `tests/test_bench_quota_mixer.py` |
| 并发提交过期规则版本及缓存残留 | 旧版本覆盖新规则，或下游继续复用旧版门禁与校准结果 | WAL `BEGIN IMMEDIATE` 校验 `expected_version`，更新 `config_hash` 并广播失效三模块缓存 | `src/orchid_flask_recall/quarantine_rule_hub/service.py` | `tests/test_quarantine_rule_hub.py` |
| 离线评测零正例与全负样本桶 | `IDCG=0` 或正例数为零触发 `ZeroDivisionError` | 显式区分 `EMPTY_RELEVANT_SET`、`EMPTY_PREDICTIONS` 与 `ALL_NEGATIVE_BUCKET` 状态码 | `src/orchid_flask_recall/flask_recall_eval/service.py` | `tests/test_flask_recall_eval.py` |

## 4. 核心一致性与工程不变式
- **版本单调与缓存一致性**：`quarantine_rule_hub` 每次发布或回切均在 `BEGIN IMMEDIATE` 事务内推进单调递增版本号并生成新 `config_hash`，同步清除 `frost_quarantine_gate`、`orchid_ips_calibrator` 与 `orchid_dispatch_log` 的旧缓存。
- **配额整数守恒**：任意合法权重与库存上限输入下，`bench_quota_mixer` 输出的各苗床及单批拾取瓶数之和严格等于 `min(requested_total, sum(caps))`，舍入偏差恒为 `0`。
- **防篡改台账与原子导出**：`orchid_dispatch_log` 按 `seq_id` 串接 `prev_digest` 与规范载荷 SHA-256 摘要，且 JSON 导出先写同目录临时文件、落盘 `fsync` 后通过 `os.replace` 替换目标路径。

## 5. 当前范围与运行边界
- 全栈基于 Python 3.11 标准库离线运行，不依赖外部向量库、在线权重下载或第三方服务。
- 已知非目标范围：不包含温室传感器实时硬件采集协议、跨境电子植物检疫证书签章网关及物流承运商实时运单回调。
