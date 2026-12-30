"""agent 正文用例：纯 MD 无 frontmatter、契约命名、双读、阶段与产物版本化。

本文件由多个正文任务共用：批次2 覆盖 dev-flow-code / dev-flow-code-review / dev-flow-bugfix 三份，
批次3 在同一文件追加 prd-flow / design-flow / dev-flow / dev-flow-plan 四份。
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1]
AGENTS_DIR = SRC_DIR / "agents"

# 本批（任务H-5）交付的三份正文：编码、审查、修复。
BATCH_BODIES = ("dev-flow-code", "dev-flow-code-review", "dev-flow-bugfix")
# 旧版产物名，必须在改名后完全消失（dev-plan.md / dev-code.md 已取代）。
RETIRED_DOC_NAMES = ("$DOC_PATH/plan.md", "$DOC_PATH/code.md", "@dev-review")
# 分片拼接：本文件自身也不得出现历史实现目录写法（由 test_harness_entry 的目录守卫强制）。
LEGACY_DIR_TOKEN = "l" + "ib/"


def read_body(name: str) -> str:
    """读取一份 agent 正文。

    Args:
        name: agent 名（不含扩展名）。

    Returns:
        正文全文。
    """
    return (AGENTS_DIR / (name + ".md")).read_text(encoding="utf-8")


def agent_missing(name: str) -> str:
    """生成 frontmatter 违规的断言提示。

    Args:
        name: agent 名。

    Returns:
        断言失败时展示的说明文本。
    """
    return "正文不得含 YAML frontmatter（头部字段由 header-spec + adapter 生成）： " + name


class AgentBodyBaselineTests(unittest.TestCase):
    """全部正文的共同基线：纯 MD、无 frontmatter、无历史实现目录残留。"""

    def test_all_bodies_exist_and_are_plain_markdown(self) -> None:
        for name in BATCH_BODIES:
            with self.subTest(agent=name):
                body = read_body(name)
                self.assertTrue(
                    body.startswith("# "),
                    "正文必须以一级标题开头：头部字段由 header-spec + adapter 生成",
                )
                self.assertFalse(
                    body.startswith("---"), agent_missing(name)
                )

    def test_bodies_use_doc_path_anchor(self) -> None:
        for name in BATCH_BODIES:
            with self.subTest(agent=name):
                self.assertIn("$DOC_PATH", read_body(name), "产物路径必须统一锚在 $DOC_PATH")

    def test_bodies_have_no_legacy_dir_paths(self) -> None:
        for name in BATCH_BODIES:
            with self.subTest(agent=name):
                self.assertNotIn(
                    LEGACY_DIR_TOKEN,
                    read_body(name),
                    "内部实现目录为 scripts/，正文不得残留历史实现目录写法",
                )

    def test_bodies_do_not_reference_retired_doc_names(self) -> None:
        for name in BATCH_BODIES:
            body = read_body(name)
            for retired in RETIRED_DOC_NAMES:
                with self.subTest(agent=name, retired=retired):
                    self.assertNotIn(retired, body, "陈旧产物名必须改净")

    def test_state_file_is_dev_flow_state(self) -> None:
        for name in ("dev-flow-code-review", "dev-flow-bugfix"):
            body = read_body(name)
            with self.subTest(agent=name):
                self.assertIn(
                    "dev-flow-state.json", body, "状态文件名必须为 dev-flow-state.json"
                )
                self.assertNotIn(
                    ".flow-state.json", body, "旧状态文件名必须完全改净"
                )


class BugfixFlowBodyTests(unittest.TestCase):
    """迁移后的完整修复流程正文：纯 MD、产物契约与本项目 skill 映射。"""

    def setUp(self) -> None:
        self.body = read_body("bugfix-flow")

    def test_body_is_plain_markdown_with_doc_path(self) -> None:
        self.assertTrue(self.body.startswith("# 角色："))
        self.assertFalse(self.body.startswith("---"), agent_missing("bugfix-flow"))
        self.assertIn("$DOC_PATH", self.body, "产物路径必须锚在 $DOC_PATH")

    def test_body_uses_project_skill_names(self) -> None:
        for skill in (
            "language-coding-standards",
            "build-verify",
            "test-verify",
            "commit-msg-format",
        ):
            with self.subTest(skill=skill):
                self.assertIn("`" + skill + "`", self.body, "必须调用本项目已有 skill")
        self.assertNotIn("language-detect", self.body, "源项目 skill 名必须改净")
        self.assertNotIn("git-autocommit", self.body, "本项目未实现该 agent")

    def test_body_keeps_flow_contracts(self) -> None:
        for token in (
            ".flow-state.json",
            "fix-plan-v{$ATTEMPT}.md",
            "fix-result-v{$ATTEMPT}.md",
            "commit-msg.txt",
            "请确认（第 $ROUND_COUNT/5 轮）",
            "请确认修复结果",
        ):
            with self.subTest(token=token):
                self.assertIn(token, self.body, "迁移必须保留原流程契约")


class DeveloperAgentContractTests(unittest.TestCase):
    """三份开发正文的双读契约与版本化产物命名。"""

    def test_three_agents_use_dual_read_and_versioned_reports(self) -> None:
        for name in BATCH_BODIES:
            body = read_body(name)
            with self.subTest(agent=name):
                self.assertIn(
                    "dev-design.md", body, "必须双读一：dev-design.md（方案 SSOT）"
                )
                self.assertIn("dev-plan.md", body, "必须双读二：dev-plan.md（任务与验收）")

        code = read_body("dev-flow-code")
        self.assertIn("$DOC_PATH/dev-code.md", code, "编码报告改名为 dev-code.md")
        self.assertIn("`$DOC_PATH/dev-plan.md`", code, "勾选对象为 dev-plan.md 而非 plan.md")

        review = read_body("dev-flow-code-review")
        self.assertIn(
            "review-v${ITERATION}.md", review, "审查报告必须版本化为 review-v{N}.md"
        )
        self.assertIn("$DOC_PATH/dev-code.md", review, "审查输入为编码报告 dev-code.md")
        self.assertIn("iteration", review, "版本号取自 dev-flow-state.json 的 iteration")

        bugfix = read_body("dev-flow-bugfix")
        self.assertIn(
            "bugfix-v${ITERATION}.md", bugfix, "修复报告必须版本化为 bugfix-v{N}.md"
        )
        self.assertIn("review-v${ITERATION}.md", bugfix, "修复输入为本轮审查报告")

    def test_code_agent_checks_design_conflict_before_coding(self) -> None:
        code = read_body("dev-flow-code")
        self.assertIn("设计需修订", code, "计划与设计冲突时必须回退 design-flow，不自行改方案")

    def test_review_agent_declares_three_state_conclusion(self) -> None:
        review = read_body("dev-flow-code-review")
        for state in ("通过", "不通过", "无法判定"):
            with self.subTest(state=state):
                self.assertIn(state, review, "审查结论必须保留三态")

    def test_bugfix_agent_forbids_root_cause_reanalysis(self) -> None:
        bugfix = read_body("dev-flow-bugfix")
        self.assertIn(
            "根因与修复方案以 `$REVIEW_FILE` 为准", bugfix, "修复只按审查方案执行"
        )


LEVEL_BODIES = ("prd-flow", "design-flow", "dev-flow", "dev-flow-plan")
PRD_STAGES = ("clarify", "draft", "review")
PRD_STATE_FIELDS = (
    "schema",
    "feature",
    "docPath",
    "stage",
    "status",
    "revision",
    "time",
)
PRD_OUTPUTS = ("clarify.md", "prd.md", "prd-review.md")
PRD_REVIEW_DIMENSIONS = ("完整性", "一致性", "可验证性", "无歧义", "可实现性", "范围合理性")
PRD_CLARIFY_ELEMENTS = (
    "背景与动因",
    "目标",
    "非目标",
    "用户与场景",
    "范围",
    "约束",
    "待确认",
)


class WorkflowAgentBaselineTests(unittest.TestCase):
    """上层四份正文的共同基线：纯 MD、无历史产物名、无历史目录写法。"""

    def test_level_bodies_are_plain_markdown(self) -> None:
        for name in LEVEL_BODIES:
            with self.subTest(agent=name):
                body = read_body(name)
                self.assertTrue(body.startswith("# "), "正文必须以一级标题开头")
                self.assertFalse(body.startswith("---"), agent_missing(name))

    def test_level_bodies_do_not_reference_retired_doc_names(self) -> None:
        for name in LEVEL_BODIES:
            body = read_body(name)
            for retired in RETIRED_DOC_NAMES:
                with self.subTest(agent=name, retired=retired):
                    self.assertNotIn(retired, body, "陈旧产物名必须改净")

    def test_level_bodies_have_no_legacy_dir_paths(self) -> None:
        for name in LEVEL_BODIES:
            with self.subTest(agent=name):
                self.assertNotIn(
                    LEGACY_DIR_TOKEN,
                    read_body(name),
                    "内部实现目录为 scripts/，正文不得残留历史实现目录写法",
                )

    def test_agent_bodies_do_not_hardcode_undotted_harness_dir(self) -> None:
        for path in sorted(AGENTS_DIR.glob("*.md")):
            with self.subTest(agent=path.stem):
                self.assertEqual(
                    re.findall(
                        r"(?<!docs/)(?<![.\w])my-harness/",
                        path.read_text(encoding="utf-8"),
                    ),
                    [],
                    "agent 正文不得把产物目录写成无点的 my-harness/（仅允许 docs/my-harness/ 或 .my-harness/）",
                )

    def test_level_bodies_use_dev_flow_state(self) -> None:
        for name in ("design-flow", "dev-flow"):
            with self.subTest(agent=name):
                body = read_body(name)
                self.assertIn("dev-flow-state.json", body)
                self.assertNotIn(".flow-state.json", body, "旧状态文件名必须完全改净")


class PrdFlowBodyTests(unittest.TestCase):
    """prd-flow：三段流程、7 字段 state、三产物、人拍板评审。"""

    def test_prd_flow_declares_three_stages_seven_fields_and_three_outputs(
        self,
    ) -> None:
        body = read_body("prd-flow")

        for stage in PRD_STAGES:
            with self.subTest(stage=stage):
                self.assertIn(stage, body, "三段流程必须齐全：clarify → draft → review")
        self.assertIn("不设 revise", body, "修订在 review 循环内，不单设 revise 阶段")

        for field in PRD_STATE_FIELDS:
            with self.subTest(field=field):
                self.assertIn(field, body, "极简 state 必须声明 7 个字段")
        self.assertIn("不含", body, "必须显式声明 state 去掉了哪些字段")
        self.assertNotIn(
            '"iteration"', body, "产品侧 state 不含 iteration 字段（评审单份覆盖）"
        )
        self.assertIn("prd-flow-state/v1", body, "schema 标识必须写明")

        for output in PRD_OUTPUTS:
            with self.subTest(output=output):
                self.assertIn(output, body, "三产物必须齐全")
        self.assertIn("单份覆盖", body, "prd-review.md 为单份覆盖，不按版本累积")

        for dimension in PRD_REVIEW_DIMENSIONS:
            with self.subTest(dimension=dimension):
                self.assertIn(dimension, body, "评审 6 维度必须齐全")
        for element in PRD_CLARIFY_ELEMENTS:
            with self.subTest(element=element):
                self.assertIn(element, body, "澄清 7 要素必须齐全")

        self.assertIn("人工结论", body, "评审结论由人给，AI 只出清单")
        self.assertIn("不冒充独立审查者", body, "AI 不得冒充审查者给通过与否")


class DesignFlowBodyTests(unittest.TestCase):
    """design-flow：写入决策门禁、三源依据、铁律与状态判定字段。"""

    def test_design_flow_requires_write_gate_and_three_source_basis(self) -> None:
        body = read_body("design-flow")

        self.assertIn("滚动批量确认门禁", body, "必须声明滚动批量确认门禁（人确认才落盘）")
        self.assertIn("无人确认不写入", body, "门禁必须写进铁律")
        self.assertIn("无草案文件", body, "未确认内容不得以草案形式落盘")

        for source in ("产品依据", "知识依据", "代码现状"):
            with self.subTest(source=source):
                self.assertIn(source, body, "依据段必须三源并列")
        self.assertIn("@v", body, "知识依据必须带版本号")

        self.assertIn("只设计不实现", body, "铁律一：只设计不实现")
        self.assertIn("不在 agent 内做启动决策", body, "铁律二：不做启动决策")

        self.assertIn("status", body, "status 是 dev-flow 的前置校验判定字段")
        self.assertIn("已确认", body, "人工确认值必须写明")
        self.assertIn("inputType", body, "双输入类型字段必须写明")
        self.assertIn("类型A 产品需求", body, "类型A 产品需求输入必须写明")
        self.assertIn("类型B 技术需求", body, "类型B 技术需求输入必须写明")

    def test_design_flow_produces_spec_and_resolves_spec_template(self) -> None:
        body = read_body("design-flow")
        self.assertIn("kind=spec", body, "启动前置检查必须解析 spec 模板")
        self.assertIn("specs/<能力名>/spec.md", body, "必须强制产出 delta 规格")
        self.assertIn("同批确认、同批写盘", body, "规格必须与设计文档同批确认")

    def test_design_flow_revision_syncs_spec(self) -> None:
        body = read_body("design-flow")
        self.assertIn("同步更新", body, "设计修订时必须同步更新 spec")

    def test_archive_flow_contract(self) -> None:
        body = read_body("archive-flow")
        self.assertIn("status: 已确认", body, "归档前置为设计已确认")
        self.assertIn("docs/my-harness/specs/<能力名>/spec.md", body, "主规格路径必须写明")
        for segment in (
            "ADDED Requirements",
            "MODIFIED Requirements",
            "REMOVED Requirements",
            "RENAMED Requirements",
        ):
            with self.subTest(segment=segment):
                self.assertIn(segment, body, "归档合并规则必须覆盖四类操作段")
        self.assertIn("archivedAt", body, "归档必须记录归档时间")

    def test_design_flow_confirm_prompt_auto_updates_status(self) -> None:
        body = read_body("design-flow")
        self.assertIn("### 4.3 确认与回写", body, "必须有确认提示与回写规则")
        self.assertIn("是否确认设计", body, "成文后必须提示用户确认")
        self.assertIn("确认 / 通过 / 同意", body, "必须限定明确肯定语才视为确认")
        self.assertIn("`status` 保持 `待补充`", body, "未确认前必须保持待补充")
        self.assertIn("time.confirmedAt", body, "确认后必须同步 state 确认时间")

    def test_design_flow_has_structure_sections(self) -> None:
        body = read_body("design-flow")
        for heading in (
            "## 0. 定位与边界",
            "## 1. 核心准则",
            "## 2. 运行机制",
            "## 3. 契约",
            "## 4. 设计流程",
            "## 5. 交接与退出",
        ):
            with self.subTest(heading=heading):
                self.assertIn(heading, body, "结构骨架必须按设计给出")


class DevFlowBodyTests(unittest.TestCase):
    """dev-flow：前置校验、stage+status 两维、产物名与调度锚点。"""

    def test_dev_flow_checks_design_status_and_uses_stage_status(self) -> None:
        body = read_body("dev-flow")

        self.assertIn("前置校验", body, "启动第一件事必须是前置校验")
        self.assertIn("dev-design.md", body, "前置校验对象为设计产物")
        self.assertIn("status: 已确认", body, "必须校验设计 status=已确认")
        self.assertIn("显式启动", body, "显式启动 dev-flow 即视为批准，不读 gate")

        self.assertIn("`stage` + `status`", body, "进度必须用 stage+status 两维表达")
        for field in ("`stage`", "`status`", "`iteration`", "`revision`"):
            with self.subTest(field=field):
                self.assertIn(field, body, "state 字段必须在生命周期中体现")
        self.assertIn("dev-flow-state/v1", body, "state schema 标识必须写明")

    def test_dev_flow_uses_renamed_artifacts_and_anchors(self) -> None:
        body = read_body("dev-flow")

        self.assertIn("$DOC_PATH/dev-plan.md", body, "计划产物为 dev-plan.md")
        self.assertIn("$DOC_PATH/dev-code.md", body, "编码产物为 dev-code.md")
        self.assertIn("@dev-flow-code-review", body, "审查子代理改名为 dev-flow-code-review")
        self.assertIn("<!-- BATCH_START -->", body, "批次锚点必须保留")
        self.assertIn("是真理来源（SSOT）", body, "SSOT 指向设计，不再指向计划")

    def test_dev_flow_keeps_scheduling_ironclad_rules(self) -> None:
        body = read_body("dev-flow")

        self.assertIn("纯调度器", body, "职责边界必须保留")
        self.assertIn("重试上限 2 次", body, "同批重试上限必须保留")
        self.assertIn("iteration > 3", body, "防死循环计数必须保留")
        self.assertIn("无法判定（环境阻断）", body, "审查结论三态必须保留")
        self.assertIn("不消耗 iteration", body, "环境阻断不进修复循环")
        self.assertIn("5 轮", body, "计划确认循环上限必须保留")
        self.assertNotIn(
            "status: \"failed\"", body, "超限终止统一落 blocked，不再有 failed 状态"
        )


class DevPlanBodyTests(unittest.TestCase):
    """dev-flow-plan：保留批次规则、去掉方案类章节、业务参数运行时读取。"""

    def test_dev_plan_keeps_batch_rules_and_drops_design_sections(self) -> None:
        body = read_body("dev-flow-plan")

        for rule in ("BATCH_MAX_LOC", "BATCH_MAX_FILES", "BATCH_MAX_HOURS"):
            with self.subTest(rule=rule):
                self.assertIn(rule, body, "批次容量上限必须保留")
        for rule in (
            "拓扑分层",
            "相邻批次迭代合并",
            "重复直到不存在可合法合并的相邻批次",
            "超大任务兜底",
            "任务拆解规则",
        ):
            with self.subTest(rule=rule):
                self.assertIn(rule, body, "批次与拆解规则必须保留")
        self.assertIn("同批任务无依赖关系", body)
        self.assertNotIn("BATCH_MIN_LOC", body, "最小批次门槛已移除")
        self.assertNotIn("最小批次兜底", body, "最小批次兜底已移除")
        self.assertIn("config resolve", body, "容量阈值运行时读取，不写死数值")
        self.assertIn("1500", body, "缺省值口径必须写明")

        for dropped in ("技术选型：", "项目现状：", "架构设计/文件结构：", "数据模型（如适用）："):
            with self.subTest(dropped=dropped):
                self.assertNotIn(dropped, body, "方案类章节回归 dev-design.md，计划不再输出")

        self.assertIn("不重写技术选型", body, "计划只做设计 → 任务的翻译")
        self.assertIn("dev-design.md", body, "设计输入必须双读其一")
        self.assertIn("设计需修订", body, "发现设计问题必须回退 design-flow，不自行改")
        self.assertIn("dev-plan.md", body, "产物名为 dev-plan.md")

    def test_dev_plan_return_summary_drops_design_fields(self) -> None:
        body = read_body("dev-flow-plan")
        summary = body.partition("## 返回 dev-flow（调度摘要）")[2]

        self.assertTrue(summary, "必须保留返回 dev-flow 的调度摘要段")
        self.assertIn("不返回技术选型", summary, "返回摘要去掉方案字段")


class PrdFlowContractTests(unittest.TestCase):
    """prd-flow：第 0 步调用模板 skill、知识库先查后问、SSOT 仅 git add prd.md。"""

    def test_step_zero_template_and_knowledge_protocol(self) -> None:
        body = read_body("prd-flow")

        self.assertIn("第 0 步", body, "必须保留「第 0 步：模板解析」")
        self.assertIn(
            "`template-resolution` skill", body, "第 0 步必须显式调用模板 skill"
        )
        self.assertIn("kind=prd", body, "调用 skill 时必须传入 kind=prd")
        self.assertIn("effectivePath", body, "命中模板必须按 effectivePath 全文加载")
        self.assertIn("缺失即阻断", body, "模板缺失即阻断，不回退最小骨架")
        self.assertNotIn("最小骨架", body, "正文不得保留兜底骨架")
        self.assertIn("draft 前加载全文", body, "进入 draft 时才加载模板全文")

        self.assertIn("config resolve", body, "知识库协议必须经 config resolve 取来源")
        self.assertIn("先查后问", body, "知识库检索必须先查后问")
        self.assertIn("kb:", body, "知识引用必须用 kb:<id>/<路径> 形式")
        self.assertIn("@v", body, "知识引用必须带版本号")
        self.assertIn("知识库未覆盖", body, "未命中时必须明说知识库未覆盖")
        self.assertIn("知识库查阅记录", body, "clarify.md 必须留知识库查阅记录小节")
        self.assertIn("knowledge:", body, "prd.md frontmatter 增加可选 knowledge 字段")

        self.assertIn("git add prd.md", body, "定稿后只 git add SSOT 文件")
        self.assertIn("不 commit", body, "不自动提交")
        self.assertIn("非 Git 仓库", body, "非 Git 仓库警告并跳过")

    def test_prd_flow_removed_manual_template_scan(self) -> None:
        body = read_body("prd-flow")
        self.assertNotIn(
            "templates/prd/*.md", body, "模板候选交由 templates 命令，正文不再手扫目录"
        )


class DesignFlowContractTests(unittest.TestCase):
    """design-flow：去掉 productSources，第 0 步调用模板 skill，SSOT 只 git add。"""

    def test_no_product_sources_and_step_zero_template(self) -> None:
        body = read_body("design-flow")

        self.assertNotIn(
            "productSources", body, "产品依据改为用户显式给出的 prd.md 路径"
        )
        self.assertIn("用户显式给出的 `prd.md` 路径", body, "类型A 定位方式必须改写")

        self.assertIn("启动前置检查", body, "必须保留模板解析前置检查")
        self.assertIn(
            "`template-resolution` skill", body, "前置检查必须显式调用模板 skill"
        )
        self.assertIn("kind=dev", body, "调用 skill 时必须传入 kind=dev")
        self.assertIn("effectivePath", body, "命中模板必须按 effectivePath 全文加载")
        self.assertIn("缺失即阻断", body, "模板缺失即阻断，不回退最小骨架")

        self.assertIn("config resolve", body, "知识库协议必须经 config resolve 取来源")
        self.assertIn("先查后问", body, "知识库检索必须先查后问")
        self.assertIn("kb:", body, "知识引用必须用 kb:<id>/<路径> 形式")
        self.assertIn("@v", body, "知识引用必须带版本号")
        self.assertIn("知识库未覆盖", body, "未命中时必须明说知识库未覆盖")

        self.assertIn(
            "git add $DOC_PATH/dev-design.md", body, "确认后只 git add SSOT 文件"
        )
        self.assertIn("不 commit", body, "不自动提交")

    def test_design_flow_explore_layer_and_one_shot_write(self) -> None:
        body = read_body("design-flow")

        self.assertIn("对话自由，产物不自由", body, "讨论阶段不得被模板约束")
        self.assertIn("滚动批量确认", body, "确认机制必须改为按轮批量")
        self.assertIn("一次性成文", body, "写入节奏必须改为一次性成文")
        self.assertNotIn("阶段式落笔", body, "不再保留阶段式落笔")
        self.assertIn("未决问题", body, "未决问题必须显式落点")
        self.assertIn("按模板规定归位", body, "未决问题归位由模板决定，不预设章节号")
        self.assertIn("只读", body, "调查必须保持只读")
        self.assertIn("并行", body, "多模块调查必须允许并行只读")
        self.assertIn("`name`", body, "frontmatter 必须声明 name 字段")
        self.assertIn("`iteration`", body, "state 表必须列出 iteration")
        self.assertIn("记录需求名来源（供对账）", body, "需求名来源必须可追溯")
        self.assertNotIn("回退", body, "模板缺失阻断，不回退兜底骨架")
        self.assertNotIn("W1", body, "不再保留 W1 阶段式落笔")
        self.assertNotIn("W2", body, "不再保留 W2 阶段式落笔")

    def test_design_flow_uses_dated_req_name_format(self) -> None:
        body = read_body("design-flow")

        self.assertIn("<YYYYMMDD>-req-<基础名>", body, "三来源必须统一加日期前缀")
        self.assertIn("三来源统一套用名称格式", body, "名称格式必须对所有来源生效")
        self.assertNotIn("REQ-<YYYYMMDD>-<序号>", body, "旧自动编号格式必须移除")

    def test_design_flow_does_not_name_downstream_agents(self) -> None:
        body = read_body("design-flow")

        for name in ("dev-flow-plan", "dev-flow-code", "dev-flow-code-review", "dev-flow-bugfix"):
            with self.subTest(agent=name):
                self.assertNotIn(
                    name,
                    body,
                    "设计角色只需知道自己产出的契约，不应知道下游 agent 名称",
                )


class DevTemplateContractTests(unittest.TestCase):
    """模板侧守护：产物骨架不得引用已硬删的配置键 ``productSources``。"""

    def test_templates_have_no_product_sources(self) -> None:
        paths = sorted((SRC_DIR / "templates").glob("**/*.md"))
        self.assertTrue(paths, "模板目录必须存在 .md 模板")
        for path in paths:
            with self.subTest(template=path.name):
                content = path.read_text(encoding="utf-8")
                self.assertNotIn(
                    "productSources",
                    content,
                    path.name
                    + " 不得引用已删除的 productSources（产品依据为用户显式给出的 prd.md 路径）",
                )
                self.assertNotIn(
                    "prd:<id>",
                    content,
                    path.name + " 不得保留旧占位格式 prd:<id>（无 id 数据来源）",
                )


if __name__ == "__main__":
    unittest.main()
