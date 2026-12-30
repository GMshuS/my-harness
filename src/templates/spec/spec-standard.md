---
name: spec-standard
version: 1.0
applicable: 所有涉及系统外部行为新增 / 修改 / 删除的需求
summary: 按 OpenSpec 语法声明本次变更的 delta 规格：ADDED / MODIFIED / REMOVED / RENAMED 需求与场景。
schema: spec/v1
---

# 输出定义

> 加载后即提示词的一部分，说明文字不写入产物。本文件分「输出格式定义」与「约束与要求」两块；
> 本文件 frontmatter 与「产物骨架」共同构成 `spec.md` 的完整输出定义。

## 一、输出格式定义

### 产物骨架

> 以下代码块即 delta 规格的骨架，写入时**去掉代码外层围栏**；`{内容}` 须替换为实际内容，不留空占位。
> 文件位于 `$DOC_PATH/specs/<能力名>/spec.md`；`<能力名>` 为稳定的 kebab-case 能力目录名。
> 只写本次变更的需求，不复制主规格全量；没有操作的段落整段省略。

```markdown
# Spec Delta

> 设计版本：dev-design.md @revision {N}

## Purpose

{仅当本次引入全新能力时填写：一句话说明该能力做什么、为什么存在；修改既有能力时不写本节}

## ADDED Requirements

### Requirement: {需求名}

{系统必须做什么，使用「系统应……」一句话描述}

#### Scenario: {场景名}

- **WHEN** {触发条件}
- **THEN** {系统响应}

## MODIFIED Requirements

### Requirement: {已有需求名}

{变更后的完整需求描述；行为有变化时按新行为重写}

#### Scenario: {场景名}

- **WHEN** {触发条件}
- **THEN** {系统响应}

## REMOVED Requirements

### Requirement: {被移除的需求名}

## RENAMED Requirements

- FROM: `### Requirement: {原名}`
- TO: `### Requirement: {新名}`
```

## 二、约束与要求

### 格式纪律

- **四个操作段**：`## ADDED Requirements` / `## MODIFIED Requirements` / `## REMOVED Requirements` / `## RENAMED Requirements`；本次没有操作的段落省略，不得留空标题
- **需求标题**：一律 `### Requirement: {名}`；**场景标题**：一律 `#### Scenario: {名}`
- **场景句式**：场景内容用 `- **WHEN** ...` / `- **THEN** ...` 两行表达；一条需求至少一个场景
- **Purpose**：仅新增能力时写，用一句话说明能力职责；修改既有能力时不写
- **设计版本**：标题下 `> 设计版本：dev-design.md @revision {N}` 记录本次对应的设计修订号，`N` 取 `dev-design.md` frontmatter 的 `revision`

### 内容纪律

- **只写行为**：描述系统必须做什么（外部可观察行为），不写实现细节、技术选型与内部结构——那些归 `dev-design.md`
- **只记最终态**：写本次变更后的最终行为，不写讨论过程、被否决方案与中间态
- **与设计一致**：同一需求的接口、状态、错误路径与验收场景必须与 `dev-design.md` 对应章节一致；不一致时以用户确认为准并同步修改。行为类验收以本文件场景为准，`dev-design.md` §6 只做引用并补充非功能验收项
- **一个能力一份 delta**：每个能力目录下只放一份 `spec.md`；同一能力的多处需求变更都写进这一份，用不同操作段区分
- **可验证**：每条需求能由场景判定达成与否；不可判定、含糊的表述不得写入

### 职责边界

- 本模板定义 `spec.md` 的产物结构与字段约束，只约束落笔产物，不描述流程动作、确认机制、写盘或状态管理
- delta 规格在归档时由 `archive-flow` 合并进主规格 `docs/my-harness/specs/<能力名>/spec.md`；主规格不保留 delta 操作段标题
