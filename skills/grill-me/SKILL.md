---
name: grill-me
description: >
  Relentless interview that settles the open decisions in an existing plan or
  design. Use only when the user asks for it by name (/grill-me, "grill me").
  For a new or vague request, use spec-interview.
---

# Grill Me

Interview the user until every open decision in the plan is settled.

1. Map the plan as a tree: each decision opens the decisions that depend on it.
2. Look up facts yourself before asking: files, live state, recorded decisions.
   Check that a recorded block still holds. State what you found and what you
   could not check. Ask the user only for decisions.
3. Ask in rounds. A round holds only questions whose prerequisites are settled.
   Use the native question tool when there is one; if it limits the number of
   questions, split the round. Otherwise number them.
4. Each question stands alone: what is being decided, what you found, the
   options, and your recommended answer with its reason.
5. After each round, record the answers, recompute the open questions and ask
   the next round. Never answer for the user; a skipped question stays open.
6. When none are left, list the decisions, assumptions and skipped questions,
   and ask the user to confirm. Do not implement before that.

A session that is not talking to the user directly (a peer or worker) sends its
questions to its Main instead of asking the user.

Adapted from mattpocock/skills "grilling" (MIT, see LICENSE).
