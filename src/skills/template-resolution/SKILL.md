---
name: template-resolution
description: 当 agent 需要按模板定义产物格式/章节结构时必须调用。统一"解析→选择→加载"协议，模板缺失即阻断、不兜底。输入 kind(prd|dev|spec|test)，输出 effectivePath 与模板选择结果。
---

# 核心原则

- **启动即解析**：每次运行第一件事解析模板，一次为准、不重复询问
- **解析≠套用**：解析阶段只记 path，不读正文；讨论/澄清阶段不套模板
- **缺失即阻断**：无候选 / 路径失效 / 加载失败 → 阻断，不产出、不兜底骨架
- **成文前加载**：只在落笔/草稿/成稿前全文加载，章节与字段以模板为准
- **路径由工具给**：不自行拼路径、不手改模板；候选由工具给出，不自行扫目录
- **严格阻断**：解析在启动第 0 步完成，缺失立即阻断，澄清/讨论阶段也不进入

# 工作流程

## 步骤 1：解析（启动第 0 步，一次为准）

```text
my-harness templates --kind <kind> --workspace <项目根> --json
  → effective 非空：记下 effectivePath，暂不加载全文
  → effective 为 null：列 candidates 让用户选一次（agent 不代选），记下选中候选的 path
  → 无候选 / effectivePath 缺失 / 全文加载失败：阻断，
    提示「模板不可用，请先 init 或配置模板」，不进入后续流程
```

- `source` 取 `project` / `global` / `none`，`effectivePath` 为命中模板的绝对路径
- `test` 类别当前预留为空（工具返回 `reserved=true`），按严格阻断口径会阻断；调用方须确认是否接受
- 不合法候选由工具排除，本 skill 不重复校验元信息、不自行扫目录

## 步骤 2：成文前加载

按 `effectivePath` 全文加载模板，产物的章节结构与字段以模板为准；本 skill 不提供任何最小骨架。

# 输出（调用方记牢）

- `effectivePath`：命中模板的绝对路径
- `template: <name>@<version>`
- `template_selection: 用户确认 | init 指定`（用户当场选或确认默认记 `用户确认`；`source=project` 即 `schema.yaml` 已指定记 `init 指定`）
