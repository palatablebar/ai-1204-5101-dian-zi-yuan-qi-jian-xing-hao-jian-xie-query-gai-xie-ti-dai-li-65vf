> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 电子元器件型号简写查询改写与替代料词典换版 (`elec_bom_query`)

面向硬件工程师电子元器件 BOM 检索场景的纯 Python 3.11 标准库后端服务，将多字节/全角简写检索词与封装温区替代料词典转化为规范化料号改写树、温度校准排序列表以及停产禁用料号拦截单。

## 核心能力

- **M1 `part_tokenizer`**：多字节 CJK、全角字符、电学连字（`℃`/`㎌`/`Ω`/`μ`）及零宽字符清洗切分，精确保留原文字符级与 UTF-8 字节级 Offset 映射。
- **M2 `package_normalizer`**：SMD 英制/公制封装换算（如 `2012M <-> 0805`）、IC 封装别名归一、被动器件 SI 单位与 EIA 三位码解析（`0.1uF`/`100nF`/`104K`、`4K7`/`4.7kΩ`、`2R2`），以及工作温区与车规等级（AEC-Q200/Q100）归一。
- **M3 `bom_synonym_graph`**：基于活跃词典版本编译双向替代料同义图，采用 Tarjan 强连通分量检测与路径祖先防环机制消除同义环，通过受控束搜索（Beam Search）与电学参数兼容护栏防止扇出爆炸与耐压/介质降级漂移。
- **M4 `eol_compliance_gate`**：按版本化规则执行停产（EOL）、禁用（PROHIBITED）、RoHS 不合规与不推荐新设计（NRND）拦截，严格按 UTC 半开生效窗 `[effective_from, effective_until)` 与严重度优先级生成结构化拦截单。
- **M5 `temp_grade_ranker`**：基于最大偏移 Log-Sum-Exp 的数值稳定温度缩放 Softmax、验证集 NLL 温度校准与 ECE/Brier 指标评估，以及基于自由能与最大 Logit 的 OOD / 低覆盖拒识门控。
- **M6 `lexicon_release_ctrl`**：SQLite WAL 模式下的词典世代管理、乐观锁提交（`expected_version`）、确定性灰度切流（Canary Split）、版本回滚与规范化 `config_hash` 广播；每次指针切换单调递增 `routing_epoch`。
- **M7 `rewrite_audit_log`**：每次改写执行的 WAL 审计台账持久化、临时文件 `fsync + os.replace` 原子 JSON 导出，以及跨词典版本的确定性回放核验。
- **M8 双版灰度驻留池（`core/edition_pool.py`）**：M3/M4 各持线程安全有界 LRU 世代池，稳定版+灰度版双槽常驻、每槽独立缓存，交替查料零全图重编译；第三世代按 LRU 驱逐以守住内存上限；撤回/回滚经路由 epoch 即时清空旧版派生结果（无旧稿残留），并发下只读单一不可变世代（无新旧撕裂图谱）。

## 快速运行（零第三方依赖）

仅依赖 Python 3.11 标准库，无需安装任何第三方包。

```bash
# 运行标准样例批处理（输出结构化 JSON 与确定性回放结果）
PYTHONPATH=src python3 -m elec_bom_query.cli demo

# 运行脏数据与降级样例（全角连字、跨时区停产窗口、同义环、OOD 噪声）
PYTHONPATH=src python3 -m elec_bom_query.cli degraded

# 单条简写改写
PYTHONPATH=src python3 -m elec_bom_query.cli rewrite \
  --query "贴片电容 0805 100nF 50V X7R ±10% -40~125℃" \
  --eval-time "2026-06-15T00:00:00Z"

# 启动内置 HTTP 诊断与改写服务
PYTHONPATH=src python3 -m elec_bom_query.server --host 127.0.0.1 --port 8000 --db /tmp/elec_bom_query.db

# 运行全部单元测试与端到端集成测试
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

## 容器部署

```bash
docker compose up --build
# 服务映射至宿主机 18301 -> 容器 8000
curl http://127.0.0.1:18301/healthz
curl http://127.0.0.1:18301/routes
```

## 文档索引

- 接口契约、状态传播与配置说明见 [docs/SPEC.md](docs/SPEC.md)
- 模块边界与技术陷阱核验登记见 [docs/DEPTH.md](docs/DEPTH.md)
