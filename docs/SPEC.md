# 组培兰花瓶苗多路召回与履约联动 数据与算法规格 (`SPEC`)

## 1. 数据结构与字段契约

### 1.1 查询清洗输入与输出 (`flask_query_intake`)
- `FlaskQueryRequest`：`query_id: str`、`raw_text: str`、`destination_region: str | None`、`forecast_temp_c: float | None`、`requested_flasks: int | None`、`target_shelf_days: int | None`、`heated_pack: bool`、`timestamp_utc: str`。
- `NormalizedFlaskQuery`：输出规范化文本、分词序列、`TokenSpan`（保留原文 `[char_start, char_end)` 与 UTF-8 `[byte_start, byte_end)` 精确切片）、属名/花色/代数（缺省 `F3`）/培养基（缺省 `1/2MS`）、目标温光参数与 `defaults_applied`、`warnings` 清单。
- 偏移不变量：`raw_text[char_start:char_end] == raw_text.encode("utf-8")[byte_start:byte_end].decode("utf-8")`。

### 1.2 苗库批次与三路召回 (`nursery_multi_recall`)
- `FlaskLotRecord`：包含 `lot_id`、`cultivar`、`genus`、`color`、`generation`、`medium`、`bench_zone`、`origin_region`、`available_flasks`、`opt_temp_c`、`min_safe_temp_c`、`lux_klux`、`humidity_rh`、`osmolarity_ms`、`shelf_days_left`、`exposure_pos`、`historical_cvr`、`co_cultivars`。
- 三路分值计算：
  - **BM25 词项召回**：$k_1=1.5, b=0.75$，$\text{IDF}(t)=\ln\left(\frac{N-\text{df}(t)+0.5}{\text{df}(t)+0.5}+1\right)$。
  - **温光适宜度向量**：6 维特征向量 `[opt_temp_c/30, max(0, min_safe_temp_c)/25, lux_klux/5, humidity_rh/100, osmolarity_ms/5, gen_stage/3]`，计算余弦相似度并扣除温差罚项 $0.02|\Delta T|$。
  - **货架期协同匹配**：剩余货架期充裕度加权历史共现品种亲和度与库存覆盖比。
- **尺度不变融合**：
  - `rrf` 模式：$\text{Score}(d)=\sum_{c}\frac{w_c}{k_{\text{rrf}}+\text{rank}_c(d)}$，默认 $k_{\text{rrf}}=60$。
  - `quantile` 模式：$\text{Score}(d)=\sum_{c}w_c\cdot\frac{N-\text{rank}_c(d)}{\max(N-1,1)}$。
  - 任意通道原始分乘以正常数 $\alpha>0$ 时，通道内排名不变，融合排序完全保持一致。

## 2. 寒潮与检疫仲裁规格 (`frost_quarantine_gate`)
- 规则优先级固定排序：`QUARANTINE_EMBARGO (100) > FROST_LOCKDOWN (70) > EXPIRY_GUARD (50) > BASELINE_RELEASE (10)`。
- 生效时间窗采用 UTC 严格半开区间 `[effective_from, effective_until)` 判定。
- 决策码：`BLOCK_QUARANTINE`（禁售）、`HOLD_FROST`（冻害锁仓）、`ALLOW_INSULATED`（加温箱有条件放行）、`HOLD_SHELF`（货架期不足滞留）、`RELEASE`（正常出瓶）。

## 3. IPS 纠偏、概率校准与 OOD 拒识 (`orchid_ips_calibrator`)
- 曝光倾向度：$p(\text{pos})=\max(p_{\min},\min(1.0,\text{pos}^{-\eta}))$，逆倾向权重 $w_{\text{ips}}=1/p(\text{pos})$。
- 数值稳定对数和与概率：
  $$\text{LSE}(z)=m+\ln\sum_i \exp(z_i-m),\quad m=\max_i z_i$$
  $$P_i=\exp\left(\frac{z_i}{T}-\text{LSE}(z/T)\right)$$
  相对 `decimal.Decimal` 高精度参考实现误差容限 $\text{atol} < 10^{-6}$。
- Helmholtz 自由能：$E(z;T)=-T\cdot\text{LSE}(z/T)$；当 $E(z;T) > \tau_{\text{ood}}$ 时置 `is_ood=True` 并触发拒识。

## 4. 苗床整数配额、规则乐观锁与评测 (`bench_quota_mixer` / `quarantine_rule_hub` / `flask_recall_eval`)
- 最大余额法基于 `Decimal(prec=28)` 先锁定触发容量上限 `capacity_cap` 的组别，再对余下组别按最大小数余额顺序分配剩余整数瓶，保证 $\sum_g a_g = \min(Q_{\text{req}}, \sum_g \text{cap}_g)$。
- `quarantine_rule_hub` 所有状态变更均在 SQLite `BEGIN IMMEDIATE` 中核验 `expected_version == active_version`，并在提交后生成 16 位十六进制 `config_hash` 广播失效三个下游模块缓存。
- 离线评测明确返回 `EMPTY_RELEVANT_SET`、`EMPTY_PREDICTIONS`、`ALL_NEGATIVE_BUCKET` 与 `ZERO_TOTAL_CASES` 状态码，无除零异常。
