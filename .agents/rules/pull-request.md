# Pull Request Rules

These rules apply when drafting or creating a pull request.

## Content

- Write the pull request title and body in English. Use a single-line Conventional Commit title matching the commit rules.
- Describe what changed, the affected areas, the verification actually performed, and any deployment or migration steps.
- Report only checks that were run and passed. Keep one pull request focused on one problem.
- Use .agents/skills/review/SKILL.md for review. Do not create a pull request unless the user asks.

## Merging

- Keep main linear: merge with rebase, or squash when the branch has fixups or review noise. Never use a merge commit.
- Do not merge the base branch into a pull request branch. Rebase onto the latest main instead.
- Resolve conflicts, rerun verification, wait for required checks, then merge.
- Delete stale branches after merge. Do not repair history with force push.
