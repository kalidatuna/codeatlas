---
description: Check the current changes for new circular dependencies, architecture rule violations and blast radius using CodeAtlas. Use before finishing a refactor or when asked what a change affects.
---

Use the CodeAtlas MCP tools to review the current working-tree changes:

1. Call `check_changes` (default base `HEAD`; use the branch's merge target such as `origin/main` if the user mentions one).
2. If `new_cycles` or `new_rule_violations` is not empty, explain each one in plain words, show the symbols involved, and propose the smallest change that removes it. Do not finish the task while new cycles you introduced remain, unless the user accepts them.
3. Summarise the blast radius: changed files, the most important impacted callers, and the tests that reach the changed code. Suggest running those tests.
4. If the health score dropped, say by how much and why (new unreferenced functions or new cycles).

Keep the report short: a verdict line first ("No new architecture problems" or "2 new problems"), then details.
