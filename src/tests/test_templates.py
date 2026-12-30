"""模板库用例：PRD 9 章契约、dev-standard 8 章与语义槽位契约。

用例直接解析模板文件本身（frontmatter + `### 产物骨架` 代码块），
保证「模板即输出定义」的契约在数据层可机械校验。
"""

from __future__ import annotations

import unittest
from pathlib import Path

import _bootstrap  # noqa: F401  路径注入（scripts）

import yaml

SRC_DIR = Path(__file__).resolve().parents[1]
TEMPLATES_DIR = SRC_DIR / "templates"
PRD_TEMPLATE = TEMPLATES_DIR / "prd" / "prd-standard.md"
DEV_TEMPLATE = TEMPLATES_DIR / "dev" / "dev-standard.md"

SKELETON_HEADING = "### 产物骨架"
SKELETON_FENCE = "```markdown"
CANDIDATE_FIELDS = ("name", "version", "applicable", "summary", "schema")

PRD_SECTIONS = [
    "需求背景与目标",
    "用户与场景",
    "功能需求（按功能）",
    "非功能需求",
    "范围与非目标",
    "验收标准",
    "依赖与风险",
    "待确认项",
    "修正记录",
]
DEV_SECTIONS = [
    "依据与设计基础",
    "背景与问题",
    "总体设计",
    "详细设计",
    "风险与约束",
    "验证与回退安排",
    "待确认项",
    "修正记录",
]
DEV_SLOTS = [
    "产品依据",
    "规格依据",
    "知识依据",
    "代码现状",
    "现状与动因",
    "目标",
    "非目标",
    "范围与核心问题",
    "技术选型与整体方案",
    "静态结构",
    "动态主链路",
    "模块与文件结构",
    "关键决策与否决理由",
    "UI 与状态视图",
    "接口契约 / 数据契约",
    "数据模型 / 存储设计",
    "功能设计",
    "并发与一致性",
    "路由 / 权限 / 深链恢复",
    "异常与错误路径",
    "一致性",
    "容量与性能",
    "迁移与回滚",
    "安全",
    "兼容",
    "视觉一致性",
    "可访问性（a11y）",
    "跨端契约漂移",
    "验收标准",
    "测试执行方式",
    "灰度与回滚",
    "视觉回归",
    "兼容矩阵",
]


def read_template(path: Path) -> str:
    """读取模板全文。

    Args:
        path: 模板文件路径。

    Returns:
        模板全文（UTF-8）。
    """
    return path.read_text(encoding="utf-8")


def frontmatter(text: str) -> dict[str, object]:
    """解析模板 frontmatter。

    Args:
        text: 模板全文。

    Returns:
        解析后的 frontmatter 字典。
    """
    if not text.startswith("---\n"):
        raise AssertionError("模板必须以 YAML frontmatter 开头")
    head = text[4:].partition("\n---\n")[0]
    parsed = yaml.safe_load(head)
    if not isinstance(parsed, dict):
        raise AssertionError("模板 frontmatter 必须是映射结构")
    return parsed


def skeleton(text: str) -> str:
    """取出 `### 产物骨架` 下的 markdown 代码块内容。

    Args:
        text: 模板全文。

    Returns:
        产物骨架文本（不含代码围栏）。
    """
    tail = text[text.index(SKELETON_HEADING) :]
    start = tail.index(SKELETON_FENCE) + len(SKELETON_FENCE)
    end = tail.index("```", start)
    return tail[start:end]


def raw_titles(text: str, level: str) -> list[str]:
    """按出现顺序提取标题原文（保留章节编号）。

    Args:
        text: 产物骨架文本。
        level: ``##`` 或 ``###``。

    Returns:
        标题原文列表，如 ``["4.1 功能设计", ...]``。
    """
    prefix = level + " "
    return [
        line[len(prefix) :].strip()
        for line in text.splitlines()
        if line.startswith(prefix) and line[len(prefix) :].strip()
    ]


def strip_number(title: str) -> str:
    """去掉标题的章节编号（``4.1 功能设计`` → ``功能设计``）。

    Args:
        title: 标题原文。

    Returns:
        去掉编号后的标题；无编号时原样返回。
    """
    token, _, rest = title.partition(" ")
    parts = [part for part in token.split(".") if part]
    if rest and parts and all(part.isdigit() for part in parts):
        return rest.strip()
    return title


def section_titles(text: str, level: str) -> list[str]:
    """按出现顺序提取标题（去掉章节编号）。

    Args:
        text: 产物骨架文本。
        level: ``##`` 或 ``###``。

    Returns:
        归一化标题列表。
    """
    return [strip_number(title) for title in raw_titles(text, level)]


def numbered_titles(text: str) -> list[str]:
    """提取 H2 的带编号标题。

    Args:
        text: 产物骨架文本。

    Returns:
        ``["1. 依据与设计基础", ...]`` 形式的列表。
    """
    return raw_titles(text, "##")


class PrdTemplateTests(unittest.TestCase):
    """PRD 模板：9 章结构与 `prd/v1` 契约 frontmatter。"""

    def setUp(self) -> None:
        self.text = read_template(PRD_TEMPLATE)
        self.body = skeleton(self.text)

    def test_prd_template_has_nine_sections_and_contract_frontmatter(self) -> None:
        meta = frontmatter(self.text)
        self.assertEqual(meta["schema"], "prd/v1")
        self.assertEqual(meta["name"], "prd-standard")
        for field in CANDIDATE_FIELDS:
            self.assertIn(field, meta, "模板候选元信息缺字段： " + field)

        titles = numbered_titles(self.body)
        self.assertEqual(len(titles), 9, "PRD 模板必须是 9 章：" + str(titles))
        self.assertEqual(section_titles(self.body, "##"), PRD_SECTIONS)

        # 契约 frontmatter 字段在「frontmatter 字段集」中有声明。
        for field in ("schema", "status", "revision"):
            self.assertIn("`" + field + "`", self.text)
        self.assertNotIn("`source`", self.text, "PRD 侧 source 字段已删除")
        # 修正记录的条件规则必须写明。
        self.assertIn("revision ≥ 2", self.text)

    def test_prd_template_keeps_final_state_only_rule(self) -> None:
        self.assertIn("只记最终态", self.text)
        self.assertIn("过程态内容", self.text)
        # 与 clarify / prd-review 的边界必须写明，避免产物职责混淆。
        self.assertIn("clarify.md", self.text)
        self.assertIn("prd-review.md", self.text)


class DevTemplateTests(unittest.TestCase):
    """dev-standard 模板：8 章 H2 固定，子章节语义槽位化。"""

    def setUp(self) -> None:
        self.text = read_template(DEV_TEMPLATE)
        self.body = skeleton(self.text)

    def test_dev_standard_has_eight_h2_and_no_fixed_h3(self) -> None:
        meta = frontmatter(self.text)
        self.assertEqual(meta["schema"], "dev-design/v1")
        self.assertEqual(meta["name"], "dev-standard")
        self.assertEqual(str(meta["version"]), "1.0")

        titles = numbered_titles(self.body)
        self.assertEqual(len(titles), 8, "dev 模板必须是 8 章")
        self.assertEqual(section_titles(self.body, "##"), DEV_SECTIONS)
        self.assertEqual(
            section_titles(self.body, "###"),
            [],
            "产物骨架不得写死 H3 子章节",
        )
        self.assertIn("H3 / H4 标题、编号和顺序不强制", self.text)
        self.assertIn("槽位语义识别", self.text)

    def test_dev_standard_declares_semantic_slots(self) -> None:
        for slot in DEV_SLOTS:
            with self.subTest(slot=slot):
                self.assertIn(slot, self.text, "语义槽位缺失： " + slot)

    def test_dev_standard_references_spec_in_basis_and_acceptance(self) -> None:
        self.assertIn("规格依据", self.text, "§1 必须声明规格依据槽位")
        self.assertIn("specs/<能力名>/spec.md", self.text, "必须指向 delta 规格路径")
        self.assertIn("行为类验收", self.text, "§6 验收标准须引用 spec 场景")
        self.assertIn("非功能验收项", self.text, "§6 须补充非功能验收")
        self.assertIn("与 spec 分工", self.text, "必须写明设计与 spec 的分工")

    def test_dev_standard_declares_frontmatter_contract(self) -> None:
        meta = frontmatter(self.text)
        self.assertEqual(meta["schema"], "dev-design/v1")
        self.assertEqual(meta["name"], "dev-standard")
        for field in CANDIDATE_FIELDS:
            self.assertIn(field, meta)
        for field in (
            "name",
            "status",
            "inputType",
            "template",
            "template_selection",
            "revision",
        ):
            self.assertIn("`" + field + "`", self.text)
        self.assertNotIn("`source`", self.text, "source 字段已删除")
        self.assertNotIn("`name_source`", self.text, "name_source 字段已删除")
        self.assertIn("<YYYYMMDD>-req-", self.text, "需求名须使用日期前缀格式")
        self.assertIn("dev-standard@1.0", self.text, "template 字段须指向本模板文件")
        for selection in ("用户确认", "init 指定"):
            self.assertIn(
                selection,
                self.text,
                "template_selection 两值必须写清",
            )
        self.assertNotIn("最小骨架", self.text, "模板缺失即阻断，不保留兜底值")

    def test_dev_standard_state_layout_discipline(self) -> None:
        h2 = section_titles(self.body, "##")
        for section in ("总体设计", "详细设计", "验证与回退安排"):
            self.assertIn(section, h2)
        self.assertIn("只记最终态", self.text)
        self.assertIn("讨论反复", self.text)
        self.assertIn("不适用 + 理由", self.text)


class TemplateLibraryTests(unittest.TestCase):
    """模板库整体：候选元信息齐备、dev 单模板、test 目录仅占位。"""

    def test_all_templates_declare_candidate_metadata(self) -> None:
        files = sorted(TEMPLATES_DIR.glob("*/*.md"))
        self.assertTrue(files, "模板库不得为空")
        for path in files:
            with self.subTest(template=path.name):
                meta = frontmatter(read_template(path))
                for field in CANDIDATE_FIELDS:
                    self.assertIn(field, meta, path.name + " 缺候选元信息： " + field)
                self.assertIn(meta["schema"], {"dev-design/v1", "prd/v1", "spec/v1"})

    def test_dev_library_has_only_standard_template(self) -> None:
        dev_files = sorted((TEMPLATES_DIR / "dev").glob("*.md"))
        self.assertEqual([path.name for path in dev_files], ["dev-standard.md"])
        self.assertFalse((TEMPLATES_DIR / "dev" / "backend.md").exists())
        self.assertFalse((TEMPLATES_DIR / "dev" / "frontend.md").exists())

    def test_template_library_has_no_generic_and_keeps_test_placeholder(self) -> None:
        self.assertFalse(
            (TEMPLATES_DIR / "dev" / "generic.md").exists(),
            "本期不引入 generic 模板（弱结构承载不了设计必需项）",
        )
        self.assertTrue(
            (TEMPLATES_DIR / "test" / ".gitkeep").is_file(),
            "templates/test 本期仅占位，需保留 .gitkeep",
        )
        self.assertEqual(
            list((TEMPLATES_DIR / "test").glob("*.md")),
            [],
            "本期不实现 dev-test 模板正文",
        )


if __name__ == "__main__":
    unittest.main()
