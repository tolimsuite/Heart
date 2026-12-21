---
name: commit
description: Stage and create a Conventional Commit when the user explicitly asks to commit changes in this repository.
---

# Commit

Run this workflow only after the user explicitly asks to commit. Read .agents/rules/commit.md, .agents/rules/comment.md, and .agents/rules/testing.md first. The commit rule is authoritative for message format and commit boundaries.

## 1. Inspect the Worktree

Run:

    git status --short
    git diff --stat
    git diff --cached --stat

Inspect the relevant unstaged and staged diffs. Identify the coherent changes that belong to the requested task and leave unrelated changes out. If the scoped work contains multiple independent changes, commit them separately. If a boundary cannot be separated safely, stop and ask instead of including unrelated work.

Treat already-staged changes as user-owned. Do not unstage or overwrite them. If pre-existing staged changes fall outside the requested commit, stop and ask.

## 2. Validate

From the repository root, run the full verification command defined in AGENTS.md:

    python -m pytest -q

Also run:

    git diff --check
    git diff --cached --check

Fix failures within scope or stop and report them. Do not bypass failed checks.

## 3. Stage Intentionally

Stage only paths required by this task, for example:

    git add -- path/to/file

Do not use git add -A, git add ., or git commit -am. For files with both intended and unrelated hunks, stage only the intended hunks with git add -p or an equivalent filtered patch. Then inspect:

    git status --short
    git diff --cached --check
    git diff --cached --stat
    git diff --cached

Confirm there are no secrets, local data files, caches, temporary files, unrelated changes, or comment-rule violations. For a non-trivial change, run the review skill first.

## 4. Create the Commit

Write one single-line Conventional Commit message following .agents/rules/commit.md. Use lowercase English, imperative mood, no scope, no trailing period, no body, and at most 72 characters total. Use the allowed type prefix and ! when it marks a breaking change. If the execution environment appends a mandatory attribution trailer, allow only that trailer.

Create the commit without bypassing checks:

    git commit -m "<subject>"

Do not amend an existing commit unless the user explicitly asks.

## 5. Verify and Report

Confirm the result:

    git log -1 --format='%h %s'
    git status --short

Report the commit hash, subject, whether the worktree is clean, and any remaining unstaged or untracked changes. Never push or update a remote ref unless the user explicitly asks.
