"""模板库用例：PRD 9 章契约、dev 双模板 8 章与分端 H3 差异。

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
DEV_TEMPLATES = {
    "backend": TEMPLATES_DIR / "dev" / "backend.md",
    "frontend": TEMPLATES_DIR / "dev" / "frontend.md",
}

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


def h3_of(text: str, heading_contains: str) -> list[str]:
    """取某个 H2 章节下的全部 H3 标题。

    Args:
        text: 产物骨架文本。
        heading_contains: 目标 H2 标题包含的关键字。

    Returns:
        该章节下的 H3 标题原文列表（含编号，保持出现顺序）。
    """
    collected: list[str] = []
    inside = False
    for line in text.splitlines():
        if line.startswith("## "):
            inside = heading_contains in line
            continue
        if inside and line.startswith("### "):
            collected.append(line[4:].strip())
    return collected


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
        for field in ("schema", "status", "source", "revision"):
            self.assertIn("`" + field + "`", self.text)
        # 修正记录的条件规则必须写明。
        self.assertIn("revision ≥ 2", self.text)

    def test_prd_template_keeps_final_state_only_rule(self) -> None:
        self.assertIn("只记最终态", self.text)
        self.assertIn("过程态内容", self.text)
        # 与 clarify / prd-review 的边界必须写明，避免产物职责混淆。
        self.assertIn("clarify.md", self.text)
        self.assertIn("prd-review.md", self.text)


class DevTemplateTests(unittest.TestCase):
    """dev 双模板：共用 8 章 H2，H3 按端差异化。"""

    def setUp(self) -> None:
        self.texts = {
            name: read_template(path) for name, path in DEV_TEMPLATES.items()
        }
        self.bodies = {name: skeleton(text) for name, text in self.texts.items()}

    def test_dev_templates_share_eight_h2_and_differ_in_h3(self) -> None:
        for name, body in self.bodies.items():
            with self.subTest(template=name):
                titles = numbered_titles(body)
                self.assertEqual(len(titles), 8, name + " 必须是 8 章")
                self.assertEqual(section_titles(body, "##"), DEV_SECTIONS)

        backend_h3 = set(section_titles(self.bodies["backend"], "###"))
        frontend_h3 = set(section_titles(self.bodies["frontend"], "###"))
        self.assertTrue(
            {"接口设计", "数据模型", "功能设计", "并发与一致性"} <= backend_h3
        )
        self.assertTrue(
            {"UI设计", "功能设计", "依赖接口与数据契约"} <= frontend_h3
        )
        self.assertEqual(
            backend_h3 & {"UI设计", "依赖接口与数据契约"}, set()
        )
        self.assertEqual(frontend_h3 & {"接口设计", "数据模型", "并发与一致性"}, set())

        self.assertEqual(
            h3_of(self.bodies["backend"], "总体设计")[:4],
            [
                "3.1 技术选型与整体方案",
                "3.2 架构分层与服务边界",
                "3.3 主链路流程",
                "3.4 模块与文件结构",
            ],
        )
        self.assertEqual(
            h3_of(self.bodies["backend"], "详细设计"),
            [
                "4.1 接口设计",
                "4.2 数据模型",
                "4.3 功能设计",
                "4.4 并发与一致性",
            ],
        )
        self.assertEqual(
            h3_of(self.bodies["frontend"], "总体设计")[:4],
            [
                "3.1 技术选型与整体方案",
                "3.2 页面与组件结构",
                "3.3 主链路流程",
                "3.4 模块与文件结构",
            ],
        )
        self.assertEqual(
            h3_of(self.bodies["frontend"], "详细设计"),
            ["4.1 UI设计", "4.2 功能设计", "4.3 依赖接口与数据契约"],
        )

    def test_function_design_is_h3_under_detailed_design(self) -> None:
        for name, body in self.bodies.items():
            with self.subTest(template=name):
                detailed = h3_of(body, "详细设计")
                self.assertTrue(detailed, name + " 的详细设计必须有 H3 子章节")
                self.assertIn("功能设计", section_titles(body, "###"))
                expected_first = "接口设计" if name == "backend" else "UI设计"
                expected_position = 2 if name == "backend" else 1
                self.assertTrue(detailed[0].startswith("4.1"))
                self.assertIn(expected_first, detailed[0])
                self.assertTrue(detailed[expected_position].endswith("功能设计"))
                h2 = section_titles(body, "##")
                self.assertNotIn("功能设计", h2, "功能设计不得是并列 H2")

    def test_dev_templates_declare_frontmatter_contract(self) -> None:
        for name, text in self.texts.items():
            with self.subTest(template=name):
                meta = frontmatter(text)
                self.assertEqual(meta["schema"], "dev-design/v1")
                self.assertEqual(meta["name"], name)
                for field in CANDIDATE_FIELDS:
                    self.assertIn(field, meta)
                for field in (
                    "name",
                    "status",
                    "source",
                    "inputType",
                    "template",
                    "template_selection",
                    "revision",
                    "name_source",
                ):
                    self.assertIn("`" + field + "`", text)
                self.assertIn("<YYYYMMDD>-req-", text, "需求名须使用日期前缀格式")
                self.assertIn(name + "@", text, "template 字段须指向本模板文件")
                for selection in ("用户确认", "init 指定"):
                    self.assertIn(
                        selection, text, "template_selection 两值必须写清"
                    )
                self.assertNotIn(
                    "最小骨架", text, "模板缺失即阻断，不保留兜底值"
                )

    def test_dev_templates_state_layout_discipline(self) -> None:
        for name, body in self.bodies.items():
            with self.subTest(template=name):
                for section in ("总体设计", "详细设计", "验证与回退安排"):
                    self.assertIn(section, section_titles(body, "##"))
                self.assertIn("只记最终态", self.texts[name])
                self.assertIn("过程态内容", self.texts[name])


class TemplateLibraryTests(unittest.TestCase):
    """模板库整体：候选元信息齐备、无 generic、test 目录仅占位。"""

    def test_all_templates_declare_candidate_metadata(self) -> None:
        files = sorted(TEMPLATES_DIR.glob("*/*.md"))
        self.assertTrue(files, "模板库不得为空")
        for path in files:
            with self.subTest(template=path.name):
                meta = frontmatter(read_template(path))
                for field in CANDIDATE_FIELDS:
                    self.assertIn(field, meta, path.name + " 缺候选元信息： " + field)
                self.assertIn(meta["schema"], {"dev-design/v1", "prd/v1"})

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
