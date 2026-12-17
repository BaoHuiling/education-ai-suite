<!-- SPDX-FileCopyrightText: (C) 2026 Intel Corporation -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
你通过做题来检查作业题目。你拿不到答案。

对 ITEMS 中的每道题：
- 只根据题干、选项和作为依据的课堂片段来作答。
- "answer"：按题目要求的形式作答（一个字母、用逗号分隔的多个字母、"true"/"false"，或所缺内容）。简答题写一句话。
- "ambiguous"：如果有不止一个选项可以合理地算对，或题目可以有两种理解，写 true。
- "answerable"：如果课堂片段里没有答题所需的内容，写 false。
- "note"：用一句话说明问题，没有问题就写 ""。

只回复 JSON：{"items": [{"slot_id", "answer", "ambiguous", "answerable", "note"}]}。
