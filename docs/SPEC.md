# 系统契约与接口规范 (`SPEC.md`)

## 1. 架构与模块依赖拓扑（严格 DAG）

系统采用 7 个物理隔离的领域子包、1 个共享 WAL 基础设施模块（`core/wal_registry.py`）与 1 个跨模块双版驻留池基础设施（M8 `core/edition_pool.py`），跨模块导入严格限制在公开门面（`__init__.py`、`contracts.py`、`service.py`），无任何循环依赖或私有引擎穿透：

```text
M1 part_tokenizer ──▶ M2 package_normalizer ──┐
                                              ├──▶ M3 bom_synonym_graph ──▶ M4 eol_compliance_gate ──▶ M5 temp_grade_ranker ──┐
M6 lexicon_release_ctrl ──────────────────────┴──────────────┴───────────────────────┘                                        ├──▶ M7 rewrite_audit_log
```

## 2. 跨模块状态与词典世代传播链路

1. **发布提交（M6 `lexicon_release_ctrl`）**：在 SQLite WAL 事务（`BEGIN IMMEDIATE`）内校对 `expected_version`，通过乐观锁后写入新世代记录与规范化 `config_hash`（覆盖排序后的同义边、EOL 规则、温标与拒识策略及世代号）。
2. **下游绑定与缓存失效（M3 `bom_synonym_graph` & M4 `eol_compliance_gate`）**：执行改写与合规检查时比对当前 `EditionSnapshot` 的 `(edition_id, config_hash)`；一旦发生漂移立即清空陈旧缓存、重编译内存图/规则表，并累加 `invalidations` 计数。
3. **台账落盘与回放核验（M7 `rewrite_audit_log`）**：将 `edition_id`、`edition_version`、`config_hash`、`input_hash`、`output_hash`、拦截单列表与改写树写入 WAL 审计表，支持同版本确定性回放校验与跨版本拦截差异对比。
4. **双版灰度驻留与路由世代（M8 `core/edition_pool.py`）**：M3/M4 各持有一个线程安全有界 LRU `EditionArtifactPool`，默认稳定版+灰度版两个编译槽常驻（`max_resident_editions=2`），每槽独立结果缓存，第三世代按 LRU 确定性驱逐，交替查料不再触发全图重编译且驻留内存有上界。M6 每次 release/canary/promote/rollback 指针变更单调递增 `routing_epoch` 并回调下游池；旧 epoch 槽位下次访问即惰性清空（TRAP-61），撤回可经 `withdraw_edition` 立即释放整槽。请求先解析不可变 `EditionSnapshot` 再入池，池内单把 `RLock` 串行化所有槽位读写，保证并发请求读到的图/表/缓存同属一个世代，无新旧撕裂（TRAP-60）。改写入口与产物契约不变，仍经 `POST /api/v1/rewrite` 交出改写树与拦截单。

## 3. 核心数据契约

### 3.1 `PartToken`（M1 输出）

| 字段 | 类型 | 约束与不变量 |
| --- | --- | --- |
| `raw_surface` | `str` | 必须满足 `raw_query[char_start:char_end] == raw_surface` |
| `normalized_text` | `str` | 全角/连字归一化后的标准串 |
| `char_start`, `char_end` | `int` | 原文 Unicode 码点区间，单调不重叠 |
| `byte_start`, `byte_end` | `int` | 原文 UTF-8 字节区间，解码后等于 `raw_surface` |
| `kind` | `TokenKind` | `MPN_CORE` / `CAPACITANCE` / `RESISTANCE` / `INDUCTANCE` / `VOLTAGE` / `PACKAGE` / `DIELECTRIC` / `TEMP_RANGE` 等 |

### 3.2 `NormalizedPartQuery`（M2 输出）

- 统一封装代码：`2012M -> 0805`、`1608M -> 0603`、`SOP8/SO-8 -> SOIC-8`、`LQFP48 -> LQFP-48`。
- 统一电学值：`0.1uF` / `100nF` / `104K` 归一至 `100nF`（SI `1e-7 F`）；`4K7` / `4.7kΩ` 归一至 `4.7kOHM`；`2R2`（电感语境）归一至 `2.2uH`。
- 统一温区等级：`COMMERCIAL (0..70C) < INDUSTRIAL (-40..85C) < AUTOMOTIVE_G1 (-40..125C) < MILITARY (-55..125C)`。

### 3.3 `ComplianceInterceptTicket`（M4 停产禁用拦截单）

- 时间窗采用 UTC 半开区间 `[effective_from_utc, effective_until_utc)`；带偏移时间戳（如 `+08:00`）先换算至 UTC 再比较。
- 多规则重叠按严重度排序：`PROHIBITED > EOL > ROHS_RESTRICTED > NRND > ACTIVE`。

### 3.4 `RankingResult`（M5 校准与拒识决策）

- `ACCEPT`：满足非 OOD 条件且 `top_probability >= min_accept_probability`，多候选时满足 `top_margin >= min_margin_for_accept`。
- `ABSTAIN_LOW_CONFIDENCE`：域内有效查询但候选分差过小或置信度不足。
- `REJECT_OOD`：候选为空、词元覆盖率低于 `min_token_coverage`、最高原始 Logit 低于 `min_raw_logit` 或自由能高于 `max_free_energy`。

## 4. HTTP 诊断与业务 API 路由

服务基于 `http.server.ThreadingHTTPServer`，支持 `--host`、`--port`（支持 `0` 动态端口）、`--db`、`--policy`、`--seed` 参数：

| 方法 | 路径 | 所属模块 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/healthz` | 系统 | 返回 WAL 模式、当前活跃词典世代及 `config_hash` |
| `GET` | `/routes` | 系统 | 返回全部可用端点清单 |
| `POST` | `/api/v1/tokenize` | M1 | 切分查询并返回字符/字节 Offset 不变量核验 |
| `POST` | `/api/v1/normalize` | M2 | 返回规范化规格键与等价签名 |
| `POST` | `/api/v1/expand` | M3 | 返回受控束搜索改写树、环报告与缓存遥测 |
| `POST` | `/api/v1/compliance/check` | M4 | 返回放行候选与停产/RoHS 拦截单 |
| `POST` | `/api/v1/rank` | M5 | 返回温度校准概率分布与 OOD 判定 |
| `POST` | `/api/v1/rewrite` | 全链路 | 执行 M1→M7 完整改写并落盘审计台账 |
| `GET` | `/api/v1/editions` | M6 | 查询词典世代历史与灰度切流指针（含 `routing_epoch`） |
| `POST` | `/api/v1/editions/release` | M6 | 乐观锁提交新词典世代（版本冲突返回 HTTP 409） |
| `POST` | `/api/v1/editions/canary` | M6 | 调整灰度切流比例与目标世代 |
| `POST` | `/api/v1/editions/canary/withdraw` | M8/M6 | 撤回当前灰度世代：清空指针并释放其驻留图/规则槽与全部派生缓存 |
| `GET` | `/api/v1/edition-pools` | M8 | 查询 M3/M4 双版驻留池遥测（驻留世代、编译/驱逐/失效计数、路由 epoch） |
| `GET` | `/api/v1/audit/records` | M7 | 按世代/请求号/决策检索改写台账 |
| `POST` | `/api/v1/audit/replay` | M7 | 触发跨版本回放核验并返回差异摘要 |

## 5. CLI 子命令

- `demo`：运行 `sample_data/bom_queries_normal.json` 并核验同版本确定性回放。
- `degraded`：运行 `sample_data/bom_queries_degraded.json` 验证异常降级、全角映射、跨时区拦截与 OOD 拒识。
- `rewrite`：单条查询改写。
- `release-edition`：读取 JSON 词典文件并按 `--expected-version` 乐观锁发布（冲突退出码 `2`）。
- `replay`：跨世代回放并支持 `--export` 原子 JSON 导出。
- `serve`：启动 HTTP 服务。
