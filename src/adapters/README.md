# adapters：工具格式层

本目录只描述「每个 AI 编程工具长什么样」，不含任何角色语义。角色取值在
`agents/header-spec.yaml`，通用正文在 `agents/*.md`，业务参数在项目级 `schema.yaml.params`。

```
成品 agent 文件 = agents/<名>.md（正文） + agents/header-spec.yaml（角色取值） + adapters/<tool>/manifest.yaml（工具格式）
```

**新增工具只加一份 manifest**：`src/scripts/adapters.py` 不含 `if tool == "codex"` 式分支，
所有字段名、格式、能力差异都由 manifest 数据驱动。实测与本目录声明不符时，改 manifest 不改代码。

## 1. 四工具事实（含待实测标记）

| tool | 成品格式 | 发现目录（user 级） | skill 目录（user 级） | 主/子声明 | 推理力度 | 权限 | 工具声明 |
|---|---|---|---|---|---|---|---|
| `opencode` | Markdown | `~/.config/opencode/agents` | `~/.config/opencode/skills` | `mode: primary\|subagent` | 无（用工具默认） | `permissions` 规则表 | 无（由 `permissions` 表达） |
| `codebuddy` | Markdown | `~/.codebuddy/agents`（subagent）+ `~/.codebuddy/manual-agents/plugins`（manual 插件包） | `~/.codebuddy/skills` | 5.0：`primary` 双注册同名 subagent（`agentMode: agentic`）与 manual 插件；manual md 不写 `agentMode` | 无（省略） | `permissionMode` | 逗号分隔工具名串（5.0 名称：`Read`/`Glob`/`Grep`/`Write`/`Edit`/`Bash`/`WebFetch`/`WebSearch`/`Agent`/`Skill`） |
| `claude-code` | Markdown | `~/.claude/agents` | `~/.claude/skills` | 无（调用方式决定） | `effort`（档位） | 无（继承主会话） | 逗号分隔工具名串 |
| `codex` | **TOML** | `~/.codex/agents` | `~/.agents/skills`（canonical） | 无（spawn 决定） | `model_reasoning_effort`（档位） | `sandbox_mode` | 无（`features.*` 全局开关） |

CodeBuddy 5.0 中仅 header-spec 标记 `dualRegister: true` 的 `primary` 角色会同时产出同名 subagent 与 manual 插件包；manual 插件包含
`.codebuddy-plugin/plugin.json`、`settings.json`、`agents/<名>.md` 三文件。harness 只生成文件并在
安装报告的 `manualSteps` 中提示启用 `<名>@manual-agents`，不写用户级 `settings.json`。

标记为「待实测」的条目（各 manifest 的 `notes.pending`）需在真实工具上验证；
验证结论无论正反，都只更新对应 manifest 的字段与策略，不动脚本。

官方源：
- OpenCode agents：<https://opencode.ai/docs/agents/>
- Claude Code sub-agents：<https://code.claude.com/docs/en/sub-agents>
- Codex subagents：<https://kipt.me/guides/codex-subagents>
- CodeBuddy：以本机安装版本自带的 agent 字段说明为准

## 2. manifest 字段契约（`schema: adapter-manifest/v1`）

| 字段 | 必填 | 说明 |
|---|:---:|---|
| `schema` | 是 | 固定 `adapter-manifest/v1` |
| `tool` | 是 | 工具标识，必须与本目录名一致 |
| `display` | 是 | 人类可读名，仅用于报告 |
| `format` | 是 | `md` 或 `toml` |
| `extension` | 是 | 成品文件扩展名（`.md` / `.toml`） |
| `body_field` | TOML 必填 | 正文写入的字段名，codex 为 `developer_instructions`；Markdown 不声明 |
| `discovery` | 是 | `{user, project}`；`~` 需展开为用户主目录，本期只写 `user`，`project` 仅登记 |
| `skill_discovery` | 是 | `{supported, mode?, user?, project?, reason?}`；`mode: canonical\|link`（缺省 `link`）：canonical 工具直接读 canonical 根（如 codex），link 工具在其发现目录建链接指向 canonical。`supported: true` 时 `user` / `project` 必填；`supported: false` 需写明 `reason`，安装时跳过不阻断 |
| `field_map` | 是 | 语义键 → 本工具字段名；`description` 必填，`name` 可省略（省略时由 `downgrade.name` 声明 `omit`）；未列出的语义键必须由 `downgrade` 给出策略 |
| `fixed` | 是 | 工具级固定字段，原样写入每个成品头部（可为空 `{}`） |
| `tools` | 是 | `{style, names}`：`style` ∈ `booleans\|csv\|list\|omit`；`names` 映射语义工具键 → 工具名（字符串、列表或 `null`；`omit` 时可缺省） |
| `downgrade` | 是 | 降级策略，必须覆盖 `temperature` / `mode` / `permission` / `tools`；`name` 为可选降级项（仅在需要省略时声明） |
| `capability` | 是 | 四类字段的支持等级：`native\|mapped\|omit`，供 doctor 与自检断言 |
| `notes` | 是 | `verified`（是否已在真实工具上实测）、`sources[]`、`pending[]` |

语义键（来自 `header-spec.yaml`）：`name` / `description` / `mode` / `temperature` / `tools` / `permission`。

## 3. 降级策略（`downgrade.<字段>.strategy`）

| strategy | 含义 | 必需参数 |
|---|---|---|
| `keep` | 语义值直接写入 | `field` 可选（缺省取 `field_map` 同名项） |
| `path` | 路径级对象原样写入（`{edit: {...}, bash: {...}}`） | — |
| `rules` | 路径规则展开为 `permissions: [{action, resource, effect}]` 规则表（OpenCode V2） | `level_map`（无路径规则时的通配回退） |
| `booleans` | 转成 `{工具键: true}` 形式 | `tools.names` |
| `csv` | 转成逗号分隔工具名串 | `tools.names` |
| `map` | 取值映射表 | `field`、`map` 或 `level_map` |
| `band` | 数值按区间落档 | `field`、`bands[{max, value}]` |
| `omit` | 不生成该字段，并在 `downgrades[]` 中回报原因 | `reason` |

`permission` 降级的取值来自 `header-spec.yaml` 的 `permission.level`
（`unrestricted` / `workspace_write` / `docs_only` / `read_only`），映射表见各 manifest 的
`downgrade.permission.level_map`。路径级细则（`permission.edit` / `permission.bash`）由
`rules` 策略展开：`edit` → `action: edit`、`bash` → `action: shell`，`effect` 原样沿用
`allow` / `deny` / `ask`。

> **顺序约定**：`permissions` 的语义是「最后匹配者胜」，而 header-spec 的路径规则是
> 「`*` 兜底在前、例外在后」。manifest 侧**按声明顺序原样写入，先宽后窄**；若把顺序写反，
> 兜底规则会覆盖例外规则并静默改变授权。

## 4. 组装与写盘约定（供 `scripts/assemble.py` 与 `scripts/install.py` 遵循）

1. Markdown：`---\n<frontmatter>\n---\n\n<正文>`；frontmatter 字段顺序按 `field_map` 声明顺序，
   再追加 `fixed`，保证同一输入多次安装产出字节一致（否则 update 会误判冲突）。
2. TOML：`name` / `description` 平铺，正文写入 `body_field`，用三引号包裹并转义
   `"""`、反斜杠与控制字符。
3. 落盘路径：`<discovery.user 展开后>/<agent 名><extension>`；同名文件是否受管理由归属清单判定，
   不在清单内即视为用户文件，不覆盖。
4. 模型字段一律不生成（各人用工具默认）。
5. Skill canonical + link：canonical 根 `~/.agents/skills/<名>/` 由 harness 从发布包装入并管理
   （唯一真相源）；`mode: link` 的工具在各自 `skill_discovery.user` 下建链接指向 canonical
   （Windows Junction / Linux 相对 symlink），`mode: canonical` 的工具直接读 canonical、零 link。

### skill 归属清单契约

`manifest.json` 的 `skillsAssembly` 结构：`skillsAssembly[tool][skill] = {path, hash, kind, linkTo?}`，
其中 `kind` 为 `canonical` / `link`；`linkTo` 仅 link 条目有，指向 canonical 同名目录。保留键
`_canonical = {path}` 记录 canonical 根，遍历工具时必须跳过它。卸载只删 link，canonical 在最后
一个引用它的工具卸载后才清理（仅删清单登记过且 hash 一致的目录，不碰 `~/.agents/skills` 里其它 skill）。

## 5. 待验证项汇总

- 各工具 user 级 `agents` 目录的确切路径与创建行为（四份 manifest 的 `notes.pending`）。
- `codebuddy` 的 `permissionMode` 取值域；`claude-code` 是否存在 `effort` 字段。
- `codex` 的 TOML 字段名（`developer_instructions` / `model_reasoning_effort` / `sandbox_mode`）与
  `features.*` 全局开关对子代理工具集的实际影响。
- 降级后的实际效果（温度档位、权限级别是否被工具采纳）。
- Skill link 跟随行为：CodeBuddy 已核实（能列出 Junction）；Claude Code 仅有 OpenSpec setup 文档声明、
  未实测；OpenCode 目录本机缺失，跨目录重复发现问题依旧存在。
- Windows Junction 上 `shutil.rmtree` 的真实行为（设计上完全绕开，见 §4 契约）。
