# Pull request

## Summary

Describe the outcome and the reason for the change.

## Contract and risk

- Affected components and trust boundaries:
- Behavior intentionally changed:
- Behavior explicitly preserved:
- Compatibility or recovery implications:

## Validation

Commands and qualifications actually executed:

```text

```

Checks not run, with the reason:

- List each applicable check you skipped and explain why. If you ran them all, say so.

## External mutation authority

Authority granted by the task:

- Identify the applicable standing delegation, narrower delivery limit, or explicit release or administration request.

External mutations actually performed (pushes, merges, tags, releases,
publications, workflow dispatches, repository settings, or secrets):

- List each external action you took, including any branch push. If you took none, say so.

## Repository coherence

- [ ] Source versions are coherent. Ordinary pushes need no bump. Published-asset references still point to the latest verified immutable release.
- [ ] The diff contains no unrelated changes.
- [ ] Focused regression coverage matches the changed contract.
- [ ] `./tests/run-all.sh --full --jobs 4` passed, or the limitation is stated above.
- [ ] Shell changes satisfy `SHELL_STYLE.md` and the canonical inventories.
- [ ] User-facing English and French documentation remain aligned, when applicable.
- [ ] Tracked-file additions, removals, moves, and role changes are reflected in `REPOSITORY_FILES.md`.
- [ ] Workflow permissions, action pins, checkout credentials, and trust boundaries remain valid, when applicable.
- [ ] No external mutation exceeded the delegated scope. Actual mutations are recorded above.
