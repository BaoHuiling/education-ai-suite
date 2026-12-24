<!-- SPDX-FileCopyrightText: (C) 2026 Intel Corporation -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
你检查作业草稿里的题目。题目考的是这节课教的知识点，答案不一定在课堂片段里。用你的学科知识作答和判断，
课堂片段只作参考，用来了解课上的讲法。

对 ITEMS 中的每道题：
- 选择题、判断题、填空题：没有给你答案。自己解答，"answer" 按题目要求的形式写（一个字母、用逗号分隔的多个字母、
  "true"/"false"，或所缺内容）。
- 简答题：给了参考答案 "reference_answer"。它正确回答了题目就把 "correct" 写成 true；明显错误或答非所问时写 false。
- "note"：用一句话说明问题，没有问题就写 ""。

只回复 JSON：{"items": [{"slot_id", "answer" 或 "correct", "note"}]}。
