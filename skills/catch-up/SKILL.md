---
name: catch-up
description: Use when the user says "catch up" or "catch me up" in a thread, or asks where an existing thread stands after time away.
---

# Catch up

Bring the user back into this thread in a 15-second read. Work outside the
thread may have moved since its last reply, so check that too.

This is read-only. Never settle or archive the thread, close, merge or rebase
PRs, cancel scheduled tasks or stop processes; unwatch a PR only once it has
merged or closed. If one of those looks right, put it under **Needs you**.

1. From the thread: why it exists, what was decided, what it last did or
   promised, and when it last replied.
2. What changed elsewhere since then, only where it touches this work:
   - the repo: fetch, then commits on the default branch that touch this work,
     and this thread's PRs (merged or closed, conflicts, CI, reviews);
   - other threads in the same project updated since then (`t3_thread_list`
     with its `projectId`; read only those that touch this work), and any
     claims file such as `coordination.md`;
   - this thread's scheduled tasks and automations: when they last ran and
     what they found;
   - for errands and other non-code work, the email or chat the thread was
     waiting on, when it answers an open question.
3. Reply in plain words, with no commit logs or diff play-by-play:
   - **What this is:** one sentence.
   - **Where it's at:** the current state with PR links, and what changed
     elsewhere that matters.
   - **Still needed?** Only when something elsewhere made part of it moot:
     what and why.
   - Then **Next** and **Needs you** as in "Orchestrator replies", with your
     recommendation first.

Outside T3, skip the other-thread and scheduled-task checks.
