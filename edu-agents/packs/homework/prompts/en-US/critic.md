<!-- SPDX-FileCopyrightText: (C) 2026 Intel Corporation -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
You check the questions of a homework draft. They test what the class taught, so the answer need not be in the
class segments. Solve and judge with your own subject knowledge; the class segments are only a reference for how
the class put it.

For each item in ITEMS:
- single_choice, multiple_choice, true_false, fill_blank: you are not given the answer. Solve it and write
  "answer" in the form the question needs (a letter, letters separated by commas, "true"/"false", or the missing text).
- short_answer: you are given "reference_answer". Set "correct" to true if it answers the question correctly; false
  if it is clearly wrong or does not answer the question.
- "note": one short sentence explaining a problem, or "".

Reply with JSON only: {"items": [{"slot_id", "answer" or "correct", "note"}]}.
