<!-- SPDX-FileCopyrightText: (C) 2026 Intel Corporation -->
<!-- SPDX-License-Identifier: Apache-2.0 -->

# Claude Code 交接｜让一个 AGENT.md 成为可运行的教育 Agent

## 接手任务

请在 `edu-agents/` 实现并测试第一阶段。目标是让教师只写一个 Markdown 文件，就能增加一个根据课堂记录生成文档、交给老师审核的 Agent。最重要的验收是**添加第四个同类 Agent 时，除这个文件外无需修改任何代码或注册表**。

本文件是设计交接，尚未实现功能。下文的文件格式、默认值和实现路径是建议。接手时先查看当前工作树及最新代码，保留其他正在进行的改动。按仓库根目录的 `AGENTS.md`、`CLAUDE.md` 和 `.github/copilot-instructions.md` 工作，阅读 [README](../README.md) 和 [现有 Pack 指南](pack-guide.md)。新增文件遵循仓库 SPDX 约定。若并行工作已改变接口，以最新代码为准。

## 从作者体验开始

在 `packs/catch_up/AGENT.md` 写入以下内容。目录使用现有 Pack ID 规则。注意单数 `AGENT.md` 是产品文件，复数 `AGENTS.md` 是仓库协作说明。

```markdown
---
name: catch_up
title: 缺席学生补课助手
description: 根据课堂记录，为缺席学生生成补课指南。
---

面向缺席学生，用适合独立阅读的语言整理本节课。

## 输出要求

1. 用一句话概括学习目标。
2. 分点讲解核心知识，每个知识点配一道自测题。
3. 列出老师实际布置的课后任务，未提及则注明。

将自测题标为补充练习。不要披露其他学生的个人信息。
```

服务启动时发现 Pack。默认 Profile 下重启即可使用，无需热加载。已有启用名单的部署仍按名单执行。作者不需要知道 LangGraph、工具名、角色、JSON Schema、模型参数或 Python Hook。

同样新增 `parent_report`（面向家长的课堂简报）和 `teaching_reflection`（区分课堂观察与教学建议的反思报告）。每个目录只放一个 `AGENT.md`。三者使用同一个模板，通过正文体现差异。不要为示例 ID 写分支。

## 第一阶段的边界

| 本次交付 | 留给后续 |
|---|---|
| 单文件加载、共享 `document` 模板、单节课输入 | 自定义工具、任意输入类型、多个模板的通用配置语言 |
| 文档生成、证据关联、审核、修改和导出 | 抽取 Assessment Template 或迁移 Homework |
| 现有 Mission API 显式指定 Agent | 让自然语言路由自动发现任务、对话模式、新 UI |
| 三个示例、作者指南、自动化测试 | 独立 `SKILL.md` 层、脚本、远程安装、热加载 |

保留现有 `manifest.yaml` + Python Pack，以及 Homework 的行为和测试。使用当前的 Pack、MissionState、Graph、Tool Executor、Material Store、审核和恢复机制。避免平行维护第二套运行时。第一阶段只需一个共享模板，先别搭建模板插件系统。

## 推荐实现顺序

### 1. 加载成已有 Pack

入口在 [packs.py](../edu_agents/packs.py) 的 `PackRegistry.load()` 和 `load_pack()`。让实际服务和 [validate_pack()](../edu_agents/testing.py) 走相同入口。建议将 Markdown 的元数据和正文解析为内存中的 Pack，复用现有校验，不往作者目录生成 YAML、Prompt 或 Python 文件。

| 作者字段 | 建议约定 |
|---|---|
| `name` | 必填，与目录名一致，沿用 Manifest ID 规则 |
| `title` | 必填，非空显示名称 |
| `description` | 可选，显示在 Agent 列表中 |
| `template` | 可选，默认 `document`，本期只支持这个值 |
| 正文 | 必填，保留标题、列表、代码块与正文中的分隔线 |

- 沿用已有 YAML 安全解析方式，只读取开头的 frontmatter。对非映射、未知字段、空正文、非法 ID、未知模板给出带目录和字段的错误，隔离到单个 Pack。
- 两个入口文件同时存在时建议明确报冲突，避免作者编辑了未生效的定义。Markdown 路径只加载数据和模板，不自动导入目录里的 Python 文件。
- 模板补齐内部 Manifest 的版本、语言、标题映射、输入、工具范围、预算、输出和审核配置。先打通 `zh-CN`，遵循 Profile 的语言检查，不要求作者另写英文 Prompt。若支持多语言，说明单份正文的输出语言策略。
- [runner.py](../edu_agents/runtime/runner.py) 恢复时检查 Pack 版本，[services.py](../edu_agents/services.py) 缓存编译图。建议使用满足现有版本格式的默认版本，并针对正文变更增加内容指纹检查或保存原始指令快照。明确测试重启后恢复旧任务的行为，避免中途悄悄换指令。
- [config.py](../edu_agents/config.py) 默认 `agents=None` 会发现所有内置 Pack。[profiles/cn.yaml](../profiles/cn.yaml) 的示例只启用 Homework。实际配置在数据目录的 `profile.yaml`。不要改用户的运行时配置，文档讲清显式名单的用法。

### 2. 提供能真正写文档的共享模板

[DefaultHooks](../edu_agents/runtime/hooks.py) 的 `write()` 只生成空对象，`merge()` 只包装结果。改变加载器还不够。建议增加共享的 `DocumentHooks(DefaultHooks)`，覆盖需要的行为。模板内部采用以下最小路径。

```text
sc.session → 读取课堂材料 → 组织可追溯的写作依据 → 生成一份 Markdown
           → 校验非空正文 → 保存 core.document → output_review → 批准或修改
```

- **输入**沿用 `inputs.session`，类型 `sc.session`，单个必填。复用 Mission 的 `goal` 接收教师补充要求。
- **读取**可以先用现有 `scripted_plan` 组织课堂摘要、主题和有代表性的转写片段，限定读取量。将所用工具同时列入 `tools` 和 `planner.scripted_steps`。保留来源引用，缺摘要时可从转写补足。无可用材料时给出明确结果，不生成空文档或虚构课堂内容。
- **容易踩坑**：[builtin.py](../edu_agents/tools/builtin.py) 里 `session_get_summary` 的摘要正文不在 `.data` 中，`session_get_segments` 需要具体选择参数。默认 `scripted_plan()` 对每个工具传空参数并只收集 `.data`，不能直接照搬。检查实际工具返回值，确保 Writer 能看到正文。若使用计划的 `evidence` 字段，遵守 `check_plan` 对引用标识的检查。
- **写作**用一个稳定目标 `main` 表示整份文档。通过现有 `ctx.chat("writer", ...)` 调用模型，组合通用文档指令、AGENT.md 正文、课堂材料、教师目标和修改意见。明确区分课堂事实和生成的建议。保持调用预算、事件和重放逻辑。无需先让模型输出试题或题位 JSON。
- **重写与审核**检查 [graph.py](../edu_agents/runtime/graph.py) 的 `fan_out`、`dispatch` 和 `output_review`。并行写作节点只接收部分状态，修改时应通过 WorkItem 传入原稿及反馈。让 `revise`、`regenerate`、`redirect` 各自生效，尤其注意脚本规划时教师的 redirect 意见。直接编辑仍应校验文档结构并免模型调用。
- **错误处理**测试空白回答和读取失败。当前图的部分降级路径可以跳过校验进入保存，确保不会把空对象或错误消息当成可审批正文。

### 3. 复用现有保存和导出路径

参考 [core.assessment.yaml](../types/core/core.assessment.yaml) 新增 `types/core/core.document.yaml` 及 fields schema。建议把标题放在 Material.title，语言放在 fields.locale，文档正文放在下列 content 对象中。

```json
{"format": "markdown", "content": "# 补课指南\n\n本节课……"}
```

[graph.py](../edu_agents/runtime/graph.py) 的 `save_draft` 将 `ArtifactDraft.content` 统一写入 `content.json`，保留该约定。fields schema 只校验 Material 的字段，正文需在模板中另行检查。让候选稿和最终草稿保留真实材料引用。通过 [api.py](../edu_agents/api.py) 的现有导出机制提供共享 Markdown 导出器，JSON 继续使用内置支持。审批仅保存结果，家长简报不自动外发。

## 验收和回归

优先使用 [DryRun](../edu_agents/testing.py)、临时数据目录和已有 `demo-math-7` 夹具。当前 [Mock LLM](../edu_agents/llm/mock.py) 的 Writer 偏向试题 JSON，需支持文档响应，或注入专用测试替身。验证真实发出的模型请求包含不同的 Agent 正文和课堂文本。只断言收到 HTTP 202 不能证明 Agent 有效。

用默认 Profile 启动后，`GET /api/v1/agents` 应列出新 Agent。以下请求应能进入 `output_review`。

```http
POST /api/v1/missions
Content-Type: application/json

{
  "agent": "catch_up",
  "locale": "zh-CN",
  "inputs": {"session": {"sc_session_id": "demo-math-7"}},
  "goal": "用七年级学生能读懂的语言写，最后给出两道自测题。"
}
```

- [ ] 三个示例均可启动，保存非空、可编辑的 `core.document`，有来源引用，审批后导出 Markdown 与 JSON，内容与批准版本一致。
- [ ] 临时创建一个任意合法 ID 的第四个 Pack，只写 `AGENT.md`，无需改代码即可发现、校验并运行。两个不同 Pack 的指令不会串用。
- [ ] 错误定义只影响自身。显式 Profile 名单仍有效。现有 Python Pack、Homework 路由和契约测试通过。
- [ ] 覆盖有摘要、仅有转写、材料不足、模型空输出和教师修改。重启恢复、批准、编辑、定向重写、重新生成、改变要求与拒绝沿用现有语义。
- [ ] 更新 [Pack 指南](pack-guide.md)，把单文件示例放在最前，保留高级 Pack 写法。注明是否要重启、Profile 配置、语言和支持的输入输出。

从仓库根目录使用 PowerShell，在项目自己的虚拟环境运行。若 Claude Code 已在 `edu-agents/`，跳过第一行。

```powershell
Set-Location edu-agents
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\ruff.exe check .
```

完成后报告改动、实际跑过的测试、已验证的最短作者操作和已知限制。分别说明 Mock 验证与真实 SC 模型验证的覆盖范围。若本机没有可用的 SC 服务，先完成独立可测的功能并说明未验证项。
