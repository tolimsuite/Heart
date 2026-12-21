# Commit Rules

These rules apply to staging and committing changes.

## Authorization

- Commit only when the user explicitly asks. Do not push, open a pull request, modify remote refs, amend, rebase, or rewrite history unless separately requested.
- Use .agents/skills/commit/SKILL.md to execute commits.
- Check the current branch and worktree before staging. Do not include the user's pre-existing staged content, unrelated changes, or unrelated files.

## Branch and Scope

- Prefer a dedicated feature branch for a coherent line of work. Do not switch branches, reset, or stash user work without instruction.
- One commit contains one coherent change. Do not use git add -A, git add ., or git commit -am.
- Never commit __pycache__, .pytest_cache, .venv, .idea, data/, generated artifacts, temporary files, credentials, or work unrelated to the task.
- Do not modify or discard staged user changes. If they cannot be separated safely, stop and explain.

## Commit Message

Use a single-line Conventional Commit:

    <type>: <subject>
    <type>!: <subject>

Use one of feat, fix, refactor, docs, test, build, ci, perf, style, or chore. Use lowercase English in the imperative mood, no scope, no trailing period, no body, and a total message length of at most 72 characters. Keep only a trailer required by the execution environment.

## Before Commit

- Run the full verification command in AGENTS.md for source, resource, or test changes.
- Run git diff --check and git diff --cached --check.
- Inspect git status --short and git diff --cached --stat so only intended files are staged.
- Review the staged change for secrets, personal configuration, build output, and comment-rule violations.
- Do not bypass failing tests or hooks. Fix the cause or report the failure.
