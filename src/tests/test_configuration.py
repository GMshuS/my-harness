"""项目配置用例：四文件模型的校验、按 id 合并、路径解析与业务参数注入。

内嵌 jsonschema 依赖链含编译扩展（rpds 为 cp312 产物），ABI 不匹配的解释器无法导入，
此时整个文件按跳过处理；权威运行见 plan.md「测试策略」，解释器为 CPython 3.12。
"""

from __future__ import annotations

import tempfile
import textwrap
import unittest
from pathlib import Path

import _bootstrap  # noqa: F401  路径注入（scripts）

from common import Blocked

try:
    import configuration
except ImportError:  # 内嵌 jsonschema / rpds 与当前解释器 ABI 不匹配
    configuration = None  # type: ignore[assignment]

VENDOR_READY = configuration is not None
SKIP_REASON = "内嵌 jsonschema/rpds 与当前解释器 ABI 不匹配，请在 CPython 3.12 下运行本文件"

CONFIG_TEXT = """
version: 1
knowledgeSources:
  - id: project-kb
    repository: git@example.com:team/project-kb.git
    entry: INDEX.md
    version: 2
"""

LOCAL_TEXT = """
version: 1
knowledgeSources:
  - id: project-kb
    localPath: ../kb/project
"""

DECLARATION_TEXT = """
version: 1
templates:
  prd: prd-standard
  dev: backend
  test: null
params:
  BATCH_MAX_HOURS: 12
"""


@unittest.skipUnless(VENDOR_READY, SKIP_REASON)
class ConfigurationResolveTests(unittest.TestCase):
    """resolve：共享配置 + 个人覆盖 → 有效配置、业务参数与来源。"""

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.workspace = Path(self._temp.name)
        self.project = self.workspace / configuration.PROJECT_DIR_NAME
        self.project.mkdir()

    def write(self, name: str, text: str) -> Path:
        """在项目配置目录写入一个 YAML 文件。

        Args:
            name: 文件名。
            text: YAML 文本（自动去掉公共缩进）。

        Returns:
            写入的文件路径。
        """
        path = self.project / name
        path.write_text(textwrap.dedent(text).lstrip(), encoding="utf-8")
        return path

    def test_resolve_merges_local_override_by_id(self) -> None:
        self.write(configuration.CONFIG_NAME, CONFIG_TEXT)
        local_file = self.write(configuration.LOCAL_NAME, LOCAL_TEXT)

        result = configuration.resolve(self.workspace)
        sources = result["config"]["knowledgeSources"]

        self.assertEqual(len(sources), 1, "同 id 覆盖不得新增条目")
        self.assertEqual(
            Path(sources[0]["localPath"]),
            (self.project / "../kb/project").resolve(),
            "config.local.yaml 的 localPath 覆盖未生效",
        )
        self.assertEqual(
            sources[0]["repository"],
            "git@example.com:team/project-kb.git",
            "按 id 覆盖不得丢掉共享字段",
        )
        self.assertEqual(sources[0]["version"], 2, "共享版本号必须保留")
        self.assertEqual(
            result["fieldSources"]["knowledgeSources.project-kb.localPath"],
            str(local_file.resolve()),
            "被覆盖字段的来源必须指向 config.local.yaml",
        )

    def test_effective_params_default_to_packing_caps(self) -> None:
        self.write(configuration.CONFIG_NAME, CONFIG_TEXT)

        defaults = configuration.resolve(self.workspace)["effectiveParams"]
        self.assertEqual(
            defaults,
            {
                "BATCH_MAX_LOC": 1500,
                "BATCH_MAX_FILES": 20,
                "BATCH_MAX_HOURS": 20,
            },
            "缺少 schema.yaml 时必须回落到打包口径缺省值",
        )

        self.write(configuration.DECLARATION_NAME, DECLARATION_TEXT)
        declared = configuration.resolve(self.workspace)["effectiveParams"]
        self.assertEqual(
            declared,
            {
                "BATCH_MAX_LOC": 1500,
                "BATCH_MAX_FILES": 20,
                "BATCH_MAX_HOURS": 12,
            },
            "schema.yaml.params 必须覆盖缺省值且不引入废弃字段",
        )

    def test_legacy_batch_min_loc_is_accepted_and_ignored(self) -> None:
        self.write(configuration.CONFIG_NAME, CONFIG_TEXT)
        self.write(
            configuration.DECLARATION_NAME,
            "version: 1\nparams:\n  BATCH_MAX_HOURS: 12\n  BATCH_MIN_LOC: 80\n",
        )

        declared = configuration.resolve(self.workspace)["effectiveParams"]

        self.assertNotIn(
            "BATCH_MIN_LOC", declared, "存量废弃字段不得进入 effectiveParams"
        )
        self.assertEqual(
            declared["BATCH_MAX_HOURS"], 12, "忽略废弃字段不得影响有效参数覆盖"
        )

    def test_relative_paths_resolve_against_declaring_file(self) -> None:
        self.write(
            configuration.CONFIG_NAME,
            "version: 1\nknowledgeSources:\n  - id: project-kb\n"
            "    localPath: ../kb/project\n    entry: INDEX.md\n    version: 2\n",
        )

        config = configuration.resolve(self.workspace)["config"]
        knowledge = config["knowledgeSources"][0]

        self.assertEqual(
            Path(knowledge["localPath"]),
            (self.project / "../kb/project").resolve(),
            "相对路径必须以声明它的配置文件所在目录为基准",
        )
        self.assertEqual(
            knowledge["entry"],
            "INDEX.md",
            "entry 是 localPath 下的相对文件名，不解析",
        )
        self.assertEqual(knowledge["version"], 2, "知识库整数版本号需原样保留")

    def test_local_relative_path_resolves_against_local_file(self) -> None:
        self.write(configuration.CONFIG_NAME, CONFIG_TEXT)
        self.write(
            configuration.LOCAL_NAME,
            "knowledgeSources:\n  - id: project-kb\n    localPath: ./machine/kb\n",
        )

        config = configuration.resolve(self.workspace)["config"]

        self.assertEqual(
            Path(config["knowledgeSources"][0]["localPath"]),
            (self.project / "machine/kb").resolve(),
            "个人覆盖的相对路径必须以 config.local.yaml 所在目录为基准",
        )

    def test_missing_config_blocks(self) -> None:
        with self.assertRaises(Blocked) as context:
            configuration.resolve(self.workspace)
        self.assertIn("missing_config", str(context.exception))

    def test_duplicate_source_id_blocks(self) -> None:
        self.write(
            configuration.CONFIG_NAME,
            "version: 1\nknowledgeSources:\n  - id: dup\n    entry: A.md\n"
            "    version: 1\n  - id: dup\n    entry: B.md\n    version: 1\n",
        )
        with self.assertRaises(Blocked) as context:
            configuration.resolve(self.workspace)
        self.assertIn("duplicate_id", str(context.exception))

    def test_layout_and_product_sources_are_rejected(self) -> None:
        self.write(configuration.CONFIG_NAME, CONFIG_TEXT)
        self.write(
            configuration.DECLARATION_NAME,
            "version: 1\nlayout:\n  requirements: prd/\n",
        )
        with self.assertRaises(Blocked) as context:
            configuration.resolve(self.workspace)
        self.assertIn("invalid_config", str(context.exception))

        (self.project / configuration.DECLARATION_NAME).unlink()
        self.write(
            configuration.CONFIG_NAME,
            "version: 1\nproductSources:\n  - id: p1\n    localPath: ./p\n",
        )
        with self.assertRaises(Blocked) as context:
            configuration.resolve(self.workspace)
        self.assertIn("invalid_config", str(context.exception))

    def test_duplicate_yaml_key_blocks(self) -> None:
        self.write(configuration.CONFIG_NAME, "version: 1\nversion: 1\n")
        with self.assertRaises(Blocked) as context:
            configuration.resolve(self.workspace)
        self.assertIn("duplicate_yaml_key", str(context.exception))

    def test_local_override_of_unknown_source_blocks(self) -> None:
        self.write(configuration.CONFIG_NAME, CONFIG_TEXT)
        self.write(
            configuration.LOCAL_NAME,
            "knowledgeSources:\n  - id: absent\n    localPath: ./x\n",
        )
        with self.assertRaises(Blocked) as context:
            configuration.resolve(self.workspace)
        self.assertIn("unknown_source_id", str(context.exception))

    def test_local_override_cannot_change_version(self) -> None:
        self.write(configuration.CONFIG_NAME, CONFIG_TEXT)
        self.write(configuration.LOCAL_NAME, "version: 2\n")
        with self.assertRaises(Blocked) as context:
            configuration.resolve(self.workspace)
        self.assertIn("invalid_config", str(context.exception))

    def test_local_override_rejects_shared_only_fields(self) -> None:
        self.write(configuration.CONFIG_NAME, CONFIG_TEXT)
        self.write(
            configuration.LOCAL_NAME,
            "knowledgeSources:\n  - id: project-kb\n    localPath: ./kb\n"
            "    entry: OTHER.md\n",
        )
        with self.assertRaises(Blocked) as context:
            configuration.resolve(self.workspace)
        self.assertIn("invalid_config", str(context.exception))

    def test_unknown_param_blocks(self) -> None:
        self.write(configuration.CONFIG_NAME, CONFIG_TEXT)
        self.write(
            configuration.DECLARATION_NAME,
            "version: 1\nparams:\n  BATCH_MAX_LOC: 1500\n  UNKNOWN_PARAM: 1\n",
        )
        with self.assertRaises(Blocked) as context:
            configuration.resolve(self.workspace)
        self.assertIn("invalid_config", str(context.exception))

    def test_config_digest_is_stable_and_reflects_content(self) -> None:
        self.write(configuration.CONFIG_NAME, CONFIG_TEXT)
        first = configuration.resolve(self.workspace)["configDigest"]
        second = configuration.resolve(self.workspace)["configDigest"]

        self.assertEqual(len(first), 64, "摘要为 SHA-256 十六进制串")
        self.assertEqual(first, second, "同一内容重复解析必须得到同一摘要")

        self.write(configuration.LOCAL_NAME, LOCAL_TEXT)
        self.assertNotEqual(
            first,
            configuration.resolve(self.workspace)["configDigest"],
            "内容变化后摘要必须变化",
        )

    def test_resolve_does_not_write_any_file(self) -> None:
        self.write(configuration.CONFIG_NAME, CONFIG_TEXT)
        self.write(configuration.DECLARATION_NAME, DECLARATION_TEXT)
        before = sorted(path.name for path in self.project.iterdir())

        configuration.resolve(self.workspace)

        self.assertEqual(
            sorted(path.name for path in self.project.iterdir()),
            before,
            "config resolve 是只读命令，不得新增或删除文件",
        )


@unittest.skipUnless(VENDOR_READY, SKIP_REASON)
class ConfigurationDeclarationTests(unittest.TestCase):
    """load_declaration / effective_params：schema.yaml 的读取与参数注入。"""

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.workspace = Path(self._temp.name)
        (self.workspace / configuration.PROJECT_DIR_NAME).mkdir()

    def test_project_dir_is_dot_my_harness(self) -> None:
        self.assertEqual(configuration.PROJECT_DIR_NAME, ".my-harness")
        self.assertEqual(
            configuration.project_dir(self.workspace),
            (self.workspace / ".my-harness").resolve(),
            "项目配置目录必须落在 <工作区>/.my-harness/",
        )

    def test_load_declaration_absent_returns_empty(self) -> None:
        self.assertEqual(configuration.load_declaration(self.workspace), {})
        self.assertEqual(
            configuration.effective_params({}),
            configuration.DEFAULT_PARAMS,
            "无声明时必须回落缺省业务参数",
        )

    def test_load_declaration_returns_validated_content(self) -> None:
        path = self.workspace / ".my-harness" / configuration.DECLARATION_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(DECLARATION_TEXT).lstrip(), encoding="utf-8")

        declaration = configuration.load_declaration(self.workspace)

        self.assertEqual(declaration["templates"]["dev"], "backend")
        self.assertIsNone(declaration["templates"]["test"], "未选定模板必须显式写 null")
        self.assertEqual(
            configuration.effective_params(declaration)["BATCH_MAX_HOURS"], 12
        )

    def test_invalid_declaration_blocks(self) -> None:
        path = self.workspace / ".my-harness" / configuration.DECLARATION_NAME
        path.write_text("version: 2\n", encoding="utf-8")
        with self.assertRaises(Blocked) as context:
            configuration.load_declaration(self.workspace)
        self.assertIn("invalid_config", str(context.exception))


@unittest.skipUnless(VENDOR_READY, SKIP_REASON)
class SourceIssueTests(unittest.TestCase):
    """source_issues：路径与入口的三态检查（doctor 的只读数据来源）。"""

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name)
        self.kb = self.root / "kb"
        self.kb.mkdir()
        (self.kb / "INDEX.md").write_text("# 知识库\n", encoding="utf-8")

    def test_missing_local_path_and_missing_entry_reported(self) -> None:
        config = {
            "knowledgeSources": [
                {"id": "no-path", "entry": "INDEX.md", "version": 1},
                {
                    "id": "no-entry",
                    "localPath": str(self.kb),
                    "entry": "ABSENT.md",
                    "version": 1,
                },
            ]
        }

        issues = configuration.source_issues(config)

        self.assertIn("missing_local_path: knowledgeSources.no-path", issues)
        self.assertIn("missing_entry: knowledgeSources.no-entry", issues)
        self.assertNotIn("missing_source_path: knowledgeSources.no-path", issues)

    def test_reachable_dir_and_entry_reports_nothing(self) -> None:
        config = {
            "knowledgeSources": [
                {
                    "id": "k1",
                    "localPath": str(self.kb),
                    "entry": "INDEX.md",
                    "version": 1,
                }
            ]
        }

        self.assertEqual(configuration.source_issues(config), [])

    def test_unreachable_directory_reports_missing_source_path(self) -> None:
        config = {
            "knowledgeSources": [
                {
                    "id": "k1",
                    "localPath": str(self.root / "absent"),
                    "entry": "INDEX.md",
                    "version": 1,
                }
            ]
        }

        self.assertEqual(
            configuration.source_issues(config),
            ["missing_source_path: knowledgeSources.k1"],
            "目录不可达时不再继续判入口文件",
        )


if __name__ == "__main__":
    unittest.main()
