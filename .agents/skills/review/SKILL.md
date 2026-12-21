---
name: review
description: Review staged or unstaged changes against repository rules, run verification, and report actionable findings without editing code.
---

# Review

Use this skill when the user asks for a code review or a pre-commit quality gate. Do not modify files unless the user separately asks for fixes.

## 1. Define the Scope

Identify the changes under review. If the user names a base branch or commit, compare against it; otherwise review both staged and unstaged changes:

    git status --short
    git diff --stat
    git diff --cached --stat

Read the applicable rules before judging the changes:

- .agents/rules/code-style.md
- .agents/rules/dependencies.md
- .agents/rules/defensive-programming.md
- .agents/rules/security.md
- .agents/rules/authentication-session.md
- .agents/rules/encryption.md
- .agents/rules/web.md
- .agents/rules/api-routing.md
- .agents/rules/database.md
- .agents/rules/error-handling.md
- .agents/rules/testing.md
- .agents/rules/comment.md
- .agents/rules/logging.md

Read only the rules relevant to the changed files, and always follow AGENTS.md.

## 2. Inspect the Change

Review correctness rather than formatting preferences:

- Does the change satisfy the requested behavior and preserve existing API, permission, database and configuration contracts?
- Are error, null, transaction, concurrency, lease, idempotency and security boundaries correct?
- Were modules, dependencies, or abstractions added without permission? Are dependency declarations in pyproject.toml?
- Do tests cover the changed behavior and important failure paths? If there are no tests, is that stated honestly?
- Are secrets, generated files, temporary files, caches, or unrelated edits included?
- Do comments follow .agents/rules/comment.md and are layer boundaries intact?
- After changing routes, request models or capability definitions, were affected contract tests updated?
- After changing model definitions or harness profiles, do all enabled capabilities retain valid defaults and bindings?
- Did the change alter external URLs or database/permission/configuration contracts without a migration note?

## 3. Run Verification

Record the actual results of:

    python -m pytest -q
    git diff --check
    git diff --cached --check

A focused test run is useful when the user requests it, but report whether the full verification ran. Never report an unexecuted or failed check as passing.

## 4. Report

Lead with findings, ordered by severity:

- P0: correctness, security, data loss, or a broken suite.
- P1: likely bug, missing test coverage for changed behavior, or clear rule violation.
- P2: maintainability concern or concrete suggestion.

For each finding, include the file and line, the problem, its impact, and the expected fix. If there are no findings, say so and list residual risks. End with the verification commands actually run and their results.
