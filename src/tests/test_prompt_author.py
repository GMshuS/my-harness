"""prompt-author skill 资产用例：L1 唯一真相源、L2 契约、步骤 0 判定、创建/审查流程与自检。

沿用 test_agent_bodies.py / test_header_spec.py 的资产断言惯例，纯标准库 unittest
即可运行；PyYAML 缺失时 frontmatter 解析降级为顶层键值解析，不阻塞本文件用例。
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path
from typing import Any, cast

SRC_DIR = Path(__file__).resolve().parents[1]
SKILLS_DIR = SRC_DIR / "skills"
SKILL_PATH = SKILLS_DIR / "prompt-author" / "SKILL.md"
HEADER_SPEC_PATH = SRC_DIR / "agents" / "header-spec.yaml"

# 与 configuration.py 的 MD_FRONTMATTER 同口径：--- 包裹且内容可解析为 dict。
FRONTMATTER_RE = re.compile(
    r"\A---[ \t]*\r?\n(?P<body>.*?)\r?\n---(?:[ \t]*\r?\n|\Z)", re.DOTALL
)
# 设计 6.1.1 的 9 条准则标题：全文各只出现一次（SSOT）。
RULE_TITLES = (
    "只写大模型不知道的",
    "正向定义",
    "只写确定约束",
    "规则只写一处",
    "简洁",
    "同样特性同样措辞",
    "不写跨文件知识",
    "加粗只标真会错的",
    "多用表格",
)
# 设计 6.1.2 / header-spec.yaml 的语义键集合。
SEMANTIC_KEYS = ("name", "description", "mode", "temperature", "tools", "permission")
# 设计 6.1.3 判定表 6 行（含无法归类文件的反问行）：(输入特征, 对象, 动作)。
DECISION_ROWS = (
    ("指定文件在 `skills/` 下或名为 `SKILL.md`", "skill", "审查修改"),
    ("指定文件在 `agents/` 下或以 `# 角色：` 开头", "agent", "审查修改"),
    ("指定文件不在上述两类路径且内容也无上述特征", "待确认（反问）", "审查修改（待对象确认后）"),
    ("无文件 + 措辞明确指 skill", "skill", "创建"),
    ("无文件 + 措辞明确指 agent", "agent", "创建"),
    ("无文件 + 措辞模糊", "待确认（反问）", "创建（待对象确认后）"),
)
# 问题清单固定列头与判定取值，防止跨次产出语义漂移。
ISSUE_TABLE_HEADER = "`规则 | 判定 | 位置与问题 | 修改建议`"
VERDICTS = ("`符合`", "`不符合`", "`不适用`")
# 工具专属字段归属 manifest 层，编写层不得硬编码。
TOOL_ONLY_TOKENS = ("codex", "claude-code", "permissionMode", "effort", "TOML")

L1_HEADING = "## L1 统一准则（唯一真相源）"
L2_HEADING = "## L2 产出契约（源文件结构）"
L3_HEADING = "## L3 流程"
STEP0_HEADING = "### 对象与动作判定"
CREATE_HEADING = "### 创建流程"
REVIEW_HEADING = "### 审查修改流程"
CHECK_HEADING = "### 自检与错误契约"


def read_skill() -> str:
    """读取 prompt-author 正文。

    Returns:
        SKILL.md 全文。
    """
    return SKILL_PATH.read_text(encoding="utf-8")


def section_between(text: str, start: str, end: str = "") -> str:
    """截取两个标题之间的正文。

    Args:
        text: 完整正文。
        start: 起始标题。
        end: 结束标题；为空时截取到文末。

    Returns:
        两标题之间的文本；起始标题缺失时返回空串。
    """
    begin = text.find(start)
    if begin < 0:
        return ""
    stop = text.find(end, begin + len(start)) if end else -1
    return text[begin:] if stop < 0 else text[begin:stop]


def load_yaml_module() -> Any | None:
    """按需加载 PyYAML，缺失时返回 None。

    Returns:
        yaml 模块；第三方依赖未安装时为 None。
    """
    try:
        import yaml
    except ImportError:
        return None
    return yaml


def parse_frontmatter(text: str) -> dict[str, Any] | None:
    """按 doctor 口径解析 frontmatter，PyYAML 缺失时降级为顶层键值解析。

    Args:
        text: SKILL.md 全文。

    Returns:
        frontmatter 字典；无 frontmatter 或非 dict 时为 None。
    """
    match = FRONTMATTER_RE.match(text)
    if match is None:
        return None
    yaml = load_yaml_module()
    if yaml is None:
        parsed: dict[str, Any] = {}
        for line in match.group("body").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or ":" not in stripped:
                continue
            key, _, value = stripped.partition(":")
            parsed[key.strip()] = value.strip()
        return parsed
    try:
        loaded = yaml.safe_load(match.group("body"))
    except yaml.YAMLError:
        return None
    return loaded if isinstance(loaded, dict) else None


class L1SingleSourceTests(unittest.TestCase):
    """任务A-1：frontmatter 可解析 + 9 条准则唯一真相源。"""

    def test_l1_nine_rules_single_source(self) -> None:
        text = read_skill()
        frontmatter = parse_frontmatter(text)
        self.assertIsInstance(frontmatter, dict, "doctor 口径：frontmatter 必须是 dict")
        fields = cast(dict[str, Any], frontmatter)
        self.assertEqual(fields.get("name"), "prompt-author")
        self.assertTrue(str(fields.get("description", "")).strip(), "description 不得为空")

        l1 = section_between(text, L1_HEADING, L2_HEADING)
        self.assertTrue(l1, "必须存在 L1 准则章节")
        self.assertIn("唯一真相源", l1, "L1 必须声明唯一真相源")
        for title in RULE_TITLES:
            with self.subTest(rule=title):
                self.assertEqual(
                    text.count(title), 1, "准则条文全文只出现一次：" + title
                )
        for object_name in ("skill", "agent"):
            with self.subTest(object_name=object_name):
                self.assertNotIn(
                    object_name, l1.lower(), "L1 不得出现具体对象名：" + object_name
                )


class L2ContractAndDecisionTests(unittest.TestCase):
    """任务B-1：L2 源文件契约 + 步骤 0 判定表。"""

    def test_l2_contract_covers_both_source_types(self) -> None:
        text = read_skill()
        l2 = section_between(text, L2_HEADING, L3_HEADING)
        self.assertTrue(l2, "必须存在 L2 契约章节")
        for token in (
            "skill 源文件",
            "agent 源文件",
            "`src/skills/<名>/SKILL.md`",
            "`src/agents/<名>.md`",
            "`name` / `description`",
            "`# 角色：`",
            "`header-spec.yaml`",
            "manifest",
        ):
            with self.subTest(token=token):
                self.assertIn(token, l2, "L2 契约必须覆盖：" + token)
        for key in SEMANTIC_KEYS:
            with self.subTest(key=key):
                self.assertIn("`" + key + "`", l2, "L2 必须列出语义键：" + key)
        for token in (
            "tools_vocabulary",
            "permission_levels",
            "取值本身以 `src/agents/header-spec.yaml` 为准",
            "产出取值段前先读取该文件",
            "不新造键名或级别",
        ):
            with self.subTest(token=token):
                self.assertIn(token, l2, "L2 必须声明取值真相源：" + token)
        for token in TOOL_ONLY_TOKENS:
            with self.subTest(token=token):
                self.assertNotIn(token, l2, "L2 不得硬编码工具字段：" + token)

    def test_decision_table_five_rows_and_ambiguous_ask(self) -> None:
        text = read_skill()
        step0 = section_between(text, STEP0_HEADING, CREATE_HEADING)
        self.assertTrue(step0, "必须存在步骤 0 判定章节")
        for feature, obj, action in DECISION_ROWS:
            with self.subTest(feature=feature):
                row = "| " + feature + " | " + obj + " | " + action + " |"
                self.assertIn(row, step0, "判定表缺行：" + feature)
        self.assertIn("反问", step0, "模糊输入必须反问")
        self.assertIn("不猜", step0, "判不出不得猜测")
        for token in ("function author(input)", "resolve(input)", "ask_user", "RULES_10"):
            with self.subTest(token=token):
                self.assertIn(token, step0, "判定伪代码必须给出：" + token)


class CreateFlowTests(unittest.TestCase):
    """任务C-1：创建流程按对象契约产出，取值段只用语义键。"""

    def test_create_flow_header_keys_are_semantic_only(self) -> None:
        text = read_skill()
        flow = section_between(text, CREATE_HEADING, REVIEW_HEADING)
        self.assertTrue(flow, "必须存在创建流程章节")
        for token in ("用户描述", "文件路径", "类型词", "不适用"):
            with self.subTest(token=token):
                self.assertIn(token, flow, "创建输入契约必须声明：" + token)
        self.assertIn(
            "键只取 L2 列出的语义键", flow, "取值段必须引用 L2 语义键集合，不重述"
        )
        for token in TOOL_ONLY_TOKENS:
            with self.subTest(token=token):
                self.assertNotIn(token, flow, "创建流程不得硬编码工具字段：" + token)
        self.assertIn("不以 `---` 开头", flow, "agent 正文禁止自带 frontmatter")


class ReviewFlowTests(unittest.TestCase):
    """任务D-1：审查只读、逐条比对并产出问题清单与修改稿。"""

    def test_review_flow_compares_ten_rules_and_lists_issues(self) -> None:
        text = read_skill()
        flow = section_between(text, REVIEW_HEADING, CHECK_HEADING)
        self.assertTrue(flow, "必须存在审查修改流程章节")
        for token in (
            "不可读",
            "报输入错误并终止",
            "只读",
            "L1 10 条",
            "问题清单",
            "修改稿",
            "取值段修改稿",
            "不复制准则条文",
        ):
            with self.subTest(token=token):
                self.assertIn(token, flow, "审查流程必须声明：" + token)

    def test_review_issue_table_verdicts_are_unambiguous(self) -> None:
        text = read_skill()
        flow = section_between(text, REVIEW_HEADING, CHECK_HEADING)
        self.assertIn(ISSUE_TABLE_HEADER, flow, "问题清单列头与列序必须固定")
        for verdict in VERDICTS:
            with self.subTest(verdict=verdict):
                self.assertIn(verdict, flow, "判定取值必须固定：" + verdict)
        self.assertNotIn("命中 / 未命中", flow, "不得使用语义歧义的命中/未命中")
        self.assertIn("只修正判定为 `不符合` 的条目", flow, "修改稿只修正不符合条目")
        self.assertIn("列序与判定取值在每次产出中保持一致", flow, "必须声明清单格式跨次一致")


class SelfCheckTests(unittest.TestCase):
    """任务E-1：自检口径对齐 doctor 与 assemble，失败项显式返回。"""

    def test_self_check_aligns_doctor_and_assemble(self) -> None:
        text = read_skill()
        check = section_between(text, CHECK_HEADING)
        self.assertTrue(check, "必须存在自检与错误契约章节")
        for token in (
            "unparsable_skill_file",
            "assemble_body_has_frontmatter",
            "header-spec.yaml",
            "L2 语义键表",
            "清单格式不符",
            "不静默",
            "幂等",
            "问题清单列头与判定取值均固定",
            "不写盘",
        ):
            with self.subTest(token=token):
                self.assertIn(token, check, "自检契约必须声明：" + token)

        yaml = load_yaml_module()
        if yaml is not None:
            spec = yaml.safe_load(HEADER_SPEC_PATH.read_text(encoding="utf-8"))
            role = spec["agents"]["dev-flow-code"]
            self.assertTrue(
                set(SEMANTIC_KEYS).issubset(role),
                "header-spec 角色字段须与 L2 语义键一致",
            )


class DiscoveryAndIntegrationTests(unittest.TestCase):
    """任务T-1：doctor 可解析、链路动态扫描可发现、无绝对路径。"""

    def test_skill_parsable_by_doctor_and_discovered(self) -> None:
        self.assertTrue(SKILL_PATH.is_file(), "新增 skill 文件必须存在")
        text = read_skill()
        match = FRONTMATTER_RE.match(text)
        self.assertIsNotNone(match, "doctor 口径：frontmatter 分隔符必须成对")
        assert match is not None
        body = text[match.end() :]
        self.assertFalse(body.lstrip().startswith("---"), "正文不得再以 frontmatter 起始")

        discovered = sorted(
            path.name
            for path in SKILLS_DIR.iterdir()
            if path.is_dir() and (path / "SKILL.md").is_file()
        )
        self.assertIn("prompt-author", discovered, "新增 skill 须被动态扫描纳入")
        for name in discovered:
            with self.subTest(skill=name):
                parsed = parse_frontmatter(
                    (SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8")
                )
                self.assertIsInstance(parsed, dict, "skill frontmatter 须可解析：" + name)

        for token in ("d:\\", "D:\\", "d:/", "D:/"):
            with self.subTest(token=token):
                self.assertNotIn(token, text, "产出内容不含绝对路径：" + token)


if __name__ == "__main__":
    unittest.main()
