---
name: language-coding-standards
description: 进行任何代码生成或代码审查时调用本技能以加载目标语言编码规范；语言从上下文（dev-design「技术选型」）确定，缺失时扫描项目文件探测。适用于 Python/Go/JavaScript-TypeScript/C-C++/SQL。
---

# 语言编码规范（上下文优先 + 探测兜底）

本技能按需加载对应语言的编码规范，避免一次性把全部规范塞进上下文。

## 步骤1：确定目标语言

1. 上下文优先：若上下文已明确目标语言（如 `dev-design.md`「技术选型」段写明的语言/框架/版本），直接采用，不重复探测。
2. 探测兜底：上下文无明确语言时，扫描项目根目录：
   - `package.json` / `tsconfig.json` / `*.js` / `*.ts` / `*.tsx` / `*.jsx` → `references/javascript-coding-standards.md`
   - `setup.py` / `pyproject.toml` / `requirements.txt` / `*.py` → `references/python-coding-standards.md`
   - `go.mod` / `go.sum` / `*.go` → `references/go_coding_standards.md`
   - `CMakeLists.txt` / `Makefile` / `*.c` / `*.cpp` / `*.h` / `*.hpp` / `*.cc` / `*.cxx` → `references/c_cpp_coding_standards.md`
   - `*.sql` / `*.ddl` / `*.dml` / `migrations/*` → `references/sql_coding_standards.md`
3. 多语言项目：优先只加载"本次任务目标语言"的规范；上下文未指明时加载探测到的全部并提示用户聚焦。

## 步骤2：读取并执行规范

`read references/<对应文件>` 全文并逐条执行；路径相对本 SKILL.md 所在目录，未被点名的 reference 不进上下文。

## 无法匹配

无法识别任何语言时，仅执行通用维度的审查/处理，不加载任何编码规范。
