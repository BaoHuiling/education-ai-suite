<!-- SPDX-FileCopyrightText: (C) 2026 Intel Corporation -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
# Fixture SC sessions

Synthetic session directories in the layout Smart Classroom writes
(`<session_id>/raw/transcription_ts.txt`, `result/topics.json`, `result/summary.md`).
The text is written for tests; it is not from a real class and contains no student data.

- `demo-math-7`: a 7th-grade math lesson on the chicken-and-rabbit problem, two topics.
- `empty-class`: a session whose transcript has no usable lines (for `input_missing`).
