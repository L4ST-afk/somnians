# 蝶花半梦 · 变更记录

`中文 · [English](CHANGELOG.en.md)`

> 本仓无独立版本号，当前 main 状态以 README 为准。本记录按推送批次记日期段：每个日期段即当时 main 上可用的状态。

## 2026-11-27 · 可选加速层

> 依据：一张卡的同构调研与优雅降级优化（2026-11-27）。

- **缺口**：本工具核心零依赖，JSONL 逐行解析一律走 `json.loads`，没有可选加速层。
- **新增 `src/somnians/accel.py`**：按固定顺序试 `orjson` → `ujson`，拿到 `loads` 即启用；都不在就留在标准库，`describe()` 记一行「缺 orjson/ujson」，⛔ 不打印、不警告、不改退出码。
- **同一套真值的物理保证**：每次增强解析后都与 `json.loads` 的结果比对，不相等就退回标准库并把原因记进 `describe()`。不是靠约定，是靠逐次比对。
- **错误形态不变**：加速器解析失败时退回标准库，`JSONDecodeError` 照常抛出——调用方 catch 的类型不变。
- **只接一处**：只有 `_load_jsonl`（读输入记录）接加速层；审计库读回、undo 记录等低频路径保持原样，⛔ 不为「统一」而统一。
- **丢了什么**：只丢解析速度，不丢任何读数。`dumps` 一律走标准库——加速器的输出形态不保证一致。

## 2026-11-23 · CI 门禁

CI 审查（GitHub Copilot CLI 只读模式）1 高 1 中 2 低，采纳如下（只动流水线，不动包行为）：

- **修（高）**：`release.yml` 的发布 action 原用浮动的 `release/v1`，一旦该 tag 被移动或 action 被攻陷，配合 `id-token: write` 就能以本项目名义发布恶意包。现 pin 到 commit SHA（注释留 `# release/v1`）；`upload-artifact` / `download-artifact` 同样 pin。
- **加（中）**：`selfcheck.yml` 工作流级 `permissions: contents: read`；`release.yml` 的 `build` job 也收口为只读（`publish` 保留 `id-token: write`，那是 Trusted Publishing 必需的）。
- **加（低）**：`check` job 限时 25 分钟、`build` job 20 分钟；`selfcheck.yml` 加 `concurrency`，同分支连推时取消旧矩阵。

## 0.1.8（2026-11-23）

外部代码审查（GitHub Copilot CLI 只读模式）1 高 3 中，全部修：

- **`apply` 不再盖在没收尾的日志上重跑**：上一轮停在换名与提交之间，日志还在；重跑会覆盖 `.bak` 与日志、跳过已软删的记录、最后「成功」却没有审计行。现在直接以退出码 5 停下并指向 `recover`。
- **倒排扫描不再漏短文本**：两条短文本可以一个 3-gram 都不共用却仍然相似（`abcd` / `axcd` 相似度 0.75），此前会静默缺席候选。归一化后不超过 8 字符的记录改为穷举配对。
- **`rollback` 每条目取最早那份 undo**：同一条记录在同一批次里被并到不同 keeper 会有多行 undo，按行序覆盖会停在中间态。现在按 rowid 排序并去重，保留批次之前的状态。
- **`publish` 只在 tag 上跑**：`workflow_dispatch` 原先没有 ref 条件，从任意分支手动触发会把该分支构建的包发到 PyPI。publish job 现已要求 `refs/tags/v`。

## 0.1.7（2026-11-19）

- **已有审计的批次不可重用**：`apply` 在备份/暂存文件创建之前先查审计，批次已有 `soft_delete` 或 `rollback` 行即拒绝（退出码 2），避免重试或重复运行追加第二条软删痕迹、回滚时翻倍计数。
- **`apply` 持久化屏障补齐**：换名前日志先 flush＋fsync；原子换名后对所在目录 fsync。目录同步 helper 与 `rollback` 共用。
- **席位启动失败兜底为空判决**：席位命令缺失、权限错误等 `OSError`/`SubprocessError` 不再穿出工作线程；该组留待重试，整轮不再崩。
- **回滚拒绝记录已缺失的批次**：审计行指向的 ID 已不在记录文件里时，`rollback` 停止并回滚事务、退出码 2，不写回滚行、不删合并审计。
- **批次名做路径校验**：批次须匹配 `[A-Za-z0-9][A-Za-z0-9._-]{0,127}` 且不得含 `..`；斜杠、反斜杠、换行一律前置拒绝，批次名不能写到记录目录之外。
- **组名解析支持四位以上数字**：判决解析器现接受 `G1000` 及以上（`\d+`）；旧的两/三位上限会把大库席位正确回执静默读成未判。
- **各出口清理暂存件**：`after_journal` 故障删除暂存文件；`recover` 在 discard / already / backfill 各出口清掉残留 `.tmp-<batch>`。
- **命令行参数有边界**：`--thresh` 限 0–1；`--cap`/`--jobs`/`--retry` ≥1；`--timeout` >0。非法值在参数解析阶段拦下，不落到仓库上。
- **输入 JSONL 先校验再使用**：坏 JSON、非对象行、缺必填字段都带文件名与行号报错、退出码 2，不再抛原始 traceback。
- **undo 保留原始 `merged_into`**：此前已并入更早 keeper 的条目记下原归属；回滚时恢复原值，而不是清空字段。没有该字段的旧审计行沿用旧的「恢复时清空」行为。
- **命令输出在 cp1252 控制台不崩**：`adjudicate`／`apply`／`recover`／`rollback` 的输出走与 `demo`／`selfcheck` 相同的编码兜底，✓ 或警告符号不会在 Windows cp1252 终端抛 `UnicodeEncodeError`。
- **测试**：`tests/test_cli.py` 增 4 条（合计 23 条）——坏 JSONL 在备份前被拒；判决缺字段被拒；回滚恢复原始 `merged_into`；apply 成功路径扛得住 cp1252 stdout。

## 0.1.6（2026-11-19）

- **brief 先写死角色并附形状正反例**：评审任务书开头先固定 keeper（保留）与 drop（并入），判据补一条并/不并的形状例，避免席位把「drop 少几个词」反读成「不并」。
- **席位身份闸**：`adjudicate` 扫描席位回执与 stderr 里的回退/不可用痕迹（模型不可用、using auto、额度不足、402 这类回退痕迹）。命中的席位判决作废、缺组留待重试；痕迹在轮次输出点名回报，不记在一个实际没作答的模型名下。
- **测试**：`tests/test_cli.py` 增 2 条（合计 13 条）——回退痕迹席作废判决；正常席位不误伤。

## 0.1.5（2026-11-18）

- **Windows 上不再把 CRLF 文件改坏**：`apply` 一律按原始字节做哈希与备份。以前按文本读写，CRLF 文件过一遍就丢了行尾，备份指纹与改后正文对不上，`selfcheck` 于是在没问题的文件上报错。暂存文件与写进日志的指纹同改按字节算，`recover` 才能同口径比对。
- **测试**：`tests/test_cli.py` 增 2 条（合计 11 条）——CRLF 文件在本批落地前被恢复、CRLF 文件按已写字节补审计；两条都走与 LF 用例相同的打断路径。

## 0.1.4（2026-11-18）

- **`recover` 改按文件指纹判**：日志记下改动前、改动后两份 sha256，`recover` 拿文件对这两份——等于「改动后」 ⇒ 换名已发生、审计缺失 ⇒ 补审计；等于「改动前」 ⇒ 从未生效 ⇒ 丢弃日志；两份都不等 ⇒ 状态不明，不写不删，退出码 5。这一步替掉旧的 `is_deleted` 判法：记录若在本批之前就已被软删，旧判法会把它读成「已生效」。
- **恢复幂等**：同批 `audit_change` 已提交时只删日志、不写任何东西，恢复中途被打断可以放心重跑。0.1.4 之前写下的日志没有指纹，退回旧判法，并在输出里说明证据较弱。
- **测试**：`tests/test_cli.py` 增 4 条（合计 9 条）——先把记录软删、按「改动后」指纹补审计、幂等重跑、文件认不出时拒绝猜。

## 0.1.3（2026-11-18）

- **`rollback` 持久性加固**：先把完整还原后的 JSONL 写入并 fsync，再原子替换记录文件，最后提交审计事务。提交前的普通错误会回滚 SQLite 并原子恢复原文件；已带 `op=rollback` 审计记录的批次重复执行是 no-op。`rollback` 本身仍没有崩溃恢复日志，README 照旧明写这一条。
- **跨平台 CI**：矩阵为 Ubuntu 24.04／macOS／Windows × Python 3.9／3.11／3.13，另设 `quality-gate`：任一组合失败即整体红。`demo` 与 `selfcheck` 的输出不再在编码不全的控制台（cp1252 等）上中断；合成压测数据与耗时口径可在 Windows 复现。
- **测试**：新增 `tests/test_cli.py`（独立单元测试）与 `scripts/check_bench.py`（倒排与全量对账脚本）。
- **文档**：中英 README 重排为「每节先给结论」的结构；题图换新（作者自制）；删掉内部分支代号与私有路径。

## 0.1.2（2026-11-18）

- **数据文件去掉厂商名**：两份已录判决改为 `data/recorded/seat-a.txt`／`seat-b.txt`（此前按两家厂商命名）；`demo` 的席位行随之改为 `seat-a`／`seat-b`。读数不变（26/26、25/26）。
- **题图上 README**：两版顶部加 `docs/cover.jpg`（作者自制）。
- 无行为变更。

## 0.1.1 — 2026-11-18

- **运行时三语目录**：英文／简体／繁体，选取顺序 `--lang` > `SOMNIANS_LANG` > `LC_ALL` / `LC_MESSAGES` / `LANGUAGE` / `LANG`，判不出落英文；`C`／`POSIX` 跳过。
- **按契约不翻**：判决值 `并`／`不并`／`未判`、`SELFCHECK_*` 令牌、数字、ID、路径、退出码。
- **selfcheck 13 → 15 项**：一项断言三份目录键对齐、判定顺序成立（flag > env > locale > en）；另一项断言契约节那句「未点名字段原样带过」——带 `source` 的样例过 `apply` → `rollback` 后字段仍在。
- 文档三件套（README／CONTRIBUTING／CHANGELOG）同步加「语言」一节；中英两版必须同改（见 CONTRIBUTING）。

## 0.1.0 — 2026-11-18

首个可安装版本。

- **七个可执行项**：`demo`（离线复放两席已录判决）、`scan`、`adjudicate`、`apply`、`rollback`、`recover`、`selfcheck`。
- **apply 原子序**：备份并读回比 sha256 → 写暂存 → 写日志 → `os.replace` → 提交事务 → 删日志。两个断点（换名后崩、日志后崩）各有实测恢复路径，`recover` 按文件真实状态判定，不按日志存在判定。
- **审计两表**：`audit_merge`（谁并了谁、哪批、多少分）、`audit_change`（每步的 undo，含 rollback 自身留痕）。
- **scan 倒排**：3-gram posting 先在候选上剪枝，判分口径与全量 `--exact` 一致（真库 3201 条 174.6 s → 14.5 s，808 对逐对逐分相同）。
- **adjudicate 并发与截断恢复**：`--jobs` 切块并发、`--retry` 只重发缺组；缺组写「未判」并以退出码 2 报出，不当成「不并」。
- **selfcheck 13 项**：数据根显式、公开金标 canary、优化前后对账、审计 schema、apply/rollback 往返、两个崩溃点故障注入。
- **公开金标 26 组**：五类陷阱（canary／压缩失真／程度差异／对象差异／极性／非条目），伪造席在该集上 39.3%，用于自证判据有牙。
- **CI**：Python 3.9／3.11／3.13 三档，自检 + 读数 + 倒排对账。
