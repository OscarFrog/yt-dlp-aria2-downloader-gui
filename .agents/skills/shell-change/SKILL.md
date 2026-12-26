---
name: shell-change
description: Modify or review Bash code and shell-bearing workflow blocks in this repository while following its shell inventory, formatting, and validation contracts.
---

# Shell change

Use this skill for a change that creates, modifies, refactors, formats, or
reviews shell code in this repository.

Fedora 45 x86_64 is the only officially supported platform. Verify the userspace, machine and RPM architecture before application validation and preserve authenticated RPM installation and upgrade coverage.

## Route the work

1. Read the root `AGENTS.md` and `SHELL_STYLE.md` in full.
2. Read the relevant component flow in `ARCHITECTURE.md` and the applicable
   validation section in `TESTING.md`.
3. Inspect the implementation, its callers, focused regression tests, and the
   canonical arrays in `tests/lib/project-files.sh` before editing.

Treat `SHELL_STYLE.md` as the source of truth. Do not reproduce its rules here,
infer a competing style from nearby code, or run an unrelated formatting sweep.

If a shell path is added, removed, moved, or renamed, update both the canonical
source inventory and `REPOSITORY_FILES.md`. Preserve the exact project header
and any documented narrow exception.

## Validate

Run the narrowest relevant regression and `./scripts/check-shell-format.sh`.
Apply [Validation discipline](../../../AGENTS.md#validation-discipline)
for the shared FULL decision, including any maintainer limit on local scope.
Run `git diff --check` and inspect staged and unstaged changes.

Run any additional component-specific qualification required by `TESTING.md`.
Report checks that could not run instead of implying success.
