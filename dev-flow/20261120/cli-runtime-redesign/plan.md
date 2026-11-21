# CLI / 模板 / 运行时重构 — 实施规划（plan.md）

## 1. 计划状态

【已完成】

> 主体决策 D1–D20 已由需求文档确认，任务清单完整可执行。需求文档第 4 节 TTY 自动分流、第 8 节 6 项为「建议待确认」细节，本规划按推荐默认值拆解，相关待确认点已列入各功能「风险点」与第 7 节，开发阶段按推荐值实现、如需改由用户拍板。

## 2. 项目现状

**已有文件/目录结构概述**

- 根目录：`src/`（实现与测试）、`src/scripts/`（flat-import，无 `__init__.py`）、`src/tests/`（14 个 `test_*.py` + `_bootstrap.py`）、`src/config/`、`src/templates/{prd,dev,test}/`、`src/adapters/<tool>/`、`src/agents/`、`src/docs/`
- 入口脚本：`src/zmcpz-harness`（sh）、`zmcpz-harness.cmd`、`zmcpz-harness.ps1`，以及快捷脚本 `install.cmd` / `update.cmd` / `uninstall.cmd`
- 核心模块：`harness.py`（扁平 CLI 入口）、`installation.py`（install/update/uninstall/rollback，~49KB）、`init.py`（骨架+模板选择）、`configuration.py`（resolve/doctor）、`adapters.py`（agent 头映射）、`assemble.py`、`dependencies.py`（vendor 探测）、`common.py`（Blocked/DecisionRequired）
- 第三方依赖 vendored 于 `src/scripts/_vendor/`（PyYAML、jsonschema、rpds-py）；入口脚本读取 `runtime.local.json` 定位 Python

**已识别的语言/框架**

- 语言：Python 3.11+（入口脚本 `PROBE` 显式要求 `sys.version_info >= (3, 11)`；代码用 `str | None` / `list[...]` 新注解）
- CLI：标准库 `argparse`，当前为单一扁平解析器，`prog="harness"`，`operation` 为位置参数（无 `add_subparsers`）
- 输出：`render()` 固定输出单行 JSON（`schemaVersion/operation/status/reasonCodes/data`），非 TTY 消费者为测试
- 测试：Python 标准库 `unittest`（每文件 `unittest.TestCase` + `unittest.main()`），经 `_bootstrap.py` 注入 `_vendor` + `scripts` 到 `sys.path`
- 配置校验：`config/schema.json`（Draft 2020-12）+ `configuration.py` 顶层 `import jsonschema, yaml`
- 编码规范：`python-coding-standards`（行宽 88、Google docstring、3.10+ 注解风格已统一为 `X | None`）

## 3. 技术选型

- 语言/框架/版本：**Python 3.11+** / 标准库 `argparse`（`add_subparsers` 子命令化）/ 标准库 `unittest`
- 依赖管理：**requirements.txt + .venv**（D16），方案 B「启动期零第三方依赖，系统 Python 仅做 bootstrap」（D17）；`.venv` 位于用户级 base 根、与 `scripts/` 同级（D18）
- 第三方依赖：PyYAML、jsonschema（其 `rpds-py` ABI 依赖是原先 vendoring 的原因，改由 `.venv` 承载）
- 日志：标准库 `logging` + JSONL 手写落盘
- 编码规范技能：`python-coding-standards`

## 4. 架构设计/文件结构

**目标分层**（对应需求文档第 3 节）

```
入口脚本(.cmd/.ps1/sh)  →  定位 .venv/python，缺失则系统 Python 引导 bootstrap
  ├─ CLI 解析层  harness.py + render.py       子命令 / --help / --json / --verbose / --log-level
  ├─ 引导层      tty_guide.py                  消费 DecisionRequired，交互补 --tools/--agent/模板
  ├─ 协议层      installation.py/init.py/...    保持确定性、可被非 TTY 调用（import 下沉）
  └─ 渲染/日志层 render.py + logging_setup.py   human 摘要 / JSON 协议 / verbose / stderr / jsonl
```

**新增文件**

- `src/requirements.txt`：固定 PyYAML / jsonschema 版本
- `src/scripts/bootstrap.py`：`.venv` 定位/创建、`pip install -r`、`re-exec`、`venv_required` 阻断
- `src/scripts/render.py`：TTY 分流 + human 摘要 + JSON + verbose 明细渲染
- `src/scripts/tty_guide.py`：`isatty` 检测 + 交互补全 DecisionRequired
- `src/scripts/templates_cmd.py`：`templates` 子命令 handler（--kind、来源优先级、候选）
- `src/scripts/flow_state.py`：flow-state 单次选择读写（schema.yaml.templates 与 flow-state 分离）
- `src/scripts/logging_setup.py`：stderr 进度 + `~/.zmcpz-harness/logs/<op>-<run-id>.jsonl` 结构化日志
- 新增测试：`src/tests/test_render.py`、`test_tty_guide.py`、`test_templates_cmd.py`、`test_bootstrap.py`、`test_import_safety.py`、`test_logging.py`、`test_entry_scripts.py`

**改造文件**

- `src/scripts/harness.py`：子命令化、handler 适配、`--tools`/`--json`/`--verbose`/`--log-level`、顶层 import 下沉
- `src/scripts/init.py`：`--template` 统一+模糊匹配、TTY 选模板、flow-state 接入、import 下沉
- `src/scripts/installation.py`：去除 `_vendor` 校验/枚举与 `runtime_settings`、venv 集成、摘要瘦身
- `src/scripts/adapters.py`：`declared_agents` 支持 agent 筛选、import 下沉
- `src/scripts/configuration.py`、`dependencies.py`、`common.py`：import 下沉 / 依赖改 .venv 探测 / DecisionRequired 携带引导元数据
- 入口脚本：去掉 `runtime.local.json` 读取，接入 `.venv` 定位与 bootstrap re-exec
- `src/config/schema.example.yaml`：注释与参数名更新（`--template`）

## 5. 需求分析与实现方案（按功能组织）

### 功能 A：CLI 子命令化与帮助系统（D1、D14 部分）

数据模型：`argparse` 子解析器结构；全局参数 `--workspace/--package/--json/--verbose/--log-level` 置于顶级 parser，子命令专属参数置于各自 parser。

实现方案：将 `build_parser()` 由 `operation` 位置参数改为 `add_subparsers(dest="operation", required=False)`，注册 component/install/update/uninstall/rollback/init/templates/config/doctor；`prog="zmcpz-harness"`；无子命令时打印总帮助（退出码 0）；每个子命令用 `add_parser(..., help=...)` 生成独立 `--help`，描述参考 openspec（调用形态、输入、输出、退出码）。`--tools/--agent/--template` 等专属参数下放到对应子命令，避免 install --help 与 init --help 相同。

约束：不保留扁平 `operation` 调用形态；`UNAVAILABLE_OPERATIONS`（precheck-product/digest）仍不实现，仅在总帮助中标注为不可用或省略。

风险点：现有 14 个测试以子进程调用旧扁平形态（`harness <op> <arg> ...`），需同步改为子命令形态，否则协议测试全绿失败；`argparse` 子命令错误默认走 `error()` → 必须仍抛 `Blocked` 保持 stdout 为 JSON。

开发任务：
- [x] 任务A-1（优先级:高 耗时:3h 依赖:无）
  Δ代码量: ~180行 / 2 文件（harness.py + test_harness_entry.py）
  验收：test: src/tests/test_harness_entry.py::CliSubcommandTests::test_help_lists_all_subcommands
- [x] 任务A-2（优先级:高 耗时:2h 依赖:任务A-1）
  Δ代码量: ~90行 / 1 文件（harness.py）
  验收：test: src/tests/test_harness_entry.py::HarnessProtocolTests::test_component_command_returns_json_and_exit_0

### 功能 B：输出分流与呈现层（D5、D14、D19、D20、需求第 4 节）

数据模型：输出契约 v1 结构不变（`schemaVersion/operation/status/reasonCodes/data`）；新增渲染模式枚举 `{auto, json, human}`，`--verbose` 布尔控制明细展开，`--log-level ∈ {debug,info,warn,error}` 默认 `info`。

实现方案：新增 `render.py`，由 `main()` 在拿到 handler 结果后按模式分流：非 TTY → JSON（保持 v1 结构，测试不改消费逻辑）；TTY → human 摘要（`✔ install 完成 / tools / agents / files / manifest`）；`--json` → TTY 下强制 JSON；`--verbose` → 展开文件明细。install/uninstall 默认只在 `data` 放计数摘要（写入 N / 未变 M），全量文件列表移入 `data.files` 且仅 verbose 展开（数据层由功能 F 的 F-5 去掉 vendor 枚举配合）。不引入 `--quiet`。

约束：非 TTY 下 stdout 必须仍是**单行可解析 JSON**（测试硬依赖）；human 摘要只走 stdout，进度日志走 stderr（见 G）；不改变 `schemaVersion=1`。

风险点：需求第 4 节 TTY 自动分流标注「待用户单独确认」——按推荐默认值实现，若用户否决则退化为「始终 JSON + --json 冗余开关」，届时 B-1 渲染层保留骨架、仅改分流策略；`isatty()` 在部分 CI/伪终端下返回 True，需允许 `NO_COLOR`/环境变量强制 JSON 的逃生口。

开发任务：
- [x] 任务B-1（优先级:高 耗时:4h 依赖:任务A-2）
  Δ代码量: ~220行 / 2 文件（render.py + test_render.py）
  验收：test: src/tests/test_render.py::RenderTests::test_tty_auto_summary_and_json_override
- [x] 任务B-2（优先级:中 耗时:2h 依赖:任务B-1）
  Δ代码量: ~120行 / 2 文件（installation.py + test_install.py）
  验收：test: src/tests/test_install.py::InstallTests::test_summary_hides_file_list_without_verbose

### 功能 C：参数统一与 agent 筛选（D2、D3）

数据模型：`--tools <a,b>` → `tuple[str,...]`（复用 `installation.parse_tools`）；`--agent <name|prefix>` → 对 `adapters.declared_agents(header_spec)` 的 8 个声明名做匹配，返回 `tuple[str,...]`；匹配规则：精确名（dev-design）优先、单段前缀通配（dev*）、缺省=全部。

实现方案：全仓 `--tool` 改 `--tools`（harness handlers、installation.InstallRequest/UninstallRequest、测试同步），不保留别名；在 harness/installation 新增 `--agent` 解析与模糊匹配函数，将筛选结果传入 `_assembly_products(agents=...)`（现支持但调用时不传，D3 修复）。匹配大小写不敏感、前缀用 `str.startswith`；无匹配/多段通配报 `Blocked("unknown_agent"/"ambiguous_agent")`。

约束：agent 取值域以 `agents/header-spec.yaml` 声明为准，不自造 agent 名；`--tools` 是唯一参数名。

风险点：需求第 8 节第 5 项「模糊匹配边界（大小写、多段通配、冲突报错格式）待确认」——按上述推荐规则实现，边界变化只影响匹配函数局部；需保证默认（不传 --agent）行为与现网全量组装一致。

开发任务：
- [x] 任务C-1（优先级:高 耗时:2h 依赖:任务A-2）
  Δ代码量: ~100行 / 4 文件（harness.py + installation.py + test_install.py + test_update_uninstall_rollback.py）
  验收：test: src/tests/test_install.py::InstallTests::test_install_uses_tools_flag
- [x] 任务C-2（优先级:高 耗时:3h 依赖:任务C-1）
  Δ代码量: ~150行 / 3 文件（harness.py + installation.py + adapters.py + test_install.py）
  验收：test: src/tests/test_install.py::InstallAgentTests::test_agent_prefix_and_default_all

### 功能 D：TTY 引导层（D4、D7、D10）

数据模型：`DecisionRequired(reason, data)` 的 `data` 扩展 `{kind, choices, prompt, multi}`，供引导层渲染选项；引导结果回写为对应 CLI 参数（`--tools`/`--agent`/`--template`）。

实现方案：新增 `tty_guide.py`，在 `main()` 捕获 `DecisionRequired` 后：若 `sys.stdin.isatty()` 为真，按 `data.kind` 打印候选并读 `input()` 收集选择，补全参数后重放对应 handler（一次进程内闭环）；非 TTY 时保持现状（输出 blocked JSON + 退出码 3）。install 缺 `--tools` 时引导 `--tools` 与 `--agent` 两项；init 缺模板时列出 `\dev\backend.md`、`\prd\prd-standard.md` 等待选。一次流程只询问一次（配合 E-2 的 flow-state 锁定）。

约束：全仓当前无 `isatty`/`input()`，本功能是首次引入；引导层只负责交互，业务判定仍在协议层，保证可被非 TTY 确定性调用。

风险点：`input()` 在 CI 非交互下不可用——必须严格以 `isatty()` 为门；引导重放需避免把已补参数再问一遍；超时/EOF 需回退为 blocked JSON 而非崩溃。

开发任务：
- [x] 任务D-1（优先级:高 耗时:4h 依赖:任务B-1, 任务C-2）
  Δ代码量: ~200行 / 2 文件（tty_guide.py + test_tty_guide.py）
  验收：test: src/tests/test_tty_guide.py::TtyGuideTests::test_missing_tools_prompts_both_flags
- [x] 任务D-2（优先级:高 耗时:3h 依赖:任务D-1, 任务E-3）
  Δ代码量: ~140行 / 2 文件（tty_guide.py/init.py + test_init.py）
  验收：test: src/tests/test_init.py::InitTtyTests::test_template_prompt_lists_candidates_once

### 功能 E：templates 子命令与模板双层状态（D6、D7、D8、D11、需求第 5 节）

数据模型：
- `templates` 输出：`{kind, effective, source: project|flow|global|none, candidates: [{name,version,...}], unique: bool, reserved?: bool}`
- `schema.yaml.templates` = 项目级默认（init/templates 写入）；`<flow>-flow-state.json` = 单次流程锁定值（写一次、后续只读）

实现方案：新增 `templates_cmd.py` 与 `flow_state.py`。`templates --kind prd|dev|test`：优先取 flow-state 锁定值 → 否则取 `schema.yaml.templates` → 否则 global 默认；`test` 仅返回 `reserved=true`「已预留，当前无模板」，不做候选匹配、不写 `schema.yaml.templates.test`。dev-design/prd-flow 通过本命令查询 effective 并据此决策（避免重复询问，D7/D11）。`init` 把项目级默认写入 `schema.yaml.templates`，flow 首次选择写 flow-state。

约束：test 模板保持「预留为空」，不启用、不写值（D8）；flow-state 只记录单次流程选择，不覆盖项目默认（D11）；schema.json 的 templates 结构不改（已允许 string|null）。

风险点：需求第 8 节第 4 项「templates 输出字段与来源优先级待确认」——按推荐 `{kind,effective,source,candidates,unique}` 与 `flow>project>global` 优先级实现；flow-state 文件路径与命名需与 dev-flow/prd-flow 约定对齐，否则查询读不到；多次 init 的幂等性需与 F 链隔离。

开发任务：
- [x] 任务E-1（优先级:高 耗时:4h 依赖:任务A-2）
  Δ代码量: ~180行 / 2 文件（templates_cmd.py + test_templates_cmd.py）
  验收：test: src/tests/test_templates_cmd.py::TemplatesCommandTests::test_kind_test_returns_reserved_empty
- [x] 任务E-2（优先级:高 耗时:4h 依赖:任务E-1）
  Δ代码量: ~200行 / 3 文件（flow_state.py + templates_cmd.py + test_templates_cmd.py）
  验收：test: src/tests/test_templates_cmd.py::FlowStateTests::test_flow_state_locks_once
- [x] 任务E-3（优先级:高 耗时:3h 依赖:任务E-2）
  Δ代码量: ~130行 / 3 文件（init.py + harness.py + test_init.py）
  验收：test: src/tests/test_init.py::InitTests::test_unified_template_fuzzy_match

### 功能 F：运行时与依赖方案 B 重构（D12、D13、D16、D17、D18、需求第 6 节）

数据模型：bootstrap 结果枚举 `{ready, bootstrapped, blocked}`；失败 reasonCode `venv_required` / `bootstrap_failed:<reason>`；`Blocked.data` 携带 `{venv, python, hint}`。

实现方案：
1. `import` 下沉：`harness.py:54`、`init.py:31`、`adapters.py:23`、`configuration.py` 顶层的 `yaml`/`jsonschema` 移入真正使用的函数，保证系统 Python 无第三方依赖也能跑 --help 与 bootstrap（F-1）。
2. 新增 `bootstrap.py`：定位 `<base>/.venv`（Windows `Scripts/python.exe`，Linux `bin/python`）；存在则 exec 业务；不存在时仅系统 Python 引导：--help/无参数→正常帮助，install→建 .venv + `pip install -r requirements.txt` + re-exec，其他→`blocked: venv_required`（F-2）。
3. 入口脚本去 `runtime.local.json`，改为定位 `.venv/python` → 否则 `py -3`/`python3` 启动 harness.py 让 bootstrap 接管（F-3）。
4. install/update 在 .venv 已存在时仍跑一次 `pip install -r requirements.txt` 对齐版本，并 re-exec 到 .venv/python 执行真正安装（F-4）。
5. `installation.py` 去除 `_vendor` 目录校验与全量枚举、`runtime_settings()` 写 `runtime.local.json` 逻辑；`dependencies.py` 探测目标由 vendor 改 `.venv` site-packages（F-5）。

约束：不再引用 `runtime.local.json` 与 `scripts/_vendor`（D12/D13）；系统 Python 仅 bootstrap、不承载业务逻辑（D17）；`.venv` 位于 `<base>/.venv`（D18）。

风险点：需求第 8 节第 6 项「bootstrap 失败（无网络/无 pip/无权限）reasonCode 与文案待确认」——按推荐 `bootstrap_failed:<reason>` + 中文提示实现；re-exec 需防循环（.venv 内执行时跳过 bootstrap）；跨平台 .venv 路径差异必须实测 Windows/Linux 两条；`pip install` 版本锁定不当会因 rpds-py ABI 再次开裂。

开发任务：
- [x] 任务F-1（优先级:高 耗时:3h 依赖:无）
  Δ代码量: ~80行 / 4 文件（harness.py + init.py + adapters.py + configuration.py + test_import_safety.py）
  验收：test: src/tests/test_import_safety.py::ImportSafetyTests::test_help_runs_without_third_party_import
- [x] 任务F-2（优先级:高 耗时:5h 依赖:任务F-1）
  Δ代码量: ~260行 / 3 文件（bootstrap.py + requirements.txt + test_bootstrap.py）
  验收：test: src/tests/test_bootstrap.py::BootstrapTests::test_non_install_blocked_when_venv_missing
- [x] 任务F-3（优先级:高 耗时:4h 依赖:任务F-2）
  Δ代码量: ~120行 / 6 文件（zmcpz-harness/.cmd/.ps1 + 3 个快捷 cmd + test_entry_scripts.py）
  验收：test: src/tests/test_harness_entry.py::EntryScriptTests::test_scripts_target_venv_without_runtime_local
- [x] 任务F-4（优先级:高 耗时:4h 依赖:任务F-2）
  Δ代码量: ~180行 / 2 文件（bootstrap.py + installation.py + test_install.py）
  验收：test: src/tests/test_install.py::InstallVenvTests::test_install_creates_venv_then_reexec
- [x] 任务F-5（优先级:高 耗时:3h 依赖:任务F-4）
  Δ代码量: ~120行 / 2 文件（installation.py + dependencies.py + test_install.py）
  验收：test: src/tests/test_install.py::InstallTests::test_package_has_no_vendor_or_runtime_file

### 功能 G：日志方案（D15、D19、D20、需求第 7 节）

数据模型：JSONL 每行 `{ts, level, run, op, phase, path, sha, status, durationMs}`；`run` = 运行 id（与日志文件名一致）。

实现方案：新增 `logging_setup.py`，三通道分离：stdout 仅结果契约（human/JSON），stderr 输出人类可读进度（默认 info，每阶段一行、不逐文件刷），logfile 写 `~/.zmcpz-harness/logs/<operation>-<run-id>.jsonl` 全量结构化。`--log-level` 默认 info，控制 stderr 与 logfile 阈值；不引入 `--quiet`。安装流程各阶段（校验源包/建 venv/组装/写清单）打点。

约束：日志不得污染 stdout 的 JSON 契约；敏感信息（路径外的口令/密钥，若有）需脱敏。

风险点：需求第 7 节三通道与字段为「建议待确认」——按推荐实现；Windows 下 stderr 编码（GBK 控制台）需与入口脚本一致用 UTF-8 或 ASCII 兼容，避免乱码；并发运行的日志文件按 run-id 隔离。

开发任务：
- [x] 任务G-1（优先级:中 耗时:4h 依赖:任务B-1, 任务F-2）
  Δ代码量: ~220行 / 3 文件（logging_setup.py + harness.py/installation.py + test_logging.py）
  验收：test: src/tests/test_logging.py::LoggingTests::test_jsonl_fields_and_stderr_progress

### 功能 H：卸载/回滚清理策略（需求第 8 节第 2、3 项）

数据模型：`UninstallRequest` 扩展 `{scope: full|partial}`（full=卸载全部工具）。

实现方案：全量卸载删除 `<base>/.venv`，保留 `logs/` 以便卸载后追溯；部分卸载保留 .venv。回滚（rollback）后若 .venv 不存在需重新 bootstrap，给出 `venv_required` 提示。

约束：全量卸载后系统不可用属预期，需在 human 摘要中提示「如需再用请重新 install」。

风险点：需求第 8 节第 2/3 项为「建议待确认」——按模型建议（删 .venv、留 logs）实现；删除 .venv 需跨平台处理只读文件/占用；与 H-1 同文件的 uninstall 逻辑需与 B-2 摘要瘦身兼容。

开发任务：
- [x] 任务H-1（优先级:中 耗时:2h 依赖:任务F-5）
  Δ代码量: ~80行 / 2 文件（installation.py + test_update_uninstall_rollback.py）
  验收：test: src/tests/test_update_uninstall_rollback.py::UninstallTests::test_full_uninstall_removes_venv_keeps_logs

## 6. 修改方案

以「分层解耦 + 零第三方启动 + 双层模板状态」为主线：先用 `argparse` 子命令化整个 CLI 并抽出渲染层，实现 TTY 自动分流（非 TTY 保 JSON 协议、TTY 出 human 摘要），install/uninstall 摘要瘦身解决大段文本；再将 yaml/jsonschema 顶层 import 下沉、引入 `requirements.txt + .venv` 的 bootstrap 闭环，系统 Python 只做引导、业务在 .venv 内执行，彻底去除 `runtime.local.json` 与 `scripts/_vendor`；同时补齐 `--tools`/`--agent` 参数、TTY 引导、`templates` 子命令与 flow-state 双层模板状态，并加三通道日志。全程保持「非 TTY 输出单行确定性 JSON（v1）」以兼容现有测试。

## 7. 全局风险与依赖（含版本）

- **Python 3.11+**（入口 PROBE 硬约束；编码规范按 3.10+ 注解风格，现状已统一）
- **PyYAML / jsonschema @ 版本待 requirements.txt 锁定**（jsonschema 依赖 rpds-py，ABI 敏感；版本需与当前 vendored 兼容，否则 Draft202012Validator 自检失败）
- **测试契约风险**：14 个存量测试以 `json.loads(stdout)` 消费输出并走扁平调用形态，CLI 重构必须同步改测试，否则大面积失败
- **TTY 判定风险**：`isatty()` 在 CI/伪终端下误判；需环境变量强制 JSON 的逃生口
- **bootstrap 循环/跨平台风险**：re-exec 防循环；Windows `Scripts/python.exe` 与 Linux `bin/python` 双路径；无网络/无 pip/无权限失败路径
- **需求待确认项（第 4/8 节）**：TTY 自动分流是否最终采纳、卸载是否删 .venv/留 logs、templates 输出字段与优先级、模糊匹配边界、bootstrap 失败文案 —— 均按推荐默认值规划
- **全局排除项**：
  - 不再引用 `runtime.local.json` 与 `scripts/_vendor`（D12/D13）
  - `--tools` 唯一参数名，不做 `--tool` 兼容（D2）
  - test 模板保持「预留为空」，不启用、不写 `schema.yaml.templates.test`（D8）
  - flow-state 只记单次流程选择，项目默认写 `schema.yaml.templates`（D11）
  - `precheck-product` / `digest` 仍不实现（现 `UNAVAILABLE_OPERATIONS`）
  - 非 TTY 下 stdout 必须是可解析的确定性 JSON（schemaVersion=1，测试硬依赖）

## 8. 已加载编码规范：【Python】

- 规范技能名：`python-coding-standards`（完整规范：`references/python-coding-standards.md`）
- 语言版本：Python 3.11+；注解风格 `X | None` / `list[X]`（3.10+ 风格，全项目统一，禁混用 `Optional`）
- 关键约束：行宽 88；公开函数参数/返回值完整类型注解；Google docstring（中文、Args/Returns/Raises）；禁止可变默认值与魔术数字；异常链 `raise ... from e`；导入三组空行分隔；flat-import 目录禁止 `__init__.py`

## 9. 测试策略

- 档位：【有框架】
- 框架与命令：`python -X utf8 -m unittest discover -s src/tests -p "test_*.py"`（PowerShell，工作目录 `src/`）；沿用项目既有标准库 `unittest`，不强行迁 pytest（规范 §8 建议 pytest，但现状 14 文件均为 unittest，沿用更贴近项目惯例）
- 测试文件位置约定：`src/tests/test_*.py`；用例以 `unittest.TestCase` + `test_*` 方法组织；CLI 子进程调用统一经 `run_harness` 辅助
- 待配置项：
  - D13 移除 `scripts/_vendor` 后，`src/tests/_bootstrap.py` 不再注入 `_vendor`；测试须在已 bootstrap 的 `.venv` 解释器下运行（CI 先建 .venv 并 `pip install -r requirements.txt`）
  - 新增测试文件需在 `run_harness` 中把旧扁平参数改为子命令形态，并为 --json 显式传参保证非 TTY 确定性
  - 建议补充一条「无第三方依赖可执行 --help」的隔离用例（系统 Python + `-I`）
- 建议框架 + 安装指导（仅无框架时填写）：不适用

## 10. plan.md 说明

- 本文件（plan.md）将作为后续步骤的上下文输入
- 各子 agent 将直接从本文件读取语言/框架、架构方案、任务清单、验收条件等信息
- 请确保上述信息完整、准确，字段名清晰可识别
- `<!-- BATCH_START -->` / `<!-- BATCH_END -->` 为 dev-flow 机械解析锚点，必须保留；批次行格式 `批次N: 任务X, 任务Y`

## 11. 批次分组（供 dev-flow 调度）

<!-- BATCH_START -->
批次1: 任务A-1, 任务F-1
批次2: 任务A-2, 任务F-2
批次3: 任务B-1, 任务C-1, 任务E-1, 任务F-3, 任务F-4
批次4: 任务B-2, 任务C-2, 任务E-2, 任务G-1, 任务F-5
批次5: 任务D-1, 任务E-3, 任务H-1, 任务D-2
<!-- BATCH_END -->

拓扑层数：6 层（合并前 6 层）
最大批量代码量：810 行（批次4）
合并说明：本次修订将 BATCH_MAX_HOURS 由 10h 调整为 20h，其余阈值不变（BATCH_MAX_LOC=1000、BATCH_MAX_FILES=20）。按依赖拓扑分层后，L0(A-1,F-1)/L1(A-2,F-2)/L2(B-1,C-1,E-1,F-3,F-4)/L3(B-2,C-2,E-2,G-1,F-5)/L4(D-1,E-3,H-1) 各层任务数≥2 各自成批；L5 仅 D-2(140行/2文件/3h) 尝试并入批次5：合并后累计 550行/9文件/12h，≤ BATCH_MAX_LOC(1000)/BATCH_MAX_FILES(20)/BATCH_MAX_HOURS(20h)，故并入批次5。最终 5 批，各批工时 6/7/18/16/12h 均 ≤ 20h；批次数 5 未超建议阈值（5），无告警。
