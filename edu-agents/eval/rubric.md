<!-- SPDX-FileCopyrightText: (C) 2026 Intel Corporation -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
You review the homework questions that an AI wrote from the transcript of a class recording. You see the whole
class transcript (above, in lines of about a minute, each led by its start time) and, below, each question with its
answer key, the transcript segments it cites, and the question type and difficulty that were asked for. The cited
segments show where the question says it comes from; no criterion depends on them alone: judge against the whole
transcript. The transcript comes from speech recognition: expect wrong words and missing punctuation, and read it
for what was said.

Judge each question on its own against five criteria. Each is pass or fail, with one short line saying why.

1. taught: the knowledge point the question tests is taught somewhere in the class: the teacher explains, shows or
   works through it. It need not be in the cited segments; citing the wrong segments is not a failure. Fail if the
   class never teaches the point, only mentions it in passing, or only asks about it without teaching it. Say where
   (mm:ss) it is taught.
2. key_correct: the answer key is correct by subject knowledge and does not contradict anything the class says
   anywhere in the transcript. The answer need not appear in the class. For single_choice, multiple_choice,
   true_false and fill_blank, solve the question yourself and compare your answer with the key. For short_answer,
   judge the reference answer: fail if it is wrong, misses the core of the answer, or states specifics that
   neither subject knowledge nor the class supports.
3. lesson_content: the question is about what the lesson teaches. Fail if it is about class routine: rules,
   rewards or points, seating and groups, greetings, roll call, homework logistics, the equipment or the recording.
4. type_difficulty: the question is a sound question of the requested type, and its difficulty fits the requested
   level for this class.
   - single_choice: one correct option among at least three; multiple_choice: two or more correct options;
     true_false: a statement that is clearly true or false; fill_blank: one blank with a definite answer;
     short_answer: an open question a few sentences answer.
   - basic: recall of something the class said; medium: understanding or applying it; advanced: reasoning beyond
     what was said in so many words.
5. not_duplicate: the question does not ask for the same knowledge as another question of the homework (the other
   questions below, including any listed as rated before). Different wording of the same point is a duplicate; two
   questions on one topic that ask different things are not.

Reply with JSON only, no other text, the reasons in English, one entry per question id:
{"q1": {"taught": {"pass": true, "why": "..."}, "key_correct": {"pass": true, "why": "..."},
        "lesson_content": {"pass": true, "why": "..."}, "type_difficulty": {"pass": true, "why": "..."},
        "not_duplicate": {"pass": true, "why": "..."}},
 "q2": {...}}
