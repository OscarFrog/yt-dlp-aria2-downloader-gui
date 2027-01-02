# Testing

This document describes the repeatable validation procedure for the current
project. It is intentionally independent of a particular release date.

## Contents

- [Codex session setup and task routing](#codex-session-setup-and-task-routing)
- [Call contract review](#call-contract-review)
- [Python changes](#python-changes)
- [Workflow syntax qualification](#workflow-syntax-qualification)
- [Environment diagnosis](#environment-diagnosis)
- [Complete local test suite](#complete-local-test-suite)
- [Fast feedback, timing and concurrency](#fast-feedback-timing-and-concurrency)
- [Version coherence and release preparation](#version-coherence-and-release-preparation)
- [Shell formatting](#shell-formatting)
- [Bash syntax](#bash-syntax)
- [ShellCheck](#shellcheck)
- [Covered behavior](#covered-behavior)
- [GitHub Actions](#github-actions)
- [Controlled real Zenity qualification](#controlled-real-zenity-qualification)
- [Shared-destination and process qualification](#shared-destination-and-process-qualification)
- [Release maintainer preflight](#release-maintainer-preflight)
- [Post-release evidence qualification](#post-release-evidence-qualification)
- [Real-world checks on Fedora 45](#real-world-checks-on-fedora-45)
- [Locale-stabilized probes](#locale-stabilized-probes)
- [Stress validation](#stress-validation)
- [Network destination qualification](#network-destination-regression-and-opt-in-cifs-qualification)

## Codex session setup and task routing

Open this repository itself as the Codex project, or start the CLI with
`codex --cd /absolute/path/to/yt-dlp-aria2-downloader-gui`. Starting from a parent
directory does not automatically discover a child repository's instructions,
skills or trusted rules. A later shell `cd` is not proof of loading them.
For a fresh session, confirm the checkout with `./scripts/git-inspect.sh summary`
and inspect `status` before editing. Preserve existing changes.

`AGENTS.md` supplies persistent repository guidance; the full documents it
links are read on demand. Codex discovers global guidance first, then the
project-to-working-directory chain, preferring `AGENTS.override.md` over
`AGENTS.md` in each directory. The default combined budget is 32 KiB.
Project `.codex/rules` requires a trusted, active project configuration layer.
Codex discovers `.agents/skills` upward from the startup directory.
Since CLI 0.176.0, the default initial list contains names and paths.
[Descriptions can be omitted](https://learn.chatgpt.com/docs/build-skills#skill-descriptions-in-codex-cli)
even when a skill is available. Use the change-type table in `AGENTS.md`
to choose the relevant skill and read its `SKILL.md` on demand. See the official
[instruction discovery](https://learn.chatgpt.com/docs/agent-configuration/agents-md),
[rules](https://learn.chatgpt.com/docs/agent-configuration/rules) and
[skills](https://learn.chatgpt.com/docs/build-skills) documentation.

The three repository skills are `shell-change`, `packaging-release` and
`workflow-supply-chain`. Check their presence in the session's skill list; if
absent, read the paths routed by `AGENTS.md` and correct the next session's
startup directory. Static skill checks validate their file structure, not the
active Codex runtime. Likewise, `codex execpolicy check --rules FILE -- ARGV...`
tests a supplied policy without executing ARGV; it does not prove automatic
loading. Static validation parses the repository's literal `prefix_rule` subset
without executing it, including when the Codex CLI is absent; the optional CLI
check additionally validates actual Codex matching semantics. Include active
global rules when auditing combined decisions. For delegated maintainer work,
set `approval_policy = "on-request"` and `approvals_reviewer = "auto_review"`
in the dedicated Codex profile. Keep its existing sandbox, network policy and
test-process credential exclusions. A `prompt` sends the specific action to
the configured reviewer. A denial remains binding. Never dump configuration,
historical rules or session logs without redaction. [Codex Auto-review](https://learn.chatgpt.com/docs/sandboxing/auto-review)

After a change of client, machine, project root or instructions, verify
discovery in a fresh session. Where supported, run `codex debug prompt-input`
locally and check the complete guidance and skill entries in memory. Compare
with a parent-directory launch. Do not retain or transmit the rendered prompt.
Check expected review and refusal cases with `codex execpolicy check`, then
confirm actual sandbox and reviewer settings separately. Inspect the active
pre-push hook on each checkout. Never extend trust to repair discovery.
In Claude Code, check `/context all` and the
[loaded instructions](https://code.claude.com/docs/en/memory) for `CLAUDE.md`
and its `AGENTS.md` import when supported. A desktop chat or file attachment
alone does not demonstrate agent startup. If project skills are absent, open
the relevant `.agents/skills/<name>/SKILL.md` by the path in `AGENTS.md`.

Choose focused tests from this table; `tests/run-all.sh --list` and
`tests/mock-integration.sh --list-groups` are the authoritative accepted names.
Paths in the first two columns are entry points: follow their actual callers
and imports when the change crosses a boundary.

| Task | Start with | Focused validation |
| --- | --- | --- |
| Engine, formats or transports | `ARCHITECTURE.md` engine/transport sections; `src/download-video.sh`, `src/private-aria2-plan.py` | `./tests/mock-integration.sh --group engine`; private aria2 plan and auth-header suites |
| Network destination or private state | Same engine/helper boundary; network section below | `./tests/mock-integration.sh --group engine-network`; `./tests/private-aria2-plan-integration.sh`; opt-in real-tools/network qualification |
| GUI, progress or cancellation | GUI/progress sections; `src/download-video-gui.sh`, `src/progress-monitor.sh` | `./tests/mock-integration.sh --group gui`; progress-monitor suite; `--group signals` when supervision changes |
| Autonomous real Zenity protocol | Controlled real Zenity section below; `tests/zenity-autonomous-qualification.py`, `tests/zenity-x11-events.py` | `python3 -B tests/zenity-autonomous-integration.py`; complete graphical qualification separately |
| Managed runtimes | Managed-runtimes section; `src/runtime-manager.sh` | Runtime-manager and runtime-manager-hardening suites; mocks `--group runtime` |
| Launcher/install/cleanup | Entrypoints/packaging sections; `src/install-gui.sh`, `src/private-launcher-manager.py`, `packaging/` | Installer and package-user-cleanup suites; lifecycle/upgrade qualification as applicable |
| Versioning/contributor guards | Version section below; `scripts/check-push-version.py`, `.githooks/pre-push` | `python3 -B scripts/check-push-version.py coherence`; `python3 -B tests/push-version-integration.py` |
| Workflows, packages or release | CI/release trust zones; matching skill and full affected workflow | `./scripts/check-workflows.sh` for workflows; `./test-static.sh`; applicable packaging or release qualification below |
| Documentation or inventories | Both READMEs, relevant source of truth, `REPOSITORY_FILES.md` | `./test-static.sh`; inspect links in installed documentation as well as GitHub |

Run cheap coherence, syntax and formatting checks before focused integration.
Use `--fast --jobs 4` for broader development feedback. When full validation
is required, run `--full --jobs 4` after diagnosing failures. Both profiles
include the same static checks. Running fast immediately before full adds
no environment qualification. Reuse a successful doctor diagnosis while its environment stays
unchanged. A sandbox-denied loopback bind requires an authorized environment
change, not repeated identical test runs. External GitHub reads still need
their own authorized network access; a hermetic full pass does not check live
release-tag availability.

Follow [Validation discipline](AGENTS.md#validation-discipline) for the
local FULL decision throughout this guide. A maintainer limit on local
checks does not qualify a full audit, an external environment or a release.
When required, schedule one native FULL run for the frozen candidate.
A suite or mock group that passed in FULL can use that result for its
individual qualification.
Match the commit, tree, environment, tool versions and requested selection.
Link the canonical suite ID to its start, completion, exit status and log.
Keep individual skips visible. If FULL stops early, retain the successful
groups and record which groups failed, were interrupted or never started.
Apply the same rule to checks shared with FAST. Run a separate selection when
its parameters or environment differ, or when it answers a specific diagnostic
question.

When a candidate changes, compare its diff with each affected check's inputs,
including callers, fixtures, runner selection, tools and environment. For
reused evidence, retain the original commit, tree and run ID or local log,
and record why it still applies. List checks executed on the new candidate
separately. Run any required check whose evidence cannot carry forward.
Keep all scenarios supporting a complete graphical verdict in one campaign.

A task prompt only needs the problem, current/expected behavior, observable
acceptance criteria, task-specific constraints and any limit on the standing
delivery authority in `AGENTS.md`.

```text
Problem: ...
Current behavior / reproduction: ...
Expected result and acceptance criteria: ...
Task-specific constraints: ... (or none)
Delivery: standing delegation, or a narrower limit such as local-only or stop at PR.
```

### Incremental review and handoff

For a review, keep one private checkpoint per objective outside the worktree.
Use the existing register, not a second list of calls. On another machine,
transfer the required records privately and verify their identities again.

| Field | Record or link |
| --- | --- |
| Scope | Objective, acceptance criteria, delivery limit, branch, full commit and tree, local edits |
| Work | Implementer, independent reviewer, completed and active groups, dependencies, pending IDs and next action for each owner |
| Decisions | Assumptions, open risks, defects, disputed claims, counterexamples and their resolution |
| Evidence | Trusted receipts, first failure, environment, commands, actual results, skips and missing proof |

Before resuming, compare both checkouts with the checkpoint. Reconcile edits
without overwriting work. Send only the changed scope, source identity,
evidence references and specific questions. Keep proposed, delivered,
acknowledged and independently verified results distinct. For a disagreement,
record both hypotheses and run the smallest discriminating case. Each batch
has one writer per file and one collector per expensive check. Use a separate
checkout for incompatible candidates. Keep functional fixes, refactoring
and performance experiments independently reviewable.

1. **Select.** [Query the register](#query-a-local-contract-register) once for
   affected files. For Bash, Python and Rust contract changes,
   [scan changed files and relevant callers](#incremental-source-review).
   On a fresh checkout scan before ranking. For all direct sources verify
   [the selection](#resume-a-full-source-selection) first. Carry the exact
   argument array, source and collector identities, per-function dependencies
   and open boundaries. For the same selection across branches supply the
   previous detailed scan and independently recorded digest. If unavailable
   or a parser is missing, record the affected sites and review them directly.
2. **Compare.** Start a refresh with [one comparison](#compare-detailed-scans)
   of verified receipts. Combine `--expect-changed` for known paths,
   `--pair-sources`, directory counts and [recorded dependencies](#check-recorded-declaration-dependencies).
   Check both sides, declaration ranges, possible importers and the builder's
   site lookups even when counts agree. Reuse a digest only for immutable
   bytes in this pass. Reopen and rehash at the next boundary.
3. **Locate.** For repeated queries use the [private index](#look-up-functions-and-calls).
   Batch names, caller IDs and note IDs. For frequent Bash calls separate
   guards and status consumers with `lookup --bash-groups`.
   [Reconcile IDs](#reconcile-indexed-ids) in one batch against the original
   scan and supplied ledgers by label, role and multiplicity. Check homonyms,
   dynamic calls, exits, unowned records and embedded code separately. An empty
   hit cannot exclude a caller or an entry point. For an absent or stale index
   use complete records, note the gap and rebuild before relying on the index.
4. **Prioritize and review.** Start with [queue counts](#prioritize-pending-call-sites),
   then fetch selected IDs. In bounded batches prioritize shared functions
   with many open callers and failures affecting test verdicts. Break ties by
   branch complexity and ownership of processes, streams or sensitive data.
   Use [Radon](#python-complexity) when available. Keep unmeasured units and
   auxiliary records visible. Scores grant no credit. Resolve each spelling.
   [Group equivalent calls](#group-equivalent-calls) by contract and path,
   linking common proof to each site's operands, result handling and exceptions.
   Recheck callers, inputs, dependencies and error paths before reuse.
5. **Account.** Use `site_partition` against an independent selection and
   [`site_progress`](#report-call-progress) at every update. Reconcile changed
   scopes by ID, including every caller of renamed functions and every outgoing
   call in changed bodies. Include embedded owners and top-level calls in
   per-function exports. Check each row's IDs and both source totals.
   Keep body review, target, binding, behavior, priority, continuity, closure
   and observed execution distinct. Keep unresolved mappings open.

Use [one verification pass](#one-verification-pass-per-evidence-set) for FULL
reports, declarations and Bash calls. Pair named declarations only under
matched lexical owners. Never reassign ambiguous names or reused coordinates.
Match owners, operands and local guards even for equal-width edits. Use
[measured concurrency](#fast-feedback-timing-and-concurrency) and `plan_checks`
only for independent checks with comparable timings. Serialize shared fixtures,
leave capacity for observers and signals and prefer bounded readiness checks
to sleeps. Measure repeated I/O, conversions and external calls before changes.
Preserve and compare failure paths, locale boundaries, privacy, cancellation
and cleanup as well as speed.

### Root cause and recovery

Apply the [failure rule](AGENTS.md#continuous-improvement-on-every-task)
at the first unexpected result, including missing output or an observation
failure with exit status zero. An expected negative control must reach its
injection and match its intended cause, status and effects.

1. **Preserve the first observation.** Keep a private record of the candidate,
   operation and safe arguments, tool versions, execution context, expected
   outcome, actual status and diagnostic, side effects and cleanup. Redact
   secrets. Link subsequent observations to the same incident.
2. **Isolate the cause.** Read the narrowest relevant logs and compare with
   the last verified context. Check the invocation, syntax, resolved tools,
   dependencies, configuration, permissions, authentication, resources,
   transport, service response and observer as relevant. Separate confirmed
   causes from hypotheses. Check remote state before repeating an ambiguous
   write. If the intended effect already occurred, verify it without resending
   the request. Reproduce destructive faults only with an authorized, isolated
   fixture and retain the limits of that evidence.
3. **Repair and prevent.** Correct the owning procedure, configuration or
   code. Prefer a reusable fix and the cheapest discriminating check. Guard
   against recurrence at the existing entry point when appropriate. Keep
   the trigger, fix and verification in the owning guide or tool tests.
   Link the incident to its responsible component and owner.
4. **Verify before resuming.** Replay the original failing case in the same
   context when safe and authorized. Verify the intended effect and cleanup,
   and that a faulty case is still rejected. Record the evidence and remaining
   limits. Reopen dependent claims affected by the fault. Each retry needs
   a relevant change. A diagnostic question can justify a distinct observation.
   Never repeat a denied request without a change in authorization.

For nested qualifications, keep the launcher's exit, the pilot's exit and
the individual task results separate. Keep the initial checkout identity
separate from each task status. Require a fresh final verdict bound to the
candidate, tool and source identities after all expected tasks, cleanup and
the final checkout check. Verify it against the actual task records. A
missing or inconsistent verdict blocks publication even when all tasks or
the launcher returned zero. Exercise both an unchanged checkout and a
failing postcondition when changing this gate.

For example, distinguish a missing pip module, a read-only cache and a proxy
denial in a dependency audit. Verify the isolated tool dependencies and
private writable cache locally. Keep a denied advisory query open until
approved access changes. An offline collection check covers only collection.
For recurring work, look up the prior incident by operation, cause and
environment before attempting another request.

### Compact GitHub monitoring

Use the approved maintenance context for live GitHub access. Keep it separate
from project tests. Choose one monitor per repository, PR and head SHA. Read
only the fields needed for each decision. During a run, select the exact SHA,
retain run ID, event, attempt, status and conclusion, and report changes only.
Use completion notifications or space polls according to observed duration.
Fetch the first failed step and its relevant log excerpt before downloading
large artifacts. Keep raw evidence privately once per attempt. A failed
request, an incomplete page or an empty result leaves the decision open.
Compare [complete snapshots](#verify-review-improvements) by repository,
head, workflow path, event, run ID, attempt, status and conclusion. Retain
old attempts when a run disappears or restarts.

Collect all applicable events. A pull-request-only filter can omit dynamic
CodeQL runs. At completion check pagination, required names, latest attempts,
the exact job groups, allowed skips and source identities. Refresh the live
head, base and test merge with its parents and tree. Never cache authorization,
protections or push admission across a publication boundary. Revalidate each
on the actual checkout and destination. Before an authorized PR update,
read the head and existing text, preserve unrelated edits, skip identical
updates and verify the resulting text and head. Check the outcome of an
ambiguous write before considering a retry.

### Verifying a delegated squash merge

Inspect the final diff and all review threads on the canonical PR. Paginate
the threads and check the review decision and merge state. Query the effective
rules for `main` and compare their nine required context names with
`gh pr checks <PR> --required`. GitHub can report success for the visible
subset while a dependent job is still waiting to be created. Require the
complete set, the CodeQL gate and analyses, and the latest required complementary
workflow attempts. Apply the job inventories and conditional skips in
**Content qualification and promotion**. Check the source-identity jobs against
the virtual merge SHA and read its tree and both parents from GitHub.

Re-read the live base, head and virtual merge before the exact-HEAD squash
specified in `AGENTS.md`. Repository auto-merge availability does not satisfy
these gates. Retain the source branch and verify its SHA after the merge.
Check the squash commit on `main` and the successful source-identity job of
`promotion.yml` for that exact commit.

## Call contract review

Apply this procedure to both sides of a changed call, including indirect calls
and behavior changes that preserve the signature.

1. **Identify the target and affected uses before editing.** Read the
   declaration and relevant implementation. Follow receiver construction,
   callback registration, dispatch tables, CLI entry points and embedded code
   as applicable. For an external command or API with an uncertain contract,
   consult the interface for the version actually used. For a declaration
   without a direct caller, record how it is reached or what remains unknown.
2. **Bind actual inputs to the contract.** Trace expressions back to their
   producers. Map each argument to its parameter, including order, names,
   omitted defaults, variable arguments and expansions. For a command, map
   the resulting argv to its options and operands. Check accepted and rejected
   types, units, formats, bounds and conversions. Establish each precondition
   on every path that reaches the use. Name units where helpful, use named
   arguments or structured values where they clarify the interface, and
   validate external data at the boundary that owns the decision. When a
   result promises validation of a whole collection, check every required
   element before returning that result.
3. **Follow the result and the effects.** Define or read the guarantees for
   success, absence, failure, partial completion and interruption. Trace them
   to the consumer and its error handler. Check mutations, publication,
   acquisition, transfer and cleanup on each relevant path, including
   cancellation and an error during cleanup. Keep the original failure
   identifiable. Read the producer, wire representation and consumer together
   for argv, streams, JSON, process status and descriptor transfers.
4. **Choose evidence for each claim.** Record the target, the argument binding,
   the value and behavior constraints examined, and the paths actually
   exercised. A source reference can establish an unambiguous binding. Use
   the owning suite and an observable result for behavioral guarantees.
   Where feasible, demonstrate a fix with the same test failing on the faulty
   version and passing on the correction. Use a disposable copy for mutations
   and derive the expected result from the contract. In the PR or qualification
   report, identify the source version, tests or source locations, assumptions
   and remaining gaps. Leave unresolved dispatches and unexercised paths explicit.

For a new or changed test function, fixture, call or oracle, follow its actual
runner selection (including parameters and generated cases) through setup,
injection, observation, verdict and cleanup. Verify that the intended action
occurred and the assertion ran against fresh evidence. For a demonstrated
false pass, retain a negative control that fails for the expected reason.
Record worker status, observed application status, observer failures and
cleanup after rescue separately whenever they affect the verdict.

| Interface | Checks specific to the changed boundary |
| --- | --- |
| Bash | Count arguments after `shift`, quoting, array expansion and `"$@"`, including empty values. Trace output variables, namerefs and shared globals. Follow stdout, stderr and status through pipelines, substitutions and contexts that suppress `errexit`. Check trap order, signals, child collection and the final status. |
| Python | Check bound receivers, positional-only and keyword-only parameters, callbacks, defaults and unpacking via `*args` and `**kwargs`. Follow actual parser output into nested fields, including missing values and non-finite numbers. Trace return paths, exceptions and their CLI or protocol translation, and who closes each resource. Annotations describe intended types. Ruff checks the configured lint rules. |
| Rust and FFI | Run the compiler, Clippy and the relevant tests. Review units, narrowing conversions, partial reads, deadlines, OS errors and `Result` handling. Verify file and process identity at the point of use. For FFI, check both declarations against the target ABI, including widths, alignment, lifetimes and ownership on success and failure. See [Rust style](RUST_STYLE.md) and [Rust qualification](#rust-qualification). |

### Group equivalent calls

Start with the exact pending IDs for the selected function. Group only sites
with the same resolved target or documented set of targets, argument binding
rules, admissible value domain, path conditions, result consumption, failure
handling and ownership obligations. Explain why the common evidence covers
each member. Store the common proof once and link each site to its own
operands, defaults, caller, exceptions, source identity and observation state.
For example, split a command whose exit code is tested from one used in a
pipeline with a different status contract. Keep unresolved callbacks and
language boundaries open. Compare the union of grouped and remaining IDs
with the selection, rejecting duplicates and omissions. Revisit affected
groups when callers, dependencies, fixtures or assumptions change. A shared
proof never makes an unobserved site count as executed.

Use the [trusted helper module](#one-verification-pass-per-evidence-set)
with nonempty string IDs. Build `selected` independently from the verified
caller or callee lookup. Pass lists or tuples, preserving duplicates.
`helpers["site_partition"](selected, groups, pending)` maps each site back
to its proof ID or `None`. Supply a mapping from unique proof IDs to
nonempty site lists. Reject duplicate keys before constructing a mapping.
An empty selection, substitution, overlap or omission raises `ValueError`.
The helper checks membership only. Verify each proof and its scope separately.

Calibrate Bash tracing on the paths being counted. In an `EXIT` handler,
`BASH_COMMAND` seen by a `DEBUG` trap can still describe the preceding
command. Check normal and explicit exits against independent effects. If
they disagree, retain the gap and use fixed site markers in a disposable
copy without logging arguments. Check that the original verdict and cleanup
still hold. A marker before a call establishes entry only.

### Report call progress

Use the [trusted helper module](#one-verification-pass-per-evidence-set)
on the full verified selection, before ranking or grouping by function.
Keep the commit, tree, path list, collector identity, scan and register
digests with each snapshot. Use distinct source sites, including top-level
calls. Count an embedded site once at its origin, never again in generated
copies. Use disjoint, source-qualified IDs for both lists.

```python
report = helpers["site_progress"](commit=commit, tree=tree, direct=direct_ids,
                                  embedded=embedded_ids, rows=ledger_rows)
```

Feed raw rows before indexing by ID. Each carries `commit`, `tree`, `id` and
`decision`. Use `reference` and `reference_id` for the first three decisions
below. Authenticate the referenced evidence and check its applicability
separately. Missing rows, duplicates, substitutions and mixed identities fail.

| Decision | Count in schema 1 |
| --- | --- |
| `local review` | `reviewed` within the stated scope, without a local reservation |
| `output scope limited` | `limited` with an unresolved reservation |
| `historical continuity pending` | `continuity` awaiting verification of an older proof |
| `open` or `priority` | `open`, with `priority` a subset for scheduling only |
| `not reconciled` | `unreconciled` for an explicitly inventoried portion awaiting ledger reconciliation |

Report `direct`, `embedded` and `all` separately. The five exclusive counts
sum to `total`. Only report `remaining_local = total - reviewed` where no
sites are unreconciled. Otherwise the value is null. A pending proof need
not require a new reading. Report declaration review, target, binding,
behavior, output consumption, contract closure and execution separately
from their own evidence. Never infer them from this partition.

For per-function tables, also pass `sources` to `site_progress`. Use the
verified records for each source and fragment with its own qualified ID.
The source-specific site spelling for this option is
`source@start_line:start_byte:end_line:end_byte`.

```python
sources = [("direct", path, data["records"]) for path, data in scan["files"].items()]
sources.extend(("embedded", key, item["syntax"]["records"]) for key, item in fragments.items())
report = helpers["site_progress"](commit=commit, tree=tree, direct=direct_ids,
                                  embedded=embedded_ids, rows=ledger_rows, sources=sources)
```

In `report["owners"]`, join on scope, source and declaration ID. Keep the
`None` owner for top-level calls and retain declarations with zero sites.
Missing or duplicate site assignments and unknown owners invalidate the
export. Reopen the table, verify each row against its source IDs and sum
each status separately, including unresolved sites. The label of a host
file cannot substitute for a fragment ID. Derive line references from
the current command and operands, including generated launcher routes.
An index of the host alone does not establish coverage of its fragments.

Compare only like scopes and definitions. On a change, publish both
identities and reconcile IDs in both directions. Separate retained, moved,
changed, added, retired and unmatched sites. Unmatched does not imply
added or retired. Break the series explicitly if the criteria change.

### Verify review improvements

Apply the [continuous improvement rule](AGENTS.md#continuous-improvement-on-every-task)
when changing how a procedure or tool collects, maps, queries or evaluates
evidence. Compare the sites and categories whose coverage or verdict could
change. Reuse verified results for the rest. Adding a decision under an
unchanged method requires only the normal review of that decision and its
dependencies.

For repeated comparisons, load `scripts/review/review-index.py` from the same
[trusted checkout](#one-verification-pass-per-evidence-set) with
`runpy.run_path`. Call its `record_delta(before, after)` on complete lists
of normalized JSON rows. Keep original receipts. Resolve the returned
`before` and `after` ranges as zero-based half-open intervals in each
list. Check `order_changed` separately. Preserve multiplicity and missing
rows. An empty delta only establishes equal input records.

1. **Establish the baseline.** Identify the repeated work or missed case,
   candidate commit and tree, local changes, selected paths, tool versions
   and trusted evidence digests. Choose a measurable cost such as files
   reparsed, repeated suite runs or bytes read by the reviewer. Report the
   unit measured. Export size alone cannot establish token or time savings.
   Avoid a new run solely to produce a metric. For API and execution changes,
   compare requests, retries, data processed or elapsed time for equivalent
   work. Check failure, interruption and recovery as well as success.
2. **Check coverage in both directions.** For the same inputs compare the
   exact sets of declarations, incoming and outgoing call sites and recorded
   exits. Check each site's owner, operands, bindings, result use, error and
   resource paths against the underlying evidence. Keep auxiliary records,
   unresolved targets and missing observations visible. Across source changes,
   account for additions, removals, moves and rewrites separately. Revisit
   affected dependencies before carrying a decision forward. When moving a
   register across edits, derive locations from verified source changes and
   match each retained site to its owner and operands. Reject ambiguous spans.
   A fixed line offset or matching line alone cannot establish continuity.
3. **Check the verdict.** Preserve failures, skips, cleanup evidence and all
   required checks. When changing how evidence is collected or reused, use a
   focused negative control such as a stale digest or a substituted site with
   unchanged totals. Verify the expected refusal. On a mismatch, retain both
   results, reopen the affected decisions and use the established path.
4. **Leave a reproducible handoff.** Record the change, demonstrated benefit,
   any unmeasured costs, limitations, open IDs and next action in the existing
   review record. Put the reusable procedure here or in its owning guide.

For private evidence, hash each immutable byte sequence once per verification
pass. Compare the digest with its independent receipt before reusing the result
for links or summary checks. For large files, stream the hash and keep only
the verified record. Do not treat a path, size or timestamp as proof that a
new read has the same contents. Fail on missing, replaced or changing inputs.
Start a fresh pass on reopening, at a trust boundary or after a change. Retain
independent validation by the consumer, including deliberate digest mismatches.

For example, keep one private [detailed register export](#query-a-local-contract-register)
per verified selection. Use the [pending queue](#prioritize-pending-call-sites)
with `--details` to select IDs, then look up just those records in the export.
Match commit, tree, register digest and file selection first. Check that
each requested ID resolves once in the expected language and spelling.
Retain the full records for lookup and the decision digest for replay.
A smaller view must never replace the inventory or imply that omitted
sites were reviewed.

### Query a local contract register

For changes covered by an existing audit register, query the affected files
in one process. Obtain the expected SHA-256 from the register producer's
trusted receipt. Use the full commit and tree from the tracked Git inspection
helper for the clean candidate. From a separate reviewed checkout you can
also query a register for another branch using that branch's verified IDs.

```bash
python3 -IB scripts/review/review-contracts.py query --register "$register" --sha256 "$digest" \
    --commit "$commit" --tree "$tree" -- \
    tests/fixture-safety-integration.py tests/hls-cancellation-witness.py
```

The default JSON contains counts per file. Add `--details` before `--` to
export declaration IDs, signatures, recorded parameters, lexical owners,
call expressions, operands and their recorded uses. The reader accepts the
audit's standalone SQLite tables `meta`, `declarations` and `sites`. It
checks the bytes, source identity and requested paths. A missing file index
or incompatible register exits 65. An identical spelling can name different
targets, and absent records can reflect a collector limitation. Source records
provide starting points for the call contract review above.

Use the diff for edits newer than the register, record changed and unresolved
sites, and refresh the source index before attributing results to the new tree.
Keep registers and detailed local evidence outside Git.

On any branch, collect fresh Python syntax directly from the changed files:

```bash
python3 -IB scripts/review/review-contracts.py scan-python --details -- tests/fixture-safety-integration.py
```

This mode uses the native Python AST and records the digest of each input.
Positions use one-based lines and zero-based UTF-8 byte columns with an
exclusive end. Each call retains the callee and the source order of its
arguments, including keyword and starred operands. Owners are lexical.
Decorators, defaults and class bodies have their own execution semantics.
Explicit returns, raises and yields have positions. Implicit exits, exceptions
from callees, dynamic dispatch, shell fragments in strings and runtime values
require separate evidence.

### Compare detailed scans

When resuming a review, keep both successful
[detailed scans](#incremental-source-review) and their independently recorded
SHA-256 digests. Start with this compact report in the private review session.
Use the reviewed reader and its adjacent collector. The comparison reads the
two saved receipts without importing or rescanning the selected code.
When declaration notes are available, use the
[combined invocation](#check-recorded-declaration-dependencies) below instead
of running both commands. The same report includes the source changes, static
importers and declaration impact. Keep the two kinds of importer lists
separate. A failed dependency check invalidates the combined report.

```bash
python3 -IB scripts/review/review-index.py changes \
    --before "$previous_scan" "$previous_digest" --after "$scan" "$scan_digest"
```

For a bounded production or test edit, extend that invocation instead of
reloading the two scans. For example, when only the engine changed among
selected sources, append

```bash
    --expect-changed=src/download-video.sh --pair-sources "$old_root" "$new_root"
```

Repeat `--expect-changed=PATH` once per expected path, including additions,
removals and collector changes. Any extra, missing or duplicate path refuses
the report. Establish this set independently of the comparison. Omit the
option when discovering an unknown delta. Include the same dependency notes
as below. Save the complete result privately and project only the affected
paths, counts and unresolved ordinals into the review.

`--pair-sources` loads the reviewed adjacent `scripts/review/review-evidence.py`.
Use stable physical directories for the old and new snapshots. Only changed
Bash paths with the same collector on both sides need source bytes. Their
relative paths and digests must match the corresponding scan. Without those
snapshots omit this option and leave the affected pairs open.

- `lexical.counts.before` and `.after` partition the entire direct selection
  by top-level directory. The key `.` includes all root files, including
  `test-static.sh`. Classify by role separately. Embedded fragments and
  dynamic targets still require their own evidence.
- `lexical.declarations` and `lexical.bash_sites` use the
  [pairing rules](#one-verification-pass-per-evidence-set). Check each
  side's paired ordinals and open list against its original section. A
  missing entry for a removed or newly added file grants no credit.
  Keep the matcher digest with the report. Names, unchanged arguments and
  totals alone cannot establish behavior or execution.

Check the exit status before using the report. An invalid receipt, a digest
mismatch or conflicting records for the same path, source and collector
produce status 65 without a report. Retain the inputs and diagnose the
conflict. A successful comparison includes both digests. Verify the source
and tool identities separately before applying the result to a checkout.

- `changes` lists additions to and removals from the selection and changed
  source or collector digests. Reopen each affected file even with empty
  `sections`. Changing `f(1)` to `f(2)` can preserve every syntax coordinate.
- For each changed section, resolve `before` and `after` ranges against that
  file and section in the corresponding scan. Each pair includes its first
  zero-based ordinal and excludes its last. Equal records match from the end
  of both lists, counting duplicates separately. `order_changed` signals a
  change in relative order under this matching rule. Removing the last
  `a` from `a,b,a` can therefore flag order as well as removal. Inspect both
  sequences in that case. These positions do not establish persistent site
  identities.
- `identical_inputs` counts paths with matching source and collector digests.
  `review.possible_static_importers` can include such paths. Recheck these
  callers as well. The comparison recomputes import reachability within this
  selection, even for cold scans. Dynamic, embedded and external dependencies
  remain open. No result grants semantic or execution credit.

Use the [grouped lookup](#look-up-functions-and-calls) for the affected
names and their callers. A failed comparison never authorizes reuse of an
older decision.

### Check recorded declaration dependencies

For each reviewed declaration keep a private [note](#look-up-functions-and-calls)
with `unit` equal to its exact declaration ID in the older detailed scan,
`line` equal to the declaration's first line, and `dependencies` mapping
each relevant selected path to its SHA-256 from the same scan. Include
callers, fixtures and injected scripts where relevant. An explicit empty
object records no additional selected dependencies. Keep external versions,
modes, execution context and unresolved edges in the review register.
They still need independent continuity checks.

Supply only those declaration notes to the comparison. Use the independently
recorded digests and Git identities of the previous review.

```bash
python3 -IB scripts/review/review-index.py changes \
    --before "$before" "$before_sha256" --after "$after" "$after_sha256" \
    --dependencies "$notes" "$notes_digest" \
    --base-commit "$previous_commit" --base-tree "$previous_tree"
```

Repeat `--dependencies` for separate ledgers. Invalid or duplicate evidence
refuses the whole comparison. The Git labels bind notes to the supplied
base. Verify both checkouts separately. The reader never runs Git.

Use `declaration_impact.by_file` to reconcile both selections.

- Changed, reparsed, added or removed files report counts `retire_before`
  and `inspect_after`. Review new ordinals from scratch or establish a
  separate correspondence. Retirement grants no credit.
- Unchanged files with declarations use half-open ordinal ranges.
  `unmapped` keeps units without a dependency note open, including all
  units when no ledger was supplied. `reopen` covers recorded dependencies
  affected by changes or removal and possible static importers. Follow
  both kinds of edge transitively, conservatively at file boundaries.
  `same_recorded_inputs` says only that recorded inputs still match.
  Check newly introduced callers, dynamic dispatch and inputs outside the
  selection before carrying forward a decision. A name match is insufficient.

### Look up functions and calls

For repeated queries, use one disposable SQLite index per reviewed selection.
Keep the original [detailed scan](#incremental-source-review), registers,
decisions and logs private. The index stores pointers and search labels. It
does not replace those records or establish a target, binding, execution or
review verdict. A single lookup may be cheaper directly in the source.

Work in a stable checkout using Fedora Python with SQLite serialization.
Verify the commit and tree with the tracked Git inspection helper and record
the working changes, tool and parser identities. Supply full IDs in
`commit` and `tree`. They are caller assertions, not a Git inspection by the
reader. Use an independently recorded `scan_digest` for the successful
`scan --details` output at `scan`. Use a fresh private directory at
`evidence` outside the checkout. Run this Bash example in a subshell
so the file creation settings apply only to the review.

```bash
(
    set -euo pipefail
    set -C
    umask 077
    reader=scripts/review/review-index.py
    index="$evidence/review.sqlite"
    context=(--commit "$commit" --tree "$tree" --baseline-sha256 "$scan_digest")
    # Optional, repeat in the same order on both commands:
    # context+=(--notes "$notes" "$notes_digest")
    python3 -IB "$reader" index "${context[@]}" --baseline "$scan" > "$index"
    digest=$(sha256sum < "$index")
    digest=${digest%% *}
    printf 'Private index SHA-256 %s\n' "$digest"
    python3 -IB "$reader" lookup "${context[@]}" --index "$index" --sha256 "$digest" -- \
        check_records assert_invalid_timestamp @indirect @unowned
)
```

Before emitting the image, the builder runs file lookups against the scan's
ordered site records, including repeated calls on one line. It queries owners
and emitted target labels in batches and verifies the returned pointers.
An omission, duplicate or wrong ordinal stops export. This checks retrieval
of recorded occurrences. It cannot establish parser coverage, the actual
runtime target or which branch ran.

Save that digest with the build receipt. Reuse it for later calls instead of
trusting a new hash of the file just before reading it. Keep the same source
selection and verified tool. The reader checks the image digest, context,
reader and driver bytes, every selected source digest and every supplied
ledger digest before returning results. Use a pre-reviewed, stable pair of
scripts. The reader loads the adjacent `scripts/review/review-contracts.py` as
trusted code before checking the index. It does not import from the inspected
directory. A driver load error stops startup. A stale input rejects the
lookup with code 65 and no result. Changing only the reader requires a fresh
index but leaves the collector fingerprint intact. Reuse an existing scan
only while its collector, inputs and assumptions still match. When a
reviewed file changes, refresh the scan incrementally before rebuilding
the index. The scan digest identifies the original receipt.
Verify it again when opening the receipt to interpret pointers. Never accept
an image from a failed or interrupted build. After a mismatch preserve both
attempts, reconcile the source and dependency changes, then use a new file.

Optional UTF-8 JSONL files contain one object per line. Each must have a
nonempty string `id` unique across the ledgers, `file` from the selection,
its source `sha256`, a one-based `line` in that file and the matching
`commit` and `tree`. Optional `name`, `owner` and `target` strings add search
labels. These rows remain separate from the queue decision format. Keep older
or unresolved notes outside the index until their identity is reconciled.
Use up to 32 files of at most 32 MiB each. The database and scan each have
a 128 MiB limit. Split oversized selections and check cross-batch callers.

Batch up to 256 distinct labels. `matches` groups reference numbers by label
and role. `declaration` includes homonyms. `owned` includes lexical calls,
exits and boundaries. `possible_target` is a spelling candidate. Python
lookups retain the source spelling and index NFKC aliases for identifier
suffixes and dotted identifier paths. Case remains significant. `note`
points into a ledger. A selected path also gives its complete `file` group.
In `references`, each number maps to
`[path index, section, ordinal, source line]`. Use zero-based indices for
`paths`, the section array in the original scan, or the JSONL line in
`notes:N` (N is the zero-based ledger number). Source lines start at one.
Python offsets follow the decoded UTF-8 representation used by the AST,
including removal of an initial UTF-8 signature. Bash and Rust count LF
in the original bytes. Reference numbers are local to the image.
Keep original IDs across revisions. Count a shared reference once in the
final union only after checking all its roles.

For frequent Bash calls, add `--bash-groups` to the lookup above before
`-- fail test_error @indirect`. Each label retains its `possible_target`
references. Extra `bash:` roles partition just the Bash sites in that list.
Reconcile their union with those sites by reference, including multiplicity.
Never add their counts to the original total. A new reader requires rebuilding
the private index. Older scans group missing flow as `unknown`. Refresh the
scan with the pinned parser to resolve that gap.

The collector records `flow` as the nearest recognized guard, its byte span
or null, and sorted context flags in the existing parser pass. A definition
starts a new lexical scope. For instance, `bash:function:or-test` means the
right side of an OR following a shell test. `status-or` marks the tested
side of an enclosing OR. A nested call can inherit this flag even if the
outer command consumes its status. For a deferred heredoc, `operator-only`
locates the two-byte operator when the left side overlaps the right side.
`nested` means that only the inner guard is shown. Check the original
condition, negation, redirects, enclosing loops,
pipeline options, substitutions and parent status handling before grouping
proofs. Flags describe presence, not order or depth. `direct` means no
recognized enclosing guard. An earlier return can still prevent entry.
These hints do not resolve a target, prove execution or close a contract.

For a Rust call such as `Option::<u8>::map::<u16, _>`, look up `map`,
the full expression and `@indirect`. The reader counts nested type brackets
from the end and skips function arrows. Complex arguments such as const
blocks or comments may leave only the full expression and `@indirect`.
Check `@indirect` for computed, complex or oversized callees and `@unowned`
for records without a lexical owner. For older Python scans a dynamic
boundary can inherit the owner of a single call at the identical span.
Search exact names and relevant paths too. Qualification, aliases, imports,
callbacks, implicit exits, embedded code and language-specific syntax can
defeat name matching. Check the original file inventory and follow the
[improvement checks](#verify-review-improvements) before transferring credit.

#### Reconcile indexed IDs

Before reusing a batch, derive expected calls from the verified scan and
expected notes from any supplied ledgers, independently of the index. Read
each input once per verification pass. Resolve the pointers against those
records. Check the requested labels, including empty results. Compare
expected and returned `(label, role, section, ID)` tuples with
`collections.Counter`. Identify a call by source path, fragment if applicable
and full span. Use the original `id` for each note. Notes can cover a subset
of sites or refer to declarations.

Record input digests and any missing, extra, repeated or misassigned IDs.
Keep affected decisions open until reconciled. A match proves retrieval
only. Recheck [dependencies](#check-recorded-declaration-dependencies) and
assumptions before carrying a decision forward.

### Prioritize pending call sites

The tracked collectors run on a fresh checkout. Start with the
[incremental source review](#incremental-source-review) when no local register
is available. A scan describes syntax. The audit's frozen SQLite register
and reviewed decisions are separate private inputs. Obtain their trusted
digests from the reviewer before continuing another agent's batch.

Use the [register query](#query-a-local-contract-register) with `--queue N`
to rank ordinary sites by language and textual spelling. Choose 1 to 256
groups. For example, with a register covering both selected files, run

```bash
python3 -IB scripts/review/review-contracts.py query --register "$register" --sha256 "$digest" \
    --commit "$commit" --tree "$tree" --queue 10 -- \
    tests/fixture-safety-integration.py tests/hls-cancellation-witness.py
```

By default all selected ordinary sites are pending. Add `--details` to this
queue to include the pending IDs for the displayed groups. Use `query --details`
without a queue once per batch to look up full records locally. Totals cover
the selection even when the display is limited. Ties use language and spelling
in Unicode code point order. Auxiliary sites remain in the file counts and
need separate review. Check receiver, scope, dispatch and injection before
sharing any evidence across a group.

To resume, add both `--decisions "$ledger"` and
`--decisions-sha256 "$ledger_digest"` before `--`. The UTF-8 JSON object
contains exactly `schema` (integer 1), `commit`, `tree`, `register_sha256`
from this query and `sites`. Each key in `sites` is a selected ordinary site ID.
Its value contains exactly the three booleans `target`, `binding`, `behavior`
and a nonempty string `evidence` locating the reviewed proof. Supply only
decisions whose dependencies and error paths still match. Set an unresolved
axis to false. Omit a disputed decision to keep the site pending. Combine
axes only when the evidence covers the same site and contract together.

Only three true flags remove an ID from the queue. The reader validates the
ledger identity and structure. The reviewer verifies the cited evidence.
Keep execution observations, closed declarations and unresolved risks in the
register. A digest mismatch, duplicate key, malformed decision or ID outside
the selected ordinary sites rejects the entire query. Review changes newer
than the register separately before carrying any credit to a new tree.

### Resume a full source selection

Save a fresh successful `./scripts/git-inspect.sh inventory` outside the
checkout, along with its SHA-256, the checkout identity and worktree state.
It includes non-ignored untracked paths. Keep the helper and all test
invocations in their respective authorized contexts. Use private, new files.
Before a full direct-source scan, prepare the argument list once:

```bash
python3 -IB scripts/review/review-index.py selection \
    --inventory "$inventory" --inventory-sha256 "$inventory_digest" > "$selection"
```

On resumption add `--expect "$previous_selection_sha256"` using the previous
successful receipt's `sha256`. This binds the sorted positional arguments,
including the literal `--`, independently of inventory ordering. The digest
covers the compact ASCII-escaped JSON array without a trailing newline.
Reject changed names even at equal counts. On drift compare the two verified
inventories, account for additions, removals and moves and record the
reconciled selection before scanning. Never retry by dropping the check
until the difference is understood.

Pass the returned `argv_tail` as separate arguments after the reviewed
`scan` options. Keep the exact non-secret argv array, status, tool versions,
parser digests and evidence hashes with the run. Never split a rendered
command on spaces or `--`, evaluate stored command text or reuse credentials.
Require equality between the successful scan's file keys and the selected
paths before reusing its records. A digest alone cannot prove that the
producer completed. Check both exit codes and independently retain the
receipt hashes.

The reader accepts a regular UTF-8 inventory up to 1 MiB with one relative
path per LF-terminated line. Duplicates, control bytes, Git-quoted names
and empty or oversized source selections fail closed. For ambiguous names,
reconcile paths explicitly with the source inventory. The selection covers
the collector's supported extensions and the extensionless pre-push hook.
Track other executable content, including workflows and generated fragments,
separately. A selection carries no code review or execution credit.

Keep one [indexed note](#look-up-functions-and-calls) per reviewed unit or
site with its source ID, dependencies and their digests, including callers,
callbacks, injected tools and relevant environment or policy inputs. Compare
them at resume and reopen dependents of changed or missing evidence, even
if the caller bytes match. Follow reverse static import hints and check
dynamic edges separately. Query affected names and note IDs together in one
lookup per bounded batch to avoid revalidating all source bytes per name.

### Incremental source review

Run the reviewed tool from the checkout containing the sources to inspect.
Use its absolute path from a separate reviewed checkout when comparing
branches. Supply the entire bounded selection (up to 256 explicit relative
paths) each time. Include unchanged callers. Paths omitted on the next run
are reported as removed from the selection. For a file move, reconcile the
old path with the new path in the review register.

For example, with a private evidence directory and a stable checkout:

```bash
set -euo pipefail
umask 077
evidence=$(mktemp -d -- "${TMPDIR:-/tmp}/contract-review.XXXXXXXX")
review_tool="$PWD/scripts/review/review-contracts.py"
python3 -IB "$review_tool" scan --details -- \
    scripts/review/review-contracts.py tests/ci-validation-integration.py > "$evidence/first.json"
first_digest=$(sha256sum < "$evidence/first.json")
first_digest=${first_digest%% *}
printf 'Evidence directory: %s\nBaseline SHA-256: %s\n' "$evidence" "$first_digest"
```

Record the digest, candidate commit and tree, checkout cleanliness, selected
paths and tool version with the run. From the second checkout, pass the
trusted digest from that receipt. Use a new output file for every attempt.
Check the exit status before admitting or hashing any output.

```bash
python3 -IB "$review_tool" scan --baseline "$evidence/first.json" \
    --baseline-sha256 "$first_digest" --details -- \
    scripts/review/review-contracts.py tests/ci-validation-integration.py > "$evidence/second.json"
```

Omit `--details` for compact counts. Only a complete detailed result can
serve as a baseline. Each file retains its source SHA-256, parser/collector
fingerprint and lexical records. Source bytes, relative path and collector
identity must match for reuse. A changed collector triggers a fresh parse.
Compare the `files` object against a cold scan of the same selection when
qualifying a parser change. Preserve the `parsed` and `reused` counts to
measure the work saved.
Use `--metrics` on fresh CLI invocations to record elapsed time before JSON
serialization, driver and child CPU time, and their separate Linux peak
resident sizes. Keep the comparison's file selection, toolchain and output
mode identical.

For a `.sh` or `.bash` source or the tracked `.githooks/pre-push`, supply
the executable obtained from the repository's
[formatter bootstrap](SHELL_STYLE.md#formatting-and-review-discipline). On a new development
host, provision the Cargo.lock dependencies once with
`cargo fetch --locked --manifest-path scripts/dev-tools/review-rust/Cargo.toml`
when network access is authorized. With the verified formatter and Cargo
cache available, run all three parsers from the reviewed checkout:

```bash
shfmt_path=$(./scripts/dev-tools/ensure-shfmt.sh)
private_build="$evidence/build"
cargo build --frozen --release --manifest-path scripts/dev-tools/review-rust/Cargo.toml \
    --target-dir "$private_build"
rust_parser="$private_build/release/review-rust"
rust_digest=$(sha256sum < "$rust_parser")
rust_digest=${rust_digest%% *}
python3 -IB "$review_tool" scan --shfmt "$shfmt_path" \
    --rust-parser "$rust_parser" --rust-parser-sha256 "$rust_digest" -- \
    tests/run-all.sh scripts/review/review-contracts.py tests/process-observer-rs/src/main.rs
```

Record the executable digest from that successful build alongside the crate
sources, Cargo.lock, compiler and tree. Pass its path as `--rust-parser` and
the recorded digest as `--rust-parser-sha256`. Keep executables and reviewed
collector sources in a stable trusted directory. No parser builds or downloads
take place during a scan. The private development tools are separate from
the application runtime.

The maintainer approved four packages for this source-review crate only.
`syn` parses the Rust grammar, `proc-macro2` exposes source positions,
`quote` supports the syntax library's printing feature and `unicode-ident`
classifies Unicode identifiers. The standard library provides no Rust parser.
A name search alone misses nested expressions and closures. Cargo.lock pins
the four checksums. The first three crates are dual MIT/Apache-2.0 licensed;
`unicode-ident` also carries the Unicode-3.0 license. `proc-macro2` and
`quote` run build scripts when provisioning the development executable.
Review them and the frozen graph when updating the pins. Keep the parser
behind its versioned protocol so it can be replaced if upstream support ends.

After each scan, examine changes to result handling, dependencies and error
paths. The report lists transitive candidate importers for Python module
spellings within the selection. File loading via PATH, callbacks, plugins,
indirect commands, Rust name resolution and generated fragments require
separate review. Each source record describes syntax. Enter established
targets, argument bindings, behavior and execution observations separately
in the contract register. Record the exact selection and open boundaries so
another agent can resume the same work.

The scanner checks the order and containment of each callee, optional Rust
method receiver and operand both on collection and on reuse. Nested calls
may start at the same byte but must have distinct complete spans. Keep
parameter text and byte ranges together for Rust and reject repeated JSON
keys even in structured fields of the register. A malformed
record invalidates the entire receipt. Preserve it for diagnosis and rebuild
from verified sources. Geometry alone cannot authenticate the original
source or prove execution. Literal Bash `command -p` dispatch can identify
a possible `return` or `exit`. Lookup flags and computed words still require
separate review. Require ordered coverage of each Bash word, allowing
escaped line continuations between its parts. Rust `safe fn` declarations
inside foreign blocks retain their external implementation boundary.
Opaque foreign, implementation and trait items appear
as `Verbatim` and remain open for manual inspection.

To check the CLI from a clean checkout, run
`python3 -B tests/ci-validation-integration.py ContractRegisterTests IncrementalSyntaxTests`.
The tests build local fixtures and compare a two-tree incremental scan with
a cold result. They also exercise malformed snapshots and stale parser receipts.
Exit 0 from the scanner means that it exported the requested syntax. An
inspection refusal exits 65. Discard stdout on any failure, including a
short write or failed flush. Require a complete report and its digest
before reuse. A closed input stream must not displace a parser executable
when the child installs its own streams. Confirm the selected and
executed native parser tests independently when reviewing backend changes.

Run the reader and both adapters together with `ContractRegisterTests`,
`IncrementalSyntaxTests`, `ReviewEvidenceTests`, `BashSyntaxTests` and
`RustSyntaxTests` in the same unittest entry point. Provision the pinned shfmt cache and frozen Rust
build first. Set `REVIEW_RUST_PARSER` and `REVIEW_RUST_PARSER_SHA256` to the
admitted build's path and digest for its real parser cases. Record any skip.
For changes to the Rust collector, qualify its binary target from the same
reviewed sources and private build directory:

```bash
manifest=scripts/dev-tools/review-rust/Cargo.toml
cargo fmt --manifest-path "$manifest" --check
cargo tree --manifest-path "$manifest" --frozen --all-features --target all --edges normal,build,dev
cargo clippy --manifest-path "$manifest" --target-dir "$private_build" --frozen --all-targets -- -D warnings
cargo test --manifest-path "$manifest" --target-dir "$private_build" --frozen --release --all-targets
```

The Python quality checks and their
evidence are described in [Python quality audit](#python-quality-audit).

## Python changes

Keep application Python invocations isolated, including the supervisor's
Python payload. The GUI allocator test exercises an unrelated user module
on `PYTHONPATH` under C and UTF-8 locales. The media integration suite changes
the selection policy in a private copy of its producer, then requires both
consumers to accept new plans and reject old ones.

The production minimum is Fedora Python 3.15 with standard-library dependencies. Read
the helper's entry point, imports and Bash callers; review stdout/stderr and
exit-status contracts, bounded parsing, subprocess groups/timeouts, private
paths, descriptor ownership and cleanup after exceptions/signals. Keep private
values out of errors, process arguments and test artifacts. Choose behavioral
tests from the route table, including the Bash side when applicable.

`test-static.sh` validates every `PYTHON_FILES` module's SPDX/docstring identity
and parses it with Python 3.15's grammar. This detects newer syntax but does not
prove runtime/API behavior under Python 3.15. Use the existing Bash integration
suites and stdlib `unittest` tests for runtime behavior. Ruff provides the
separate lint check described below.

The Fedora non-root CI job installs `ty-0.0.84-1.fc45.x86_64` from the Fedora
45 base repository and runs `./test-static.sh --python-types`. To reproduce
it locally, make that RPM's `ty` available on PATH and run the same entry point.
It checks `src/private-aria2-plan.py`, `src/private-art-media.py`,
`src/private-art-subtitle.py`, `src/private-art-tracks.py`, `src/private-launcher-manager.py`,
`src/private-process-supervisor.py`, `scripts/ci-validation-diagnostics.py` and
`tests/observer_build.py` against Python 3.15. Methods accessed through the
subtitle helper's dynamic module loader still need review at both ends.
The evidence verifier requires success for the step named
`Check Python supervision contracts with ty`. Keeping it separate lets the
offline FULL suite run without the development RPM. The checker detects
invalid argument bindings and incompatible annotated types in this scope.
Arguments with the same static type can still have different units or owners.
Use behavioral tests for process identity, exceptions, timeouts and cleanup.
The Fedora checkout jobs run the complete suite with four workers on the native
interpreters. The Git-free archive exercises the packaged source separately.
All three jobs have a twelve-minute limit. For the archive, that includes
installing tools, building and extracting the ZIP and running FULL.
Both checkout jobs allow ten minutes for FULL within that limit.
Elapsed time can vary across runners even with high worker-slot occupancy.
The non-root job also exercises ordinary-user observer and signal regressions.
Each checkout job reserves ten seconds for termination and 110 seconds for setup,
other checks and cleanup.
Individual tests keep their own deadlines. The native runner events retain
each suite's start, completion, status and monotonic time
in the Actions log without additional instrumentation. Integration log bodies
are emitted after the phase completes; an interrupted suite without a completion
event remains unqualified even when other suites have succeeded. The existing
events identify the unfinished work and last recorded progress; they do not
establish the cause of a timeout or an unobserved final duration.

The Fedora non-root `Run validation` step also records bounded passive diagnostics for
its current execution. `scripts/ci-validation-diagnostics.py` reads aggregate
resource counters and allowlisted progress from the GUI-state and packaging
logs. The runner consumes its optional private rendezvous before starting
sub-suites, so nested runners cannot overwrite that handoff. Reading an already
opened log through its final drain preserves observations across ordinary
cleanup without preventing cleanup or changing supervision. Raw log contents,
process arguments and environments are not exported by this diagnostic.

Missing or denied observations remain explicit. A nonzero validation status,
including timeout 124, is preserved; missing diagnostic evidence must not turn
into a successful qualification. Compare monotonic observations within their
actual run and keep earlier failures distinct from later successful executions.
The diagnostic's tests run in the canonical CI-validation integration suite.
Its reader has a separate finite 630-second, 631-sample ceiling, allowing
20 seconds after the command and its termination grace period.

Absolute and PATH-based interpreter lookups must reach the native Fedora RPMs. The non-root job runs the full observer and signal regressions under a separate ordinary UID.

### Reproducible Python static analysis

`ruff.toml` requires Ruff **0.17.4**, uses the Fedora Python 3.15 grammar and enables only
`E4`, `E7`, `E9` and `F`: import/statement errors and Pyflakes diagnostics.
This is a contributor/CI dependency, never an application or RPM runtime
dependency. No automatic fixes or formatting are part of the check.

Run this from the repository root in Bash. Python's `venv` module and pip are
needed for provisioning (`python3-pip` on Fedora); no system Python installation
is changed. The reviewed requirement covers GNU/Linux glibc 2.17 or newer on
x86_64. Other platforms fail rather than fall back to an unpinned wheel
or source build.

```bash
(
    set -Eeuo pipefail
    umask 077
    ruff_env=$(mktemp -d "${TMPDIR:-/tmp}/project-ruff.XXXXXXXX")
    trap 'rm -rf -- "${ruff_env}"' EXIT
    python3 -m venv "${ruff_env}"
    PIP_CONFIG_FILE=/dev/null timeout --signal=TERM --kill-after=10s 90s \
        "${ruff_env}/bin/python" -m pip --isolated --disable-pip-version-check \
        install --index-url https://pypi.org/simple --no-cache-dir \
        --timeout 15 --retries 2 --only-binary=:all: --no-deps --require-hashes \
        --requirement scripts/dev-tools/ruff-requirements.txt
    source tests/lib/project-files.sh
    "${ruff_env}/bin/ruff" check --no-cache --config ruff.toml "${PYTHON_FILES[@]}"
)
```

The x86_64 wheel SHA-256 is pinned in
`scripts/dev-tools/ruff-requirements.txt`, obtained from the official PyPI
release metadata over HTTPS and reviewed with the version/configuration.
It binds installation to those approved bytes; a newly discovered checksum
alone is not an independent publisher-authentication proof. Provisioning uses
an isolated pip configuration with configuration files disabled, the explicit
public PyPI index and no package cache. Download, hash, installation, version or analysis failures remain
failures. Updating the pin requires reviewing the x86_64 wheel hash and the
corresponding `required-version` before qualifying the changed tree.

The check passes the canonical `PYTHON_FILES` array explicitly, so it covers
application helpers, development tools and tests even in a Git-free source
archive. Source inventory tests detect unlisted Python files. The existing
**Fedora 45 non-root** job in `shell.yml` runs this additional step and the source-proof
verifier requires its success; no required-check name, permission or CodeQL
analysis is changed. Within the non-root job, Ruff provisioning/analysis has a separate
two-minute step limit; a slow installation can fail rather than consume an
unbounded wait.

This obligation applies to qualifications under this source contract. To audit
a historical release, use its immutable tag checkout and that version's
verifier: older successful runs did not execute Ruff and cannot satisfy the
new requirement. Do not add a missing-step exception for those runs.

`tests/run-all.sh`, `test-static.sh`, package builds and source-archive replays
retain their existing offline contract and do not download Ruff. A successful
full suite therefore does not imply a Ruff pass. Record the native runtime and pinned static analysis results separately.

### Audit tool availability

When a local sandbox needs its own executable admitted by exact path,
compare the launcher's resolved executable with the approved profile before
running project tests and after CLI updates. If they differ, stop the
affected checks before launching them. Retain the diagnostic, have the
specific replacement reviewed and recheck in the original filtered
context. Never broaden profile access or change filters to make a probe pass.

For a complete development audit, run this optional inventory through the
same filtered context as the checks. It is independent of the application
doctor and adds no dependency to FULL, packaging or CI.

```bash
python3 -IB scripts/review/review-index.py tools
python3 -IB scripts/review/review-index.py tools --expect "$verified_tool_digest"
```

Use the first form for discovery. Use the second on subsequent sessions
with the digest recorded after validating the approved setup. The reader
checks the nine Python audit commands below, python3, bash, shfmt, shellcheck,
actionlint, jq, cargo, rustc, rustfmt, cargo-fmt, cargo-clippy, clippy-driver
and review-rust. It follows the first executable on the absolute PATH,
reads regular files up to 128 MiB each and fingerprints the selected path,
resolved target and bytes without executing them. Keep the compact JSON.
An unavailable tool or changed digest returns 65. An invalid digest or an
empty or relative search-path component also returns 65 with a diagnostic.
Only a complete inventory can supply a digest. A missing optional tool
affects its own coverage. Continue independent checks.

Use only a previously admitted private tool directory and system directories
in the test process. Keep a private receipt with the absolute tool root,
executable inventory, pinned dependencies, formatter root, reviewed parser
digest, interpreter versions and writable private cache. Never source a file
from the candidate to set PATH or change the maintenance PATH. On a new
machine, verify the packages, Python environments and parser build before
recording a baseline. Repeat the affected version and functional probes
when the context or a dependency changes. Include a known diagnostic for
an analyzer and a known valid input. The digest cannot attest imported code,
shared libraries, credentials or services. A dry run of pip-audit establishes
no vulnerability verdict. Use a separate live read to verify GitHub access.

When pytest and Coverage.py use separate environments, run the collected
pytest node with pytest and measure the same unittest selector with
`coverage run --branch` on its test script. Record the two results separately.
Finding both executables on PATH does not establish that the coverage
interpreter can import pytest.

### Python quality audit

For everyday changes, select checks for the contracts and callers affected.
On Fedora, verify the selected environment includes both pure Python and
platform-specific packages (`lib` and `lib64`). Check the tool's actual
result and diagnostics. A missing dependency can interrupt analysis after
the tool has already reported findings.
For a full Python quality audit, run the nine tools below on Fedora 45 x86_64
with native Python 3.15. Start from the tracked `PYTHON_FILES` inventory in
`tests/lib/project-files.sh` and reconcile it with the tracked paths reported
by `./scripts/git-inspect.sh inventory`. Identify Python embedded in Bash,
workflows and generated fixtures separately. Record which fragments the tools
can analyze or execute. Anchor patches to the enclosing function and unique
delimiter when fragments share imports. Before testing, compare the edited
fragment with the reviewed copy and check adjacent fragments for stray edits.

Use an isolated, reproducible development environment with recorded tool and
dependency versions. Keep the system interpreter, application dependencies and
RPM runtime requirements intact. Use the existing hash-pinned Ruff requirement
and the existing Fedora ty check. Keep these official results separate from
the broader audit.

For cross-file checks such as Vulture and Pylint similarity, reuse the
baseline file list, including unchanged consumers. A smaller selection can
hide duplicates or make referenced attributes look unused. Compare findings
by rule, symbol and source context after accounting for moves. If inputs or
settings differ, label the result separately and repeat only the affected
comparison on matching inputs. See [Verify review improvements](#verify-review-improvements).
For compact deltas include the path, owner, rule, severity, diagnostic and
matched source context. Keep unmatched or ambiguous moves visible. Check
the tool's exit status and complete output before comparing any rows.

On Python 3.15 with Pylint 4.1.5 and dill 0.4.1, use `--jobs=1` for the
whole selection. The parallel serializer reads the removed `co_lnotab`
attribute before analysis starts. Recheck parallel mode on a toolchain
change with the same files and diagnostics before enabling it.

| Tool | Evidence to collect |
| --- | --- |
| Ruff | Run the [official pinned check](#reproducible-python-static-analysis) over the complete inventory. In a separate pass, select relevant bug, import, modernization, simplification, security and performance rules and record the selection. Use `ruff format --check` to establish the baseline. For formatting changes, run `ruff format` on the intended files, review the diff and repeat the check. Review automated fixes individually. |
| ty | Run `./test-static.sh --python-types` for the canonical scope. Record any wider selection and its Python 3.15 import environment. Inspect annotations, argument binding, returns and cross-module contracts, especially dynamic imports. |
| Pylint | Resolve imports in the development environment. Investigate attribute errors, inconsistent interfaces and design diagnostics against actual callers. |
| Bandit | Review subprocesses, untrusted inputs, filesystem operations and temporary resources at their real trust boundaries. Record the disposition of each relevant alert. |
| Vulture | Check candidates for dead code against Bash callers, CLI entry points, callbacks, discovery, mocks and generated code before removal. |
| Radon | Record cyclomatic complexity (`radon cc`) and maintainability (`radon mi`). Explain problematic functions and qualify any behavioral change made to simplify them. |
| pytest | Supply the compatible test modules explicitly and inspect `--collect-only` before execution. Record collected, run, skipped and uncollected cases. Retain the canonical unittest, Bash and native runner results. |
| Coverage.py | Measure statements and branches for the selected tests. Identify whether children, Bash-launched Python and generated sources were instrumented. Document unmeasured paths and the effect of instrumentation on process or timing tests. |
| pip-audit | Audit actual Python dependency sets and their resolved versions. Record the standard-library-only production scope when applicable. Audit development and CI requirements separately, including qualification-only wheels where used. Keep the auditor’s own environment separate from both inventories. |

Record the commit, tool versions, configuration, commands, selections, exit
codes and findings before and after each correction. Report unavailable tools,
unresolved imports, missing advisory data and coverage gaps with their impact.
Triage false positives individually and justify narrow exceptions. Preserve
assertions, type accuracy and diagnostic thresholds. Keep formatting changes
separate from functional fixes wherever practical. Qualify changes through
the [call contract review](#call-contract-review). For a full audit, run
`python3 -B scripts/check-push-version.py coherence`, `./tests/run-all.sh --doctor`,
the affected regression tests and `./tests/run-all.sh --full --jobs 4` on
Fedora 45. Record the pinned Ruff result separately and check the diff with
`./scripts/git-inspect.sh diff-check`. Changes to required CI checks follow
their own review and approval process.

### Python complexity

Use the isolated development interpreter that already contains reviewed
Radon (verified with 6.0.1). Set `radon_python` to its absolute Python path.
Ordinary scans, automated suites, installation and the runtime do not
require Radon. With the private directory and baseline procedure from
[incremental source review](#incremental-source-review), run

```bash
"$radon_python" -IB scripts/review/review-contracts.py scan --python-complexity --details -- \
    tests/process-supervision-integration.py tests/coordination-integration.py > "$evidence/scored.json"
```

In mixed maintenance sessions, pass the exact argument vector through the
managed credential filter. Record the interpreter, Radon version, tool and
source identities. Use `--baseline` and its independently recorded digest on
the next scan with the same option. Changing the option or the Radon visitor
invalidates the Python cache. A missing tool or incomplete set of cached
scores must fail the requested scan. Keep the affected functions open.

The compact `python_complexity` summary gives the number measured, first
highest-scoring declaration ID and maximum per Python file. With `--details`,
each named synchronous or asynchronous function has a positive integer
`cyclomatic` score. The visitor measures the individual syntax nodes, including
methods of local classes that a module report can omit. Classes, lambdas and
code in strings need separate review. Reconcile IDs by path, source digest
and declaration location. Check the actual receiver before counting incoming
calls. Among similarly frequent targets, use the score to identify branches
needing explicit failure or ownership checks. Keep unresolved targets and
unmeasured functions in the queue. Continue to measure file maintainability
separately with `radon mi`.

### Human-readable diagnostic regressions

Diagnostics are qualified through the existing private-plan, engine, runtime
and GUI suites. Assert the stable identifier, operation/errno, necessary cause,
action and recovery information without pinning every explanatory word. Keep
numeric exit statuses, helper stdout, runtime attestation, progress records and
GUI event lines under their existing independent assertions. Ordinary predicates
and cancellation must not acquire misleading error diagnostics.

The publication fault matrix retains its 75 cases and source/destination
content, identity, timestamp and no-success oracles. Additional probes cover
bounded or unknown errno values, errors before source validation, copy/sync
failure, uncertain atomic publication/confirmation and late signals. Unicode
format identifiers and their UTF-8 reservation boundaries stay covered in the
same helper suite. Synthetic private exception/header/component sentinels must
never appear in diagnostics; a plausible numeric system error does not make its
exception text safe.

Runtime configuration tests check rejected secret-like values without exposing
them in stderr, while retaining status and absence of external work. GUI tests
require View log guidance only for a validated diagnostic and keep the unsafe
log fallback closed. Existing planning/download/media scenarios check advice,
unchanged statuses and absent successful result records. Mutation probes must
detect a missing explanation, a false success or recovery claim, and disclosure
of private data. A mutant's failure counts only when the intended assertion
fires; syntax failures or an unavailable fixture do not qualify the oracle.

The supervised yt-dlp stderr contract intentionally withholds free-form external
text. Recognized errors yield constant categories attributed to yt-dlp; unknown
text yields a controlled privacy diagnostic. GUI failure tests must therefore
assert a useful controlled diagnostic rather than a verbatim mock sentence.
In the failed-download fixture the filter must consume the exact three private
lines and the fallback through EOF, including when output is suppressed.
Close and View log require the generic, unsupported URL, HTTP 403 and fallback
categories in order. The silent-filter control must fail specifically for
missing diagnostics after the input, privacy, phase and status checks pass.
They retain the exact failure status and phase, private retained-log identity,
retention/footer checks, Close and View log behavior, correct viewer target,
absence of private sentinels and absence of success. A mutation that removes the
useful diagnostic must fail the corresponding assertion. Do not add production
exceptions for fixture text. Structured stdout and progress retain their separate
byte/protocol contracts.

Focused boundary checks run through the existing process-supervision suite:

```bash
python3 -B tests/process-supervision-integration.py YtdlpDiagnosticTests YtdlpRealDiagnosticTests
./tests/mock-integration.sh --group gui-state
./tests/mock-integration.sh --group runtime
./tests/real-tools-integration.sh
```

The synthetic checks cover bounded lines/output under a memory ceiling, continued
drainage, descendant-held stderr, filter failure with and without inherited
`errexit`, exact producer status/stdout, and diagnostic writes returning
no count, zero, all but the last byte, or the complete count. Verify the
write receipt, exact emitted bytes and filter status with producers exiting
0 and 23. Also cover
Unicode and control bytes, and HUP/INT/TERM through the engine supervisor.
Use a separate private workspace and process observer per signal. The
observer must find the producer alive before delivery. The producer must
acknowledge the signal after draining its writes. On an eight-second
timeout, retain the original failure and report whether the wrapper exited,
the producer entered and finished its handler and the filter emitted its
limit marker. Before rescue, require no live consumers and no adopted
producer, even a zombie. Retire the private session before the next case.
The process suite also injects `noglob` through `SHELLOPTS` and requires both
entry points and a fresh child shell to find their own procfs stat records.
Set `GLOBIGNORE='*'` before each entry point. Exercise the standalone
sentinel with a Bash startup file that enables `noglob` and `noclobber`
and sets the same ignore list. A successful child must still finish
without a literal procfs pattern keeping the sentinel alive.
Use `BASH_ENV` to enable job control in each new Bash. Count two startup
markers for the standalone command and three for each diagnostic pipeline.
Require the probe to share its immediate parent's process group and return
23 through the supervisor. A missing startup marker must fail the test.
Also check the group of `mv` before the worker takes over. Observe it in
the standalone launches and in the extracted readiness and GUI launchers.
The worker group alone cannot show where the marker was published.
With inherited `noclobber`, verify the engine normalizes an existing result
record and the GUI reopens its private log without losing the worker status.
For each entry point, admit a synthetic request with an inherited exported
`URL` and separately under `allexport`. Require the exact value in the parent
and check that the child receives neither the request nor its parsed host.
Repeat under inherited `xtrace`, with and without `allexport`. Stop tracing
before checking the values in the fixture. The admission itself must never
print the synthetic host in the trace.
The real-tool suite requires the loopback Unsupported URL, Generic identifier
and HTTP reason witnesses for its selected yt-dlp binary, including each pinned
CI matrix version. Raw witness output is inspected in memory only; regression
reports must not copy it. These checks qualify supervised stderr, not every
application output channel or arbitrary third-party executable behavior.

## Workflow syntax qualification

For workflow edits, run the explicit shared validator before full validation:

```bash
./scripts/check-workflows.sh
```

It requires installed actionlint at the exact version in
`scripts/dev-tools/actionlint-pin.env` and ShellCheck. Missing tools or a
mismatched version return 69; invalid workflows return the linter's failure
status. The check never installs or downloads tools. It validates every YAML
workflow and its embedded shell; optional Pyflakes integration stays disabled
because it is not a project dependency.

The Fedora non-root CI job provisions the reviewed Linux archive, checks its
SHA-256 before extracting the executable, and invokes this same script before
the canonical suite. Use that bounded bootstrap procedure when preparing a
local tool, adjusting the reviewed architecture pin if necessary. Merely
matching a version string is not authentication of newly downloaded bytes.
Local fast/full profiles retain their existing dependency contract, so record
this additional command explicitly when changing workflows. A new pin requires
review of the upstream release and archive digests, not only a computed hash.

## Version coherence and release preparation

Ordinary commits, source pushes and PR merges may keep the same coherent
version, including the latest published version. Contributor follow-ups and
formatter/documentation automation do not force a PATCH increment. Source
qualification identifies an exact tree and commit, not just a version number.

Explicit release preparation chooses the target for the changes grouped since
the relevant release. Keep an unpublished target through follow-up corrections
unless the scope calls for a different version. Freeze the final version before
qualifying the candidate to tag; changed contents require the corresponding
new validation. Never reuse a published tag/version/assets for different bytes.

| Version surface | Contract |
| --- | --- |
| `src/download-video.sh` → `VERSION` | Coherent source version; ordinary development may retain a published number |
| `src/install-fedora.sh` → `APP_VERSION`; `test-static.sh` → `EXPECTED_VERSION` | Must equal the source version |
| Development paragraph and manual release commands in both READMEs; leading versioned CHANGELOG and RPM `%changelog` entries | Must identify the same source version |
| RPM `%{project_version}`, source ZIP builder | Derive/validate the requested package version against the engine |
| `EXPECTED_PUBLISHED_VERSION` and README asset references | Describe the latest immutable published version; advance them only after that release exists and has passed the post-publication verification |
| Signed `vX.Y.Z` tag and release preflight | Separately authorized identity, qualified contents and publication prerequisites |

Check local coherence before expensive validation, without Git or network:

```bash
python3 -B scripts/check-push-version.py coherence
```

For an authorized source push, also use the live remote check:

```bash
python3 -B scripts/check-push-version.py check
```

Defaults are `origin` and the current branch; `--remote NAME --branch DESTINATION`
selects another named destination. The check validates coherence and the remote
reference snapshot; no larger version than main, a working branch or a published
tag is required. It neither edits files nor fetches, commits, pushes or tags.
Connection or malformed-reference failures remain failures. The hook inspects
regular Git blobs of the actual pushed commits as data, never candidate code.

Automation uses the following read-only context command:

```bash
python3 -B scripts/check-push-version.py source-context --branch automation/EXACT-BRANCH
```

It binds main, target, current source version and the reference-catalogue SHA-256. Prepare and independent
verify jobs retain this source version. Privileged publishers revalidate the
allowlisted patch and remote identities as data; they execute no candidate
helper. No-op updates create no branch or artificial version entry.

For explicit release planning only:

```bash
python3 -B scripts/check-push-version.py next-version --branch PREPARATION-BRANCH
```

This suggests a PATCH from numeric release tags while
retaining an already newer main version. A working branch's largest version is
not a mandatory increment. This recommendation does not determine the change
scope or authorize publication. The maintainer chooses PATCH/MINOR/MAJOR for
the accumulated changes and verifies the relevant release baseline.

The offline `scripts/release/prepare-source-version.py` helper prepares the seven
source carriers from an explicitly verified published-version floor, date and
reason, with `--target-version` for an explicit choice. Repeating preparation
of the same unpublished target is a no-op. A leading `## Unreleased` changelog
section is promoted into the chosen target with its accumulated notes. The helper preserves published
references and file modes, stages replacements and backups, and rolls back
controlled failures. It is for isolated source trees, not concurrent writers
or a crash-atomic multi-file transaction. It deliberately preserves
`EXPECTED_PUBLISHED_VERSION` and the README asset references: until immutable
publication completes, they continue to describe the previous published
release. After the complete release workflow succeeds,
`scripts/release/update-published-version.py` performs the separately reviewed
post-publication alignment. The signed-tag release preflight remains mandatory.

Enable the additional Git guard once per checkout. First inspect the existing
effective `core.hooksPath` and `pre-push` hook; do not overwrite another hook or
redirect an existing hook setup without preserving its behavior. In a checkout
with no custom hook configuration or pre-push hook, activate this tracked path:

```bash
git config --local core.hooksPath .githooks
```

For assigned pushes to `origin` in `OscarFrog/yt-dlp-aria2-downloader-gui`,
use the fixed maintenance action for the exact branch.

| Branch | Read-only action |
| --- | --- |
| `fix/function-contracts` | `./scripts/git-inspect.sh attest-push` |
| `fix/test-oracle-verdicts` | `./scripts/git-inspect.sh attest-test-oracles` |
| `audit/tests-apres-fusion` | `./scripts/git-inspect.sh attest-test-audit` |
| `audit/fonctions-production` | `./scripts/git-inspect.sh attest-production-audit` |
| `audit/contrats-production` | `./scripts/git-inspect.sh attest-production-contracts` |

Submit each action for explicit review before its first use on a real checkout.
After approval, invoke it without additional arguments from the physical root
of the checkout that will supply the push. Use the same Git configuration and
relevant environment as the proposed push. The action works offline and reports
local source identities and bounded verdicts for the destination and pre-push
hook. It admits the literal canonical GitHub HTTPS URL, with or without the
`.git` suffix. Applicable URL rewrites, transport overrides, split destinations
and unsupported transports require separate review. It relies on ordinary TLS
and the current identity of the repository at GitHub. The receipt describes
local push configuration. It does not establish write access to GitHub.
Repeat it after a change to the source, checkout, hook, Git configuration
or relevant environment. The push retains its own review and pre-push checks.

`.githooks/pre-push` checks the actual commit IDs Git intends to send. Coherent
working-tree edits cannot repair incoherent committed version carriers. It refuses the whole
push before updating remote refs if any source update fails. Pure deletions,
tag-only pushes and no-ops require no source-coherence check. Git tag/release authority
remains separate. Do not use `--no-verify` or alternate hooks paths to skip this
policy. Git does not automatically enable tracked hooks in a fresh clone: repeat
the inspected setup there. This is a local guard, not a GitHub server rule;
remote CI and branch protection remain necessary, including for concurrent
remote changes and writes from clients without this hook.

The hook requires Git, Bash and Python 3.15+, a simple configured remote name
such as `origin`, one identical fetch/push URL and a remote main branch. Split
URLs, multiple push URLs and raw-URL push invocations fail explicitly instead of
checking another repository. The checker avoids copying remote URLs into its
Git subprocess arguments or echoing raw Git errors. Remote reads have a
twenty-second deadline; interruption stops the current Git process group.

Run the behavioral qualification without contacting GitHub:

```bash
python3 -B tests/push-version-integration.py
```

It uses disposable bare repositories and real Git pushes: successive same-version
pushes, unchanged unpublished PR targets, incoherent committed metadata despite
uncommitted repairs, release-tag planning, remote errors and races, split URLs,
data-only parsing, batch rejection, deletions, no-ops, process timeout cleanup,
all seven source carriers, idempotent release preparation, write failures,
interruption and rollback. `test-static.sh` includes it in
both canonical profiles; it explicitly skips Git-dependent cases if Git is
absent from a Git-free source-validation environment. Installed RPM payloads
do not include these contributor tools; source archives contain them.

The automation handoffs have separate behavioral replays, also called by static
validation:

```bash
python3 -B tests/shfmt-version-handoff-integration.py
python3 -B tests/release-docs-integration.py
```

The shfmt replay uses real disposable Git repositories and the pinned formatter,
with controlled upstream and container stubs. It covers unchanged-version preparation,
independent verification, altered bytes, incomplete manifests, no-op runs and
branch creation races. It also covers rejected upstream API/tag/digest responses,
downgrade no-ops, preserved historical or human-edited branches, and main changes
before preparation, verification or publication. A coherent replacement patch with unchanged version and
complete but stale tested-tree digests must fail the actual publisher checksum
step. The release-docs replay executes the actual publisher
shell and inline Python against a simulated API, including large streamed blobs,
fast-forward updates, concurrent refs, ambiguous responses and substituted
paths; preparation no-op uses real Git. Missing Git (and jq for release-docs)
is an explicit skip in archive environments. Canonical shell CI installs both tools.
These tests do not dispatch workflows or establish that GitHub publication ran.

`tests/ci-validation-integration.py` includes independent business oracles for
the mandatory RPM v4/v6 signature qualification step and the release signer's
private-primary-key guard. The latter replays the real workflow shell with fake
GPG/RPM commands: only the contract's `#` primary state reaches `rpmsign`; empty,
malformed and private-material-present states must be refused. No real secret
is used. Removing each protection in a disposable source copy must turn its
corresponding test red.

Inline Python assertion drivers use isolated, bytecode-disabled execution
(`python3 -I -B`) where compatible. The helper mount-boundary negative and doctor
schema negative are also replayed under `PYTHONOPTIMIZE=1` and `2`, proving that
an unsafe mutant or invalid diagnostic cannot silently pass with assertions
disabled by the caller's environment.

In the shfmt bootstrap interruption test, the outer process holds the lock
until the nested runner exits. Start the nested driver with the test session's
original PATH so its mkdir and flock wrappers resolve the real utilities.
Require six distinct session leaders, one flock wrapper receipt per session
on separate pipes, and the first wait-phase receipt. Recheck all six live
identities before delivering HUP, INT or TERM. The receipts establish wrapper
entry, not lock acquisition or a particular point inside communicate. The signal
handler must unwind the active operation before cleanup touches its child.
Check the cleanup receipt, the original signal status and disappearance of
all six leaders separately before releasing the lock. A separate injection during
ordinary cleanup must let the current callback and its successors finish
before propagating the first signal.

## Environment diagnosis

Inspect whether a new workstation, container, or restricted agent environment
can run the hermetic local contract before choosing a validation profile:

```bash
./tests/run-all.sh --doctor
```

This diagnostic does not run a validation suite, install a dependency, populate
the managed shfmt cache, or modify the repository. It checks required commands,
the Fedora Bash 5.3 and Python 3.15 baselines, the Rust qualification tools,
the pinned shfmt/bootstrap contract,
private temporary-directory semantics, IPv4 loopback binding, and readable
Linux `/proc` process metadata. It also reports optional qualification tools,
selected tool versions through time/output-bounded probes, Git/source-archive
state, and a bounded HTTPS probe to GitHub. Git is required when `.git`
metadata is present. External HTTPS remains optional when an exact verified
shfmt binary is already cached; otherwise both a provisionable cache target
and successful HTTPS probe are required for formatter readiness. Any failed
required capability makes the command exit with status `69`.

The doctor integration checks run the actual Python version expression with
synthetic 3.15.0 and 3.14.99 inputs. Check the probe's own exit code (0 and
1 respectively) and require a single detail line with the fixture version.
A traceback after the version must fail the test. Require acceptance at the
minimum and a single required failure below it (doctor exit 69). This tests
the admission rule on the supported interpreter.

For the ready and blocked reports, run the real loopback probe with only
the socket bind replaced. Require one IPv4 stream bind to `127.0.0.1`
on port zero, a private receipt of the allowed or denied call, and the
probe's own exit code (0 or 1). Require a single mandatory loopback result
with the corresponding verdict. These fixtures reserve no port. The
unmocked doctor run checks the actual host capability.

The doctor integration checks require private signal receipts from the
synthetic aria2 version probe. The unbounded writer must encounter a closed
pipe and the stalled producer must receive TERM. An immediate tool failure can
also yield `unavailable`, so that report alone cannot prove either limit.
Start with absent receipts and require exactly one line for each signal.
The stalled Bash producer waits on its own private FIFO with the read builtin.
This keeps trap delivery independent of a foreground child's exit. The runner
owns the FIFO and receipts until its normal or interrupted cleanup.
Reset and unblock the expected signal (PIPE or TERM) only for the bounded
doctor invocation. An inherited ignore or block can prevent the mock's trap
from recording the signal. Preserve the runner's own signal dispositions.

For automation, request the versioned JSON schema:

```bash
./tests/run-all.sh --doctor --json
```

The `ready` field is true exactly when no required check failed. Doctor mode is
exclusive: it cannot be combined with `--fast`, `--full`, `--jobs`, or `--list`.
Passing `--json` without `--doctor` is rejected.

Doctor emits UTF-8 JSON. A string containing malformed UTF-8 bytes, including
a version probe truncated inside a character, appears as a diagnostic prefixed
with `non-UTF-8 bytes (Bash-quoted): ` followed by its ASCII Bash-quoted bytes.
Valid Unicode text keeps its original characters. The detail is for display.
A tool can itself emit text beginning with the same prefix.

Readiness covers those probes, not every qualification prerequisite. The
`private-temp` probe checks creation and cleanup below `${TMPDIR:-/tmp}` and
uses the actual `src/private-aria2-plan.py` descriptor validators in a bounded,
isolated Python process: the leaf must belong to the effective user with mode
0700, and each traversed ancestor must belong to root or the effective user.
Group/world-writable ancestors require sticky protection; symbolic links are
not followed, and the filesystem root has the helper's existing exemption.
The additional checks only read metadata and do not create production roots.
An ownership-remapping sandbox that can create a 0700 directory but fails this
trusted-chain contract now fails the existing required `private-temp` check.
Use a compatible temporary root or an authorized qualifying environment; never
change system permissions or weaken private-path validation to pass diagnosis.
The existing JSON schema, check IDs and readiness/exit-status rules are unchanged.

The procfs probe checks only `/proc/self/cmdline` readability; its message
explicitly leaves pidfd, subreaper, signaling and descendant visibility
unverified until the specialized process-supervision tests run. Other storage
roots, filesystem capabilities, races and later sandbox restrictions may still
prevent qualification. Do not repeat a suite with an unchanged diagnosed
environment failure. Reuse a diagnosis only while its execution environment is
unchanged; another sandbox or agent execution context may have different access.

Before running engine-backed mocks in a new sandbox, check both historical
coordination parents in that same context. A private TMPDIR alone cannot
establish that these paths are usable. Require status zero from each command
separately before proceeding.

```bash
python3 -IB src/private-aria2-plan.py media-local-safe --output-dir /tmp
python3 -IB src/private-aria2-plan.py media-local-safe --output-dir /var/tmp
```

These read-only probes check the parent chains and local filesystems. They
cannot establish that the per-user directories can be created or locked.
If either probe fails, use the authorized native qualification context and
retain the original failure. Do not change directory permissions.

Doctor's clean Git status also excludes ignored local evidence. Static source
checks can inspect those files: keep new audit output outside the checkout,
preserve existing evidence, and qualify the same candidate in a clean worktree
when unrelated generated files interfere. Optional tool presence does not
qualify graphical or privileged tests; follow the specific
[Zenity](#controlled-real-zenity-qualification),
[package](#github-actions) and
[network](#network-destination-regression-and-opt-in-cifs-qualification)
procedures for those environments.

## Complete local test suite

Run from the repository root:

```bash
./tests/run-all.sh
```

The default is intentionally the complete hermetic `full` profile with one
integration suite at a time. It is the complete local contract and gives the
most readable live output. A release additionally requires the real-tools,
distribution packaging, external-version and real Zenity qualifications
documented below. Real Zenity permits a complete manual or autonomous route;
`--full` alone does not claim those environments.

### One verification pass per evidence set

Load `scripts/review/review-evidence.py` from the reviewed tools checkout in a
trusted, isolated Python verifier. It uses only the standard library. The
module refuses direct invocation with status 64. Never import code from
untrusted evidence or pass credentials to the verifier.

```python
import runpy

helpers = runpy.run_path(str(trusted_root / "scripts/review/review-evidence.py"))
report = helpers["full_report"](
    commit=head, tree=tree, lines=full_lines, tasks=expected_phases,
    groups=expected_scenarios, validate=check_terminal,
    actual=(receipt, session), controls=mutations,
)
```

Bind the source hashes, modes, command, tool versions, environment and
attempt first. Verify doctor, launcher status, final success, skips and
cleanup separately. Supply the complete decoded log as lines without their
terminators. Pin the task-to-phase mapping and ordered labels per mock group
from the reviewed selection independently of that log. Each group needs its
own `mock-<group>` integration task. The same label can belong to two groups.
The runner collects all workers before replaying their logs. Any runner
event after the first mock scenario invalidates the report.
Reconcile selection changes before reuse. A conditional skip such as missing
procfs child visibility for `delayed-pgid-publication` prevents a complete
report. Retain the skip and its cause.

The host's `check_terminal(*actual)` must return `None` on success and raise
`ValueError(reason)` on refusal. Supply every planned negative control as
`(unique_label, exact_reason, changed_arguments_tuple)`. Bind the same
immutable, hashable session data to each check, varying only the intended
fault. Two distinct labels cannot reuse the same mutation.
Verify the returned control labels against the plan. Retain the summary,
`events`, `groups` and `negative` together in one private JSON document only
after all checks succeed. Reject a missing or partial document. Keep first
failures, use a fresh pass on reopening and never infer a complete
qualification from the log parser alone.

For a [scan comparison](#compare-detailed-scans), use
`helpers["declaration_pairs"](before["files"], after["files"], path)`
for each changed path in both verified scans. Each declaration pair gives
the old and new zero-based ordinals. Match a name and kind only within a
uniquely matched parent chain. Leave ambiguous siblings, anonymous units,
unpaired owners and changed collectors open. Review `open_before` and
`open_after` separately. Resolve a site's owner through the declaration
pairs before comparing its location. A line match cannot restore an
unmatched owner. Review changes in bodies, callers and dependencies even
when the declaration has a unique successor.

For Bash, also call
`helpers["bash_pairs"](before["files"], after["files"], read_source)`
on the two validated detailed receipts. The trusted callback receives
`"before"` or `"after"` and the selected path. Return exact bytes from that
snapshot. The helper loads only changed, comparable Bash pairs and releases
each pair before the next. Pairs are zero-based site ordinals within the
file, including distinct calls on one line. Review both open lists, added
and removed files, dependency changes and outer conditions separately.
An identical call can have a different guard at the same coordinates.
A unique lexical pair helps locate a site. It grants no review credit.

Run the focused checks with
`python3 -B tests/ci-validation-integration.py ReviewEvidenceTests BashSyntaxTests`
using the pinned shfmt cache described above.

## Fast feedback, timing and concurrency

On a new host or after a VM change, measure CPU affinity and effective
cgroup CPU, memory and process limits inside the actual execution context.
Use the tighter limits and current pressure to size independent work.
Reserve headroom for child processes and time-sensitive observers. Count
nested parallelism. Keep the canonical FULL worker count below and avoid
overlapping timing-sensitive suites. Parallelize independent private
checks with distinct outputs. Use the runner's paired monotonic start and
completion events to rank slow suites. Compare individual scenarios only
when timestamps cover those scenarios on equivalent inputs and settings.
Missing completion leaves the duration unknown. Preserve stress repetitions,
signal ordering, isolation and assertions when testing a scheduling change.

For independent local checks only, use the [trusted helper module](#one-verification-pass-per-evidence-set).
`order, original_ms, proposed_ms = helpers["plan_checks"](timings, workers)`
takes a nonempty ordered mapping of unique job IDs to positive integer
milliseconds and a worker limit from 1 to 4. Validate the complete job list
and equivalent resources first. Give repetitions distinct IDs. Missing or
incomparable samples require the original order. The helper assigns the next
job to the first free worker and keeps the original order unless longest
first reduces the estimate. Measure actual elapsed time separately.
Never use an estimate to alter FULL, CI, deadlines or required coverage.
Use the existing locked observer build cache in `tests/observer_build.py`
under the same verified environment. Keep the Cargo checks and their own
results even on a cache hit.

For a shorter development loop, run the static checks and the integration
suites marked as fast:

```bash
./tests/run-all.sh --fast --jobs 4
```

Run the complete contract with up to four independent integration suites in
parallel:

```bash
./tests/run-all.sh --full --jobs 4
```

For unattended Codex inspection of repository state, use the tracked helper:

```bash
./scripts/git-inspect.sh status
./scripts/git-inspect.sh diff-check
```

Its closed action parser also provides `summary`, `log`, `diff`, `diff-staged`,
and `inventory`. `summary` reports branch/commit/tree identity; `log` reports at
most five commit/parent identities and dates without author or message data.
It accepts no caller-provided Git option, revision, path, helper, or output
filename. The helper has no explicit Codex `allow` rule: it runs under the
ordinary sandbox or baseline policy. Direct Git commands that match a prompt
rule go to the session's configured approval reviewer.

Every static step and integration suite reports its elapsed time. The read-only
shfmt check, static behavioral validation, and four ShellCheck inventories
share the requested job limit. Parallel output is buffered separately and
printed in canonical manifest order, so completion races do not produce
interleaved logs. With four workers, launch the test ShellCheck inventory,
CI validation and Zenity contract checks immediately after starting shfmt
and source validation. Preserve the static manifest order for reporting and
failure selection. Other worker counts retain the original launch order.
The integration manifest starts the latency-dominant signal
and runner suites first. Separate compact start/completion events expose the
already recorded monotonic timestamps and statuses as tasks progress, so an
outer timeout cannot erase the distinction between completed and active tasks.
If both the completion record and the fallback clock are unavailable, the
completion event uses `monotonic_ms=unavailable`. The runner reports the
clock status separately, replays the child log, and continues collecting
the remaining tasks. A child failure takes precedence over a reporting
error. A lost progress or report reader must not interrupt child collection
or cleanup. A failed write fails an otherwise successful phase. If a
diagnostic cannot be written, the original rejection or cleanup status
still applies. Detailed suite logs retain their canonical order. The manifest then
staggers CPU-heavy mocks with wait-heavy suites.
The scheduler immediately reuses a slot when any suite finishes; a short suite
therefore cannot leave a worker idle while an unrelated long suite is still
running. Reports and the first nonzero status remain selected in manifest order
rather than completion order.

The manifest fixtures exercise this rule with two distinct failures per case.
The first task in manifest order waits for its peer's completion record in
the current invocation. Check both statuses exactly once and use the recorded
monotonic milliseconds to prove inverse completion, regardless of report order.
The inverted Python failures use a separate invocation directory. Require the
complete static command inventory, no integration commands and no integration
events. A silent suite launch must still be detected from its argv record.

The Python version, source-archive, CI-proof, automation-handoff, formatter
bootstrap and autonomous Zenity evidence suites are explicit timed tasks in
that same bounded static phase, not serial subprocesses hidden inside the
source-assertion task. Both canonical
profiles execute each family exactly once. Standalone `./test-static.sh` keeps
the complete contract; `./test-static.sh --source-only` intentionally omits
these separately scheduled behavioral suites and is not a qualification profile.

The public static entrypoint keeps the family order, options and version
constants. Its fixed `tests/static/application-contracts.sh` library owns the
engine, GUI and progress source assertions, and is called once in either mode.
The library only defines that family; it receives `SCRIPT_DIR` and the existing
assertion helpers from its caller. It is included in the canonical test and
sourced-shell inventories, so syntax, headers, formatting, ShellCheck and
unchanged caller-state checks apply in Git checkouts and Git-free archives.
The static harness runs the actual entrypoint with unrelated families inert
to reject a missing module, definition, load or call, and a duplicated call.
Skill discovery checks both the reader and the producer before inspecting
any entry. The harness injects a failed producer after one valid path, a
missing terminator, an empty inventory and a failed reader.
Existing standalone/source-only replay and security negative controls remain
separate. This organization adds no task, process supervisor or runtime package
dependency.

Interruption still terminates every supervised validation process group. A
descendant that deliberately creates a new session is outside that
process-group contract. Before signaling, the runner reaps slots whose original
identity has disappeared and authenticates every retained PID/process group
with a child-published Linux start time or a private inherited token. A fatal
signal received before publication uses one state/parent/start-time `/proc`
snapshot of the still-direct launcher instead. A stale numeric PID is therefore
never sufficient signaling authority. The Python session supervisor retains
its token through cancellation until every same-group descendant exits or the
authenticated KILL escalation completes, including when the direct command
removes the token from its own environment and ignores the first signal.

The canonical and repetition executables enable Bash monitor mode to keep
trapped INT on its ordinary handler during foreground-child reaping. The shared
library leaves caller options unchanged. Before starting a command, its Python
supervisor moves from the provisional Bash process group into a dedicated
session with managed signals blocked and the same PID. Group readiness and
signaling require SID to equal PGID as well as the existing identity proof.
Before that transition completes, cancellation signals the authenticated
registered child directly. It does not wait for session readiness or scan for
orphaned group members while that original child still provides authority.
The handoff oracle retains its 0.8-second pending-signal deadline and injects a
slow orphan lookup to prove that unrelated discovery cannot delay delivery to
the known child. Grace-period and final cleanup measurements remain separate.
When Bash dispatches another managed signal inside an active runner signal
handler, the first callback retains its signal and status through startup
deferral or immediate cleanup. The regression observes both callbacks in the
same Bash process; it makes no assumption about kernel delivery order for
signals that have yet to enter a handler.
The runner integration suite qualifies this transition, pending fatal signals,
status/output preservation and rejection of provisional group identity. It
also sends real terminal Ctrl-C during scheduler polling, incomplete identity
handoff and handoff-file removal. In the four-slot terminal poll cases,
hold the other three mock commands under their real supervisors. An
already finished neighbour would cause collection and another launch
before the first poll. Verify the three distinct sibling sessions before
the terminal interrupt and their disappearance afterwards. The version
probe stays outside that barrier. The test verifies the worker's received INT,
descendant shutdown and cleanup after a second Ctrl-C, including an explicitly
handled poll status 130 and the EXIT path that bypasses Bash’s ordinary INT
trap. This regression was first observed on Bash 4.4 and is qualified on
Fedora 45 x86_64 with its native Bash. Failed or missing scheduler polls must preserve their exact
status and clean active children without consuming a nonexistent completion slot.
The runner suite also waits for real children exiting 0 and 17 and refuses group confirmation in
each scheduler. Even under a conditional call, the scheduler must return 70
or 17 respectively before reading the receipt. EXIT must still see the original
slot mapping and warn when cleanup cannot confirm group shutdown.
A confirmed 23 before a retained slot must remain the scheduler result.
The runner fixtures observe an incomplete identity record before releasing its
writer and check the final start tick after the writer exits. A stopped
launcher must be observed in state T before TERM. At the two monitor handoff
barriers, the observed supervisor must match its registered generation and
the group predicate must refuse with status 1 after a positive control.
Ordinary-exit cancellation waits for adoption by the session leader. The
separate FFmpeg fixture checks the initial caller group, mock executable PID
and wait status 143. Startup cases require exact status and cleanup records
and an empty, unchanged private log parent. Failure to write a record must
still allow cleanup and preserve a prior failure or signal.
The ordinary-exit and startup controllers each own one workload at a time.
They require an otherwise childless subreaper and retain the original error
through pipe closure and bounded descendant rescue. Reaching quiescence
through rescue cannot make either case pass. Reaping an already exited
child after a group-wide KILL requires no rescue signal.
The runner reports a failed removal of its log directory and retains the
path for inspection or retry. It checks the device and inode of the parent
and scratch leaf before removal, then verifies the leaf is absent under the
same parent. An identity check that fails just after allocation leaves the
leaf in place and reports its generated basename for recovery under the
selected temporary directory. Its EXIT handler keeps a prior command or signal
status, and reports infrastructure status 70 on cleanup failure after a
successful run. A supervisor that cannot confirm shutdown keeps its logs.
The startup stress records monotonic failure time, barrier states and the
fixture parent/child procfs state before watchdog rescue. A timeout remains a
failure even if that rescue succeeds. The runner signal fixtures close their
shared identity observer before reporting success. The private runner
controllers then remove their temporary directory. Each release is attempted
and its failure remains visible alongside any earlier error.
The run-all signal integration shell fixture checks its private directory
and parent identities before removal. It verifies absence under that same
parent afterwards. Its EXIT trap preserves an earlier controller status and
returns infrastructure status 70 when removal or observation fails after a
successful run. A lost diagnostic reader must preserve that status and any
earlier error. The progress-monitor fixture must still collect the monitor,
remove its scratch directory after collection and report cleanup status 2
if no earlier failure takes precedence. Exercise both EXIT handlers with a
reader and a broken pipe, checking the identity probe and child wait directly.
The GUI progress mock similarly retains
only allowlisted failure categories before removing its private logs; it does
not expose raw requests or replace the original exit status.
Provisional supervision precedes every
foreground command in the registration window. The full-profile signal suite
retains its original time limits; diagnostics also
cover failure to enter the reentrant-signal guard. Its stderr fixture establishes
backpressure with two nonwritable POLLOUT observations after the producer starts
an output larger than the capture pipe. Partial padding writes can exhaust pipe
slots below nominal byte capacity. The identity-checked observation descriptor
is closed before communicate, which must drain every byte and retain status 130;
waiting before draining is rejected. No debugger is required by either profile.
The Bash fixture's descendant writes its PID from the process image that
waits for the signal. An exec after announcing readiness could leave the
observer reading an empty environment from the previous image.
Each signal scenario sets both mock selectors explicitly. Before dispatch,
require distinct live processes carrying the scenario token and verify their
parent-child relationship. The repeated-signal case also requires both to
ignore HUP, INT and TERM before interrupting the runner. Check its own guard
before the second signal and verify both processes are gone before rescue.
Prepare the observer binary before creating the fixtures. On a refusal before
dispatch, ask the runner to retire its own groups and drain stderr for at most
five seconds before forced rescue. This cannot turn the refusal into a pass.
The Bash and Python HUP scenarios each build a private diagnostic copy of the
runner and its supervision library. The tracked runner and remaining scenarios
retain their ordinary execution. The trace selects the expected task before
recording its child so earlier tasks cannot exhaust the event budget. Require
HUP transmission to the already established group and a wait for its leader,
the direct supervisor of the marked command. A signal to that PID alone or a
complete sequence for another active slot must fail. The markers prove that
the child and descendant started, independently of the runner's registration.
For these two HUP cases, rendezvous at the first collection entry after the
marked launch. A private FIFO holds the runner in an interruptible builtin
for at most eight seconds. A timeout or unexpected read fails the case.
Recheck the live pair and the full startup trace through the collecting
supervisor before sending one HUP to the runner. Dispatch can precede
or interrupt the empty-IFS read. Check the kernel field readers separately
with empty and nonstandard IFS so splitting on spaces is deterministic.
The test-runner suite separately exercises startup and foreground poll
signals. For diagnostic replay, if HUP interrupts the runner after
the startup flag is cleared but before the next trace write, require the
same supervisor's observed startup and the cleared flag at trap entry.
Reject a missing or different supervisor, an active flag or a missing startup.
Preserve an earlier identity fault when the trace is also unavailable.
Relative monotonic observations distinguish startup,
deferred-signal replay, signal-guard entry, authenticated transmission and wait
completion without exporting arguments or environment values. Missing or
inaccessible observations remain explicit. These diagnostics do not replace
the ten-second wait, expected status 129, descendant checks or failure verdict;
an instrumented success does not explain a historical timeout.
An unavailable or incomplete trace fails the fixture even when the runner
returns 129. The same canonical suite checks closed parsing, private-sentinel
exclusion, byte/event bounds, source-insertion identity and PID revalidation;
it adds no scheduler task. Bash emits at most 64 ordinary and 16 critical
events, plus one limit marker per class. Trace input is capped at 16 KiB and
the failure report at 32 KiB. Observation errors cannot skip the existing
fixture rescue or replace its initial failure.
After escalation, the monitor test permits at most one second for an original
descendant with an already pending SIGKILL to become a zombie or disappear.
It authenticates PID/start-time around the signal snapshot and sends no extra
signal; a live descendant without pending SIGKILL fails immediately. This
observes the kernel's asynchronous exit, without changing runner timeouts.

The assembled-output real-tool fixture keeps its 60-second execution deadline,
then allows two bounded 20-second cooperative shutdown waits. The second signal
requests the engine's own authenticated escalation; an unconfirmed shutdown
preserves the fixture directory and remains a failure. Runner integration
qualifies timeout, HUP/INT/TERM, signal registration and preservation using the
actual engine supervision functions. Preservation is established before launch;
a capture error during cleanup keeps both that state and the original failure.
Exercise the descriptor error after TERM with a readable diagnostic stream
and with the reader lost at either shutdown warning. Both warnings must be
attempted. Preserve undelivered warnings as exception notes, keeping the
original timeout, command and captured bytes intact.
The fixture driver uses isolated Python
so PYTHONOPTIMIZE cannot silently remove its no-overwrite assertions.
Its isolation mutation must reach a unique, deliberately failing encoder
checkpoint after bypassing the first repeated-output assertion. The positive
control must fail at that exact assertion before any encoder call. An unrelated
setup error or a different checkpoint status cannot qualify the mutation;
later HLS supervision checks remain independently mandatory.

The HLS retry-cancellation case uses a private rendezvous with the fixture HTTP
server: the first unavailable-fragment request receives 404 and the next retry
response remains pending until the test closes the rendezvous. Before TERM,
the oracle requires the actual native-transfer producer and its live,
authenticated session. A request recorded in the HTTP history is insufficient.
The isolated controller acts as a test-only child subreaper and retains
PID/start-time identities and pidfds from launch, including adopted detached
children. It never treats a changed PID identity or unreadable owned process as
proof of termination. Two final observations and stopped identities are
required before releasing the fixture-preservation guard. The engine's Popen
status stays with its owner; orphan collection occurs only after the verdict
and is not evidence of application reaping. The helper is source-only and does
not change the engine, retries, FFmpeg generation or production supervision.
The transient unreadable-identity regression injects a single census refusal
at the authenticated retry. It checks the exact permission exception and
that the observer saw no completed cancellation before the refusal.
Adversarial controls in the existing process-supervision suite cover survivors,
detached orphans, missing or prematurely stopped producers, omitted signals,
late inventories and uncertain or replaced identities, alongside valid
cancellation and foreign-process preservation. These tests retain status 143,
EOF, no-publication and no-survivor requirements.

Before allocating fixtures, the mock entry point registers its own Bash
process as a Linux child subreaper through an isolated Python `prctl`/`exec`
bootstrap. The PID and signal topology stay unchanged, and Bash harvests
terminated orphan descendants instead of depending on the host or container's
PID 1. This does not terminate live descendants or relax engine quiescence:
after losing its leader, the engine requires two matching inventories of group
and session members, with identity revalidation for zombie witnesses. Exercise
both the engine and GUI wrappers with distinct group IDs. Check that each
rejects malformed IDs before observation and forwards the exact probe status.
After ESRCH the shared probe must perform two complete scans for an empty
session and veto cleanup on a live member in another group, even on the second
scan alone, or a read failure. A zombie appearing or disappearing between
scans must stop the check before witness revalidation. A positive probe
with no witness must still veto cleanup. Runner integration includes a
non-reaping outer parent, a no-bootstrap negative control, and live-child,
identity and exit-status checks for this fixture lifecycle.

Literal text assertions distinguish presence, absence and an incomplete
comparison. With Bash `nocasematch` enabled, require both a successful
isolated comparison and an explicit result. Failed setup, an interrupted
comparison or a missing result is a harness error (exit 2). Keep diagnostics
free of the compared text on those paths.

For exact file comparisons and GUI privacy checks, only the reader may
report a difference or absence (1). Bash also returns 1 when a redirection
fails before the reader starts. Set up the streams on an enclosing group,
record the reader status inside it and return 2 on setup failure.
Invoke `assert_file_text_lf` as a simple command with the path, expected
text (one LF is appended), mismatch message and inspection error label.
It distinguishes a byte mismatch from an unavailable observation itself.
`search_mock_diagnostics` reads fixed patterns on stdin without printing
matching data. The gui-state fixture checks matches, differences, missing
inputs and descriptor exhaustion in an isolated Bash child. Check that the
reader starts on missing input and never starts on redirection failure.

Apply the same distinction to the retained diagnostic, its terminal footer
and the installed RPM Fusion refusal. The footer reader reserves internal
status 3 for a byte mismatch. A Python exit of 1 provides no such evidence.
The enclosing assertion reports 1 for a mismatch and 2 for resolution,
setup or reader failure, without printing the inspected bytes.

The mock root is an owned mode-0700 directory held open from allocation to
cleanup. Cleanup requires matching device/inode, owner and mode, traverses from
the retained descriptor, and refuses replaced or unreadable roots. It first
requires process quiescence; a refusal preserves remaining fixtures and turns
nominal success into status 70. The `gui-state` group runs
`tests/fixture-safety-integration.py`, including pre-existing checkout sentinels,
symlink/replacement cases, injected I/O errors and owner signal handling. The
relative-XDG probe creates no directories in the source checkout. This does not
claim an atomic delete against arbitrary hostile writers sharing the same UID;
the final empty-root removal retains a documented name check/use window.

For engine groups that retain local media after simulated network failures,
select the local disk parent with the private-root probe using the temporary
directory first and /var/tmp as fallback. Give each retention case a fresh
0700 cache inside the owned root. Keep the fixture home and runtime private
even under umask 002. Require extraction and native replay,
plus an intervening aria2 transfer only for direct HTTP.
Discover the workspace from that cache and compare it with the plan,
transfer and recovery records before inspecting retained files.
Diagnostics and recorded paths never authorize recursive deletion. Only
the descriptor-bound mock root cleanup removes these fixtures.

The Git-free dispatch control places its cases on admitted local disk.
For `all`, `engine` and `engine-network` expect the fixture directly inside
the private application directory below that case. Verify that only an
empty, user-owned 0700 directory and the expected phase log remain.
Other groups must create their fixture directly in the case. In both
layouts check the open root descriptor, exact phase order, exit status
and cleanup. Informational and rejected invocations leave no phase log.

In both CLI leader-exit scenarios the mock descendant installs its signal
handlers before publishing its PID. It closes the complete newline-terminated
record before renaming it into place in the private root. The first sighting
of the file allows an immediate read. It does not prove that the parent has
exited or that a subsequent signal reached the descendant.

The foreground-group tests also read a PID as soon as the marker appears.
The delayed mv fixture publishes its own PID with a same-directory rename
before waiting for the release marker or delay. The worker's actual PGID
publication stays blocked during that wait.

For the blocked FFmpeg, delayed mv, Zenity and long download TERM cases,
require exactly the four ASCII bytes `TERM`. The yt-dlp and aria2 workers
record the signal received by the handler. For the final aria2 diagnostic,
record it only after flushing the pipe. Verify worker delivery independently
of the parent status on CLI termination, staging replacement, progress
errors, blocked dialogs and cancellation. The FFmpeg and mv doubles also
record INT separately and exit 130 for INT or 143 for TERM. A missing or
empty receipt cannot establish delivery. Check their actual traps with
the fixture safety suite. A failed write of a refusal diagnostic to stderr
must preserve the selected exit status in the command doubles and GUI
timeout wrapper. The same fixture checks that the RPM signature harness
keeps refusal status 65 for invalid arguments and a missing input, including
a full diagnostic sink and a pipe without readers. Neither case prepares
signers or packages. After each FFmpeg refusal, require a successful listing
of the private directory. Neither the rejected relative output nor the missing
parent may exist, even as a dangling link. With a broken stderr, require
the same stdout bytes as for an ordinary refusal, including the first
progress record when expected. A failed stdout probe may itself produce
a shell diagnostic on stderr. Required test data on stdout, including
injected URLs and log-boundary payloads, must still be written successfully.
In `gui-state`, the sed double checks the raw snapshot before redaction.
Require one complete synthetic URL line and the injected sanitizer exit 75
before accepting the safe fallback with worker status 7. For the 8 MiB case,
verify the cut inside the first URL and the intact second URL before checking
the viewer bytes against the sole private publication. Each case uses fresh
state and requires exactly one status receipt. A missing input, missing
receipt or unobservable dialog log cannot establish confidentiality.
For all three unpublishable payloads, keep the fake worker alive until
the progress dialog writes a fresh, nonempty readiness file. Fail the
fixture if the bounded wait expires. Early worker exits have a separate
startup diagnostic and cannot establish the normal failure dialog.
Require the exact five whitespace bytes, the
oversized single-line suffix followed by an empty redaction input, or
exactly 8 MiB with only the first byte nonblank. The last case must reach
the second content check after reserving the footer. The other two must
fail the initial content check. Check the real grep results in order.
The empty truncated line needs no search, whitespace returns 1, and
the payload with a leading nonblank byte returns 0 then 1. A read
failure or skipped second search cannot substitute for a no-match.

In `engine-core`, check the version banner of the invoked `src/download-video.sh`
on both channels, regardless of an inherited `SCRIPT_NAME`. Machine progress
belongs on stdout and the human banners belong on stderr.
In the coordination suite, run the engine directly for help and version.
Require success on ordinary stdout and failure on closed or full stdout
without moving the requested text to stderr. After simulated publication,
check the exact completion notice on the appropriate channel. With that
channel full or lacking a reader, require success, intact media and receipt,
and removal of the readiness file by EXIT cleanup. Compare the PIPE
disposition before and after the notice. Inject TERM to the engine alone
at the ordinary write and require status 143 without crossing the write
barrier. The same receipt, media and cleanup checks apply. Require silent
stderr for the ordinary notice, even on a failed write. Check that the CONT
handler used during supervision is retired for this last stdout write.
The timed FFprobe tests must still exercise the original escalation handler.

The two `engine-core` PLAN filter failures require separate EXIT receipts
from the mocked producer (0 then 23) and diagnostic filter (75 in each
case). Require one PLAN attempt, both failure lines on stderr, engine
status 75 and no POST activity. These cases check failure propagation
with a substituted filter. They do not execute its Python classifier.

For FFprobe tail packets use the selected stream's explicit DTS, then a
generic DTS, then that stream's effective PTS. Empty overrides select the
next fallback. These are decimal strings in seconds.

Mock process observation uses an exact inherited fixture token plus observed
ancestry, including exec/new-session orphans without path arguments. Known
identities with unreadable procfs attributes remain indeterminate and fail the
verdict; marker misses cannot erase a retained identity. Rescue is separate
from the verdict and uses revalidated pidfds. The independent observer also
supplies test-only token predicates to runner cancellation fixtures; production
supervision does not import this test module. A never-observed orphan that has
removed its token remains outside this attribution guarantee.

The bounded mock shutdown assertion pins its roots and admitted generations
in one observer. Sample up to 50 times, waiting 100 ms only between live
polls. After a nonempty result, confirm the first empty census immediately
even at the bound, since retirement can free a PID for a new descendant.
Recheck detached blockers on each pass. Never repeat a refused observation.
Keep the last positive sample separately for fresh authentication during
rescue if a later check fails. Verify this handoff, replacement children,
refused registration, quiescence and confirmation in the runner fixture.

The live worker and orphan checks each require exactly one matching PID
line. Preserve duplicate lines when comparing results because rescue visits
each published identity. Foreign and reaped witnesses must yield no lines.
The orphan fixture starts with a childless subreaper. Before the
scan it must collect the launcher and establish live adoption, a new session
and the actual sleep executable independently of the PID announcement.
After the scan it requires the child's TERM status. Bound cleanup, including
failure before PID publication. A rescued child cannot satisfy the verdict
and a secondary error must preserve the initial failure.

CI records the generations authenticated at launch, at private consumer
barriers and through observed child links. The terminal record's live and URL
fields cover this measured set. They are not an exhaustive history of forks
or arguments. The shared-destination artifact records this scope as
`authenticated-consumers` in its closed `fixture-tools.log` record. Owners verify wait statuses and resource release separately.

For the native autonomous campaign the launcher creates 18 fresh delegated
cgroup v2 leaves named for the trial labels, including the two-digit race
suffixes 00 through 09. It binds each leaf's cgroup.procs and cgroup.events
read-only at /qualification/trials/LABEL/members and /qualification/trials/LABEL/events.
On standard input it passes one Unix SOCK_SEQPACKET message containing the
space-separated ASCII labels in matrix order and their write-only cgroup.procs
descriptors via SCM_RIGHTS. The harness checks descriptor identities, protects
them from same-user inspection, and passes only the current admission to
the pre-exec GUI wrapper. The wrapper closes the descriptor before acknowledging
enrollment. Every trial records its own final inventory and populated flag
before rescue and closes its observer before the next launch. The worker keeps
a cleanup callback available from launch through final observation. Once the
watcher starts, this callback takes over the startup resources before a stop
can release them. The startup regression observes an owned child already
running at handoff and checks its collection before the fixture's own rescue.
A failed construction stops any acquired sampler before its observer and
result are retired. A stop can interrupt the terminal sample. Once mandatory
child cleanup and witness
release have begun, the worker finishes them and reports the stop. A later
release error retains its own phase and errno. The global
verdict rereads the saved records. The cumulative argv_exit_gaps count records
argument reads lost to authenticated exits. Command-interface privacy tests
and actual URL observations remain independent of that count.

The optional `--synchronized-samples` route requires `--isolated-trials`
and an external launcher serving only its own fresh delegated leaves.
Report this as an instrumented campaign. Stopping a leaf during a native
sample changes scheduling. The default observer remains passive. Neither
route can recover an earlier lost read or cover the time between samples.

For this mode prefix the admission packet with ASCII `S1 ` and append one
connected unnamed AF_UNIX SOCK_SEQPACKET endpoint for each label in the
same order as the member FDs. Forward only the current pair to a worker.
Keep the socket with the driver until its terminal sample. Only the
membership FD goes to the enrollment wrapper. Mounts remain read-only.
The host alone controls cgroup.freeze, outside the group being measured.
Bind each endpoint to the original leaf before admission. Do not select
paths, processes or operations from arbitrary request data.

* Each request is a single ASCII packet of six fields separated by one
  space, without a newline. Send F, label, device, member inode, event
  inode and a fresh 32-digit lowercase hexadecimal nonce. Use decimal
  identifiers. Send T with the same ticket to release. Require exact
  echoes, independent checks of frozen 0, 1, 1 and 0 in cgroup.events
  before, around and after the sample, and the same original leaf.
* On F the launcher verifies the fixed endpoint and identity, freezes
  that leaf and waits for confirmation before replying. Require T within
  one second of starting the transaction. Revoke further requests on
  disconnect, timeout, malformed data or error. Always thaw in cleanup,
  even on an uncertain write. Confirm thaw before replying to T. Use
  bounded transitions and independent cleanup on launcher failure.
  An unconfirmed release or controller failure vetoes qualification.
* Serialize sampling and external gestures, signals and transfer release.
  Do not hold the lock while waiting for an application response. In
  synchronized mode the 20-second HTTP wait starts after the bounded
  15-second window lookup, which includes instrumented startup. Passive
  mode keeps the original order. Both require the original window at
  the active HTTP barrier and revalidate it before input. End sampling
  with a socket write shutdown and require EOF and thaw before rescue.
* Save the sample ordinal and observer interval in monotonic nanoseconds in each topology
  record. Check all intervals, freshness, URL findings, zero missing
  argument reads, the terminal row, and the host transaction journal.
  Preserve the first failure if release also fails. A clean rescue still
  cannot supply an application result or a privacy verdict.

### Rust qualification

Apply the [Rust policy](RUST_STYLE.md) when changing a crate or its protocol.
Build or check the observer on Fedora 45 x86_64 with the distribution's
`rust`, `cargo`, `gcc`, `rustfmt` and `clippy` packages:

```bash
python3 -IB tests/observer_build.py --check
```

The helper builds from the checkout or extracted source ZIP. Cargo uses the
tracked lockfile, offline mode and the distribution toolchain. There are no
third-party crates. The executable lives in a per-user private temporary
cache keyed by Rust sources and toolchain identity. Fixture sessions reuse
it across private HOME directories. Cargo and its children use umask 077
even when the caller uses 002. Keep the executable admission checks on
both cold and cached builds. The check also runs rustfmt, Clippy and
release-mode Cargo tests. Clippy checks all targets with warnings denied. The
manifest sets the supported compiler floor and the unsafe-code lints. Record
the Fedora package and compiler versions when qualifying a floor change.
Rust is a development and qualification dependency.

### Private aria2 plan scenarios

To rerun one Bash scenario during development, list the accepted function
names and select exactly one of them.

```bash
./tests/private-aria2-plan-integration.sh --list
./tests/private-aria2-plan-integration.sh --case test_private_hls_live_admission
```

A focused run reports only that scenario's result. It skips the separate
Python coordination suite. An unknown name or invalid argument list returns
64 before the test workspace is created. Run the script without arguments
for the complete suite in its original order, as FAST and FULL do.

### Mock suite groups

The runtime compatibility group drives synthetic newer tool versions through
direct transfer, a structured probe and final publication. This complements
the real Fedora media checks. It does not certify future package releases.

The complete mock contract is divided into nine isolated scheduler suites
(`engine-core`, `engine-hls`, `engine-staging`, `engine-network`, `gui-progress`, `gui-state`,
`signals`, `runtime-compat`, and `runtime-validation`) so `run-all.sh --jobs N`
can schedule its hermetic scenarios concurrently. The `engine`, `gui`, and
`runtime` groups remain convenient aggregates of their respective subgroups,
and running the mock script without an option still executes every scenario in
the historical order. A single group can be targeted while developing:

```bash
./tests/mock-integration.sh --group gui-progress
```

Use `./tests/mock-integration.sh --list-groups` to list the accepted group
names. These groups use independent temporary homes, output directories, and
mock binaries when the top-level runner executes them concurrently.

The compatible entry point owns argument parsing, the PID-preserving subreaper
bootstrap, private paths, traps and final cross-domain dispatch. Its sourced
libraries declare caller-owned globals without assigning values and define
functions without changing shell state:

| Library under `tests/lib/` | Scenarios and shared responsibilities |
| --- | --- |
| `mock-fixtures.sh` | Explicit creation of command doubles and the private instrumented engine before HOME/PATH changes |
| `mock-common.sh` | Argument/log assertions, process observation, cleanup ownership and isolated environment initialization |
| `mock-engine.sh` | `engine-core`, `engine-hls`, `engine-staging`, `engine-network` and the ordered `engine` aggregate |
| `mock-gui.sh` | `gui-progress`, `gui-state` and the ordered `gui` aggregate |
| `mock-signals.sh` | Process-supervision suite, CLI/GUI registration, cancellation, descendant and pre-env observer controls |
| `mock-runtime.sh` | `runtime-compat`, `runtime-validation` and the historical interleaved `runtime` aggregate |

The `test_mock_*` functions retain their assertions and parameterized cases.
For mock engine and FFprobe refusals, tail truncation and the staging crash,
check an absent result name relative to the retained parent descriptor.
A dangling symlink occupies the name. An inaccessible or replaced parent is
an observation error. For valid A/V tail skew, require the exact result
path and one LF in a regular record, plus nonempty regular media at that
path. Neither name may be a symlink.

The yt-dlp double records an `isolated` pass when it receives
`--ffmpeg-location`. For HLS, require that pass before the media pass, without
any option that needs FFmpeg. The media pass must find the transferred file and
owns the result record. With `MOCK_ISOLATED_EXIT_STATUS=1` the double reports
that FFmpeg is missing. Require status 1, `YTDLP_FFMPEG_REFUSED`, no media
pass, no FFmpeg launch and no result.

When a mock Zenity question, information dialog or text viewer must not
open, remove its captures before the action and check that each name stays
absent under the retained test root. Include the viewer content copy.
Even an empty capture can indicate that redirection
succeeded before the writer failed. Keep this separate from controls that
intentionally pre-create an empty log and check its identity.

For the oversized file-chooser diagnostic, require a readable regular copy
after the viewer exits. Reject symbolic links before comparing the size and
redaction evidence. A dangling link at the original diagnostic name still
counts as a cleanup failure.

Shared file assertions accept a relative filename of `-`. Whole-line
assertions take one LF-free expected value, including an empty value. Only LF
separates records in the file. A last record may end at EOF.

For each immediate mock cancellation, arm a dialog EXIT receipt only
after the readiness wait and jitter succeed. Require exactly one status 1
in a fresh private file, including for network mocks and after confirmed
result publication. An earlier command can also fail with status 1.
After the result link succeeds, require its publication receipt, one
completion message naming the physical output path, a nonempty regular file
at that path without following a symlink, and no cancellation info log.
Repeat with video ending before the expected audio end. Both cases must
preserve the exact media bytes. Only the video case must include the
warning about the unverified final frames in the completion message.
Check the simulated monitor exit (141)
and the dialog exit after progress EOF (1) in separate, freshly emptied
private receipts. Each must contain exactly one line. The GUI must return
130 for explicit cancellation and 0 with fresh, nonempty media for a late
cancel. The simulated monitor status does not establish signal delivery.

In the coordination suite, refuse an unavailable progress channel before
launching either child. Also deny the write end of a readable FIFO under
an unprivileged account in both normal and POSIX modes. Reject missing
paths, regular files and links.
Require shutdown before the channel diagnostic and no pending registration.
An uncertain stop must retain the worker for EXIT instead of opening a
dialog. For an admitted FIFO, close it after 100 and make the
dialog acknowledge EOF. Release the producer for natural statuses 0 and 42,
then withhold release and require observed TERM and a technical failure.
Repeat with the first post-dialog pause rejected. Require exactly one
attempted pause before shutdown and the same failure. Leave the shutdown
timers and the monitor's own delays untouched. In the successful case,
verify that the dialog diagnostic reaches only its own file.
For status 42, supply a saved file and a result record. Leave both absent
for the stalled monitor. In each failure case, require status 1 and advice
to check the destination before retrying. Verify the saved bytes survive.
The fixture's fallback exit must never stand in for observed shutdown.
After a stalled monitor, refuse worker shutdown. After a failed pause,
confirm it. Require the same monitor diagnostic in both cases and warn
of a possibly active download only in the first, before destination advice.
For progress dialog status 42, vary monitor and worker shutdown separately.
Only a worker shutdown refusal adds this notice. Keep the existing Cancel
and Zenity timeout messages when worker shutdown is unconfirmed.
After a normal dialog and monitor exit, let the worker wait expire with
a saved file and a result record. Test both outcomes of the fallback stop.
Require status 1 and destination advice in both cases. Only a failed stop
adds the active download notice. Keep the file and result record intact.

In the runtime dependency scenarios, use a private destination and verify
each refusal diagnostic. For unavailable and unsupported Deno cases,
also require one exact version-probe receipt with the exit status and
version (empty on status 127). With Deno unavailable, verify that generic
PLAN and POST receive no JavaScript runtime selection. Keep the PLAN,
POST and aria2 logs pinned across consecutive refusals and check them
before resetting any of them.

The GUI profile double reserves status 73 for the intentional stop after
argument validation and before PLAN. Both mode probes and both NUL-delimited
writes must succeed, even if they emitted the expected bytes. A failure at
any of these four steps stops the double with status 74. The caller also
checks the argument vector, all eleven acknowledgement fields, the absence
of transport activity and the removal of the private session.

For the audio engine POST and the engine and GUI aria2 captures, check each
recorded argument for HTTP and HTTPS prefixes anywhere in its bytes, in any
ASCII letter case. A match fails with a fixed message that omits the argument
vector. These checks cover the captured calls only, including the last
recorded aria2 transfer. They do not sample every process.

The yt-dlp option assertions read the NUL-delimited arguments from the capture
selected by each scenario. The PLAN capture supplies the output template.
The POST capture supplies the admitted replay filename. The reader accounts for option
operands, the end of options, overrides, and phase or protocol scopes. For
the two metadata fields cleared before embedding, later admitted actions must
preserve the empty value. An option or transformation outside the fixture's
supported syntax produces a test error.

Under a sticky shared parent (1777), check that aria2 stages the transfer
inside the private destination and leaves no staging entry there.

In a local setgid destination (2755), check the direct aria2 input and
staging path, then the native audio output template and unchanged empty
aria2 log. Both transfers must publish the media, preserve the destination
mode and remove the private staging directory without a warning.

The crash/residue scenario shares one dedicated destination for its crash,
conflicting retry and independent-media control; its active checkpoint cannot
contaminate unrelated scenarios. A conflicting retry must reach planning once,
exit 75 for the active checkpoint and leave both transfer receipts empty.
The isolated `engine-staging` group additionally
runs the existing internal-record cleanup case against the normal fixture output
after that crash. This checks their composition without repeating the engine
campaign. The aggregates already reach this same case in the network sequence.
The `engine` aggregate orders core, HLS, staging and network; `gui` orders
progress then state. The `runtime` aggregate retains its original interleaving
of compatibility and validation scenarios rather than concatenating subgroups.
The default order remains engine, GUI, signals and runtime; explicit
`stress-signals` adds network-signal and runtime-progress-error cases after the
signal group. Runner integration executes the real entry point with inert
scenario bodies against an independent ordered manifest, including first-error
and signal propagation, shared initialization and cleanup in a Git-free copy.
It also checks that loading the libraries leaves options, traps, umask,
working directory, HOME and PATH unchanged.

Fixture initialization remains shared and unconditional. Command doubles are
multimode: GUI scenarios exercise engine transports, runtime validation uses
Zenity, and signal scenarios use the engine/runtime and network fixtures.
The private engine's counted source probes retain the precise post-handler
readiness transition; function-only production copies still depend on the
statically checked final `main` invocation. The extraction does not add a
production test hook or claim an initialization performance improvement.

List the integration manifest and fast-profile membership without running any
validation:

```bash
./tests/run-all.sh --list
```

`YTDLP_ARIA2_TEST_JOBS` supplies the default concurrency when `--jobs` is not
provided. Values are restricted to `1..32`. The fast profile is a developer
convenience, not a substitute for the complete suite before review or release.

Independent stability repetitions use the same bounded process supervision:

```bash
./tests/repeat-qualification.sh \
  --label 'HLS duration iteration' --runs 3 --jobs 3 -- \
  bash ./tests/hls-remux-duration-integration.sh
```

Each repetition receives an isolated log and its output is replayed in numeric
order. The first child failure is preserved after every active child has been
reaped, even if a report reader closes its pipe. A reporting error alone
must still fail the run. `YTDLP_ARIA2_REPEAT_JOBS` can lower the default concurrency on a small
machine. Use this helper only when repetitions own separate temporary state;
tests that intentionally share one server, lock, or accounting log remain
sequential internally.

## Shell formatting

The project pins the upstream `mvdan/sh` `shfmt` release and its Linux
amd64 SHA-256 digest in `scripts/dev-tools/shfmt-pin.env`.
The bootstrap and the local doctor require one assignment per key.
They validate the entire value after the first `=`, including any trailing
separator. Blank lines and lines starting with `#` are ignored. The last
assignment can end at EOF without a newline. The Bash syntax collector also
counts empty or malformed digest entries when checking for duplicates.

Check formatting without modifying files:

```bash
./scripts/check-shell-format.sh
```

Apply the canonical format:

```bash
./scripts/format-shell.sh
```

Both commands apply to the entire shell inventory. They and the formatter
bootstrap reject arguments with status 64 before reading inputs or fetching
tools. This also prevents a filename or `--help` from starting a full rewrite.

The bootstrap suite invokes both commands by relative path with a trailing
newline in the project directory name. A recording formatter checks the
physical working directory, mode, flags and inventory with an empty,
current-directory or competing `CDPATH`.

The project contract is `shfmt -i 4 -ci -bn`, with simplification disabled.
`tests/run-all.sh` performs the non-mutating check automatically. If the
pinned upstream binary is absent from the local managed tool directory, the
bootstrap downloads the exact GitHub release asset and verifies its SHA-256
before execution.

The formatter bootstrap and both Deno qualification steps include refused
connections in curl's existing three retries. Their fixtures check the actual
arguments. Persistent failures still stop provisioning. Digest and version
checks run outside the retry loop. A failed checkout happens earlier and
requires separate diagnosis before rerunning a workflow.

The bootstrap test makes `sha256sum` print the pinned digest and exit 74.
Both cache probes must refuse execution and preserve the entry without a
download. Post-install verification must remove the new entry before use.

The manually started `.github/workflows/shfmt-update.yml` workflow detects a newer
stable upstream release, preserves the source version while
executing the candidate formatter, updates the pin/checksums, reformats all
canonical shell files, runs the complete validation suite, and prepares a
dedicated update branch for a maintainer-opened pull request. Both formatting
and complete validation execute the candidate inside containers without network
or host credentials. The candidate image sets the formatter's mode to `0555`
explicitly: copying it into a private host build context under `umask 077`
must not prevent the non-root container user from executing it. Static mutation
tests protect that mode and each container's non-root execution.
Validation mounts the source read-only and cannot access
the host handoff. The synthetic multi-instance worker uses its private fixture as
`HOME` even if the container UID has no account entry.
The verifier destroys its container before rechecking the
canonical tree and producing the data-only handoff. Canonical comparison uses
the clean immutable source as its baseline; only the pin and canonical shell
files may change, and their source-version declarations must remain unchanged. Only the final publisher receives repository
content write permission; it has no pull-request permission. An existing branch
for the same base and upstream pin is preserved without another source push;
a conflicting branch or raced reference causes refusal instead of replacement.

See `SHELL_STYLE.md` for the complete permanent shell-style contract.

## Bash syntax

The canonical inventory is centralized in `tests/lib/project-files.sh`:

```bash
source ./tests/lib/project-files.sh
for file in "${ALL_SHELL_FILES[@]}"; do
    bash -n -- "${file}"
done
```

`SOURCED_SHELL_FILES` and `NO_ERREXIT_SHELL_FILES` make the permitted startup
option models explicit. `test-static.sh` verifies that those classifications
remain inside the canonical inventory and that every executable begins with an
approved top-level `set` declaration. Installed production and cleanup helpers
target GNU Bash 5.3 or newer. The Fedora checkout jobs exercise the native system Bash and Python, including restricted PATH and absolute-path fixtures.

## ShellCheck

```bash
source ./tests/lib/project-files.sh
shellcheck -x -o all -- "${ALL_SHELL_FILES[@]}"
```

For a focused check before FULL, keep `-x -o all --` and narrow only the
file list. Include the sourcing entry points of each changed library.
Conditional callers can alter `errexit` inside a sourced function even
when the library alone has no diagnostics.

ShellCheck is intentionally taken from the Fedora 45
environments rather than pinned by the repository. The `-o all` contract means
new optional diagnostics become enforced when those environments update; fix
the construct or review an explicit policy change instead of silently retaining
an older warning set.

The mechanically testable parts of the comment contract are enforced by
`test-static.sh` (canonical headers and rejection of historical patch/audit
labels). The quality and accuracy of rationale/API prose remain review
requirements rather than brittle regex policy.

## Covered behavior

The automated suite checks, among other things:

- shell-comment policy: preserve ShellCheck directives and non-obvious
  rationale, use durable `Scenario`, `Mutation test`, `Regression guard`,
  `Negative control`, and `Positive controls` labels in tests, and reject
  permanent `PATCH`/`AUD` labels;
- development-version coherence across active scripts, documentation and
  release-workflow surfaces, plus a separate documentation pin for the exact
  RPM and ZIP names of the latest published release, while keeping
  historical CHANGELOG entries exempt;
- standardized Bash headers on every canonical shell script, including the canonical interpreter line, an SPDX MIT tag, project name, repository-relative file name and purpose;
- argument validation, terminal `--`, and exactly one URL per run;
- preservation of URLs containing shell metacharacters;
- a failed runtime attestation allocation must preserve a named bystander
  and stop before managed preparation, even when the allocator emits a path;
- private request admission with and without a final newline, name replacement
  after descriptor admission, a witnessed read failure after a usable prefix
  and refusal of missing Python, short input, a lost record terminator or an
  extra line before runtime preparation;
- rejection of raw URL control bytes while preserving Unicode and percent
  escapes; byte-oriented redaction of malformed UTF-8 diagnostic URL tokens;
- graceful-signal deferral during private result-record creation, including
  repeated signals and preservation of a replaced record inode. In POSIX
  mode, replace the external result record with a directory after identifying
  the file and before opening it. Check deferred TERM, the open error,
  status 143, intact replacement, no publication and metadata cleanup;
- HUP/INT/TERM during staging/remux allocation, permissions, identity, descriptor
  and marker registration, with authenticated cleanup before transport starts
  and conservative preservation after acquisition failures or replacement.
  Reject failed or malformed remux allocations and unsafe neighboring files before
  chmod or FFmpeg. Preserve their bytes, identities and the workspace on
  refusal, including a deferred TERM during allocation.
  In POSIX mode, move the identified remux file and replace it with a directory
  before opening it. Check deferred HUP, the open error, status 129, the
  original inode, the replacement directory and the repaired source.
  Directory replacement between descriptor open and path-identity capture must
  not grant deletion authority for metadata, media workspaces or aria2 staging.
  Require the specific identity error and status, a non-symlink directory
  at the original-directory path, exactly one matching replacement under
  the expected parent and an exact created-path receipt. Its regular,
  non-symlink plan must retain the original bytes, including the final LF.
  Report a missing or changed replacement before the next case can fail;
- preservation of active temporary files and the original requested exit status
  when bounded worker shutdown cannot be confirmed; after admission the engine
  stays alive holding historical and fine reservation FDs until consumers stop,
  including consumers that closed all inherited lock descriptors;
- aria2 diagnostic filters drain the producer's final cancellation message
  before closing, while unexpected redaction failures remain fatal;
- the result normalization and failed-transfer mocks compare the original
  record byte for byte before the engine can rewrite or discard it. Require
  one successful comparison as well as the final path or its absence;
- the mock plan failure requires the exact private extractor line at the
  yt-dlp filter input, two complete withheld diagnostics, the planning context
  and status 1. The test-only filter emits a constant receipt immediately
  after reading that line. Never print captured data on a failed assertion;
- GUI trimming of surrounding spaces only after rejecting raw controls.
  Compare URL entry under inherited nocasematch with the engine's positional
  input in C and C.UTF-8. Require the exact Unicode and percent-encoded value
  on success, the original dialog locale, and an unchanged output variable
  on refusal. Check both schemes, mixed spacing, EM SPACE inside the URL,
  line breaks, BEL, TAB and uppercase scheme rejection. Preserve extra LF
  bytes from the entry capture for validation and check cleanup on each path;
- exact GUI YouTube-host classification and false-domain rejection, with exactly
  HLS/Firefox video plus audio for YouTube and complete video plus audio for
  other hosts; one compatible default selection and persistence for each saved
  profile, including missing or invalid preferences;
- unchanged progress messages, percentage, speed and ETA with or without the
  local-storage event; storage diagnostics remain in the log, while the final
  destination-copy phase stays visible;
- exact Zenity output for bounded native and aria2 speeds and ETAs, including
  zeroes, presentation spaces, unknown values and independent rejection of
  embedded controls, delimiters and private text without a diagnostic echo;
- native-audio selection with `ba/b`, `best`, and quality `0`;
- absence of forced MP3, M4A, or Opus output formats;
- MKV video selection without forced re-encoding;
- structured yt-dlp planning and progress records, aria2c console fallback,
  exact byte-weighted progress, the bounded 80/20 fallback for an explicit
  two-stream video/audio plan with incomplete totals, monotonic transition
  between those models, fragment progress, unknown-size animation, exact
  private-direct transfer-count preallocation, and protection against
  pre-download `MetadataParser` hooks being misclassified as final post-processing;
- separate video/audio transfers, direct audio, HLS, DASH, merge, remux,
  extraction, late progress, and error paths;
- with one component still empty, check a reduced byte estimate, native
  completion without counters, a percentage without completion, and excess
  native and aria2 counters. Check the component label and the aggregate
  gauge independently. No excess can count toward the other component.
  Without an aria2 video plan, check the first component at 99% and 100%,
  a late two-item plan and two unequal sizes without a plan. Exact byte
  weighting needs a known total for each expected item. Check fractional
  aria2 sizes, saturation at the byte limit and rejection of an oversized
  whole part before conversion.
- late native, exact Unicode and count-only plans bind prior observations to
  component positions. Replay a completion across an invalid aria2 count and
  a V2 count mismatch. Neither may advance another slot.
  A previously observed ID dropped by a late native plan must not claim a
  new slot when it finishes. Mixed GIDs, byte totals, repeated and conflicting plans
  exercise stable numbering and weighting. With Bash `nocasematch` both on
  and off, compare the complete output for an unselected case variant,
  distinct IDs differing only in case, and an incorrectly cased speed unit;
- verification that a local transfer reaching 100% does not complete the global
  operation and that global 100% appears only after final-result publication.
  Live gauge snapshots compare decimal readings in 0..100. Leading zeros
  change neither the maximum nor the number of distinct readings. An empty
  gauge has no maximum. A malformed reading invalidates the snapshot.
  The progress-monitor test pins the monitor's append-only capture and records
  byte counts on either side of publication before stopping its worker. A
  completion record between those counts has indeterminate order. The terminal
  oracle rejects incomplete lines, invalid percentages, regressions and a
  completion percentage or success message from an incomplete download.
  Run the monitor with normal and inherited ignored SIGPIPE. Check the
  exact capture, a closed reader (0), and both `/dev/full` and a saturated
  nonblocking pipe with its reader still open (74). Confirm saturation
  before launch and require the specific output diagnostic on failure;
- in the coordination suite, interrupt the monitor alone from its foreground
  idle timer with HUP, INT and TERM. Confirm the parent is still alive through
  the pause, standard streams are isolated and log descriptor 3 is absent.
  Require statuses 129, 130 and 143, exactly one pause and no completion.
  Independently fail that pause with 37 and check the diagnostic and status.
  The accelerated monitor in the parsing suite still changes only the delay;
- deletion of successful-download logs and retention of failure logs, with
  shared View log/Close actions for every interactive failure that has a safely
  sanitized diagnostic and fail-closed refusal to open the raw live log;
- for completion dialog statuses 5 and 42, check the saved file type and
  exact bytes, the success status and the diagnostic confirming the save.
  Ignore any action printed by the failed dialog and check log retention.
- during GUI cancellation, append a diagnostic after the worker signals
  readiness. Verify that the retained log contains both that diagnostic and
  the worker's final stderr line, with exit status 143 and no surviving worker.
- preservation of the live log's path and inode while a real producer writes
  after an error snapshot and shutdown remains unconfirmed; the snapshot stays
  separate and sanitized, and confirmed cleanup removes the private session
  without removing the retained snapshot;
- View log/Close handling for bounded pre-session Zenity diagnostics, including
  correct text-viewer content, Close without viewing, private containment, and
  immediate removal after the interaction;
- exact retained-log basename/canonical-path footers, byte-bounded survival of
  that identity after an over-8-MiB source truncation, private atomic
  publication, and refusal to publish a footer-only artificial diagnostic;
- automatic removal of retained diagnostic logs older than 15 days while
  preserving newer logs, unrelated files, and symbolic links. In `gui-state`,
  check the eight-character ASCII staging suffix under `C` and `C.UTF-8`,
  preserve a Unicode lookalike and restore the caller's locale. Interpret
  padded seconds as decimal and require rejection of an oversized clock
  before reading log metadata. Check the final marker in the parent after
  each scenario. In `DiagnosticStatusTests`, also exercise inherited case
  folding, unmatched patterns under `failglob`, `GLOBIGNORE`, and disabled
  globbing. Require removal of an expired lowercase witness, byte-exact
  survival of the unrelated uppercase files and unchanged caller options.
  Send TERM to the GUI during the first metadata probe. Require the
  injection marker, status 143 and preservation of both expired files.
  Exercise ambiguous metadata, a negative timestamp, replacement before
  removal and an injected removal failure with multiline legacy names.
  Require the surviving contents and one fixed warning per refusal without
  the private path or the tool's diagnostic.
- atomic process-group publication, bounded cancellation tests, explicit
  progress-pipe closure, termination, and verification that no worker process
  remains after GUI scenarios;
- HUP, INT and TERM at entry to the engine and GUI EXIT handlers, before
  and after saving the incoming status. Check delivery through the traps
  installed by each entry point. Preserve statuses 0 and 42 and remove the
  engine record or GUI session directory. The GUI must call the worker
  shutdown helper while the private file still exists.
- TERM during the GUI HUP handler, with and without registration active.
  Check both handler entries, the deferred status when applicable, and
  exit status 129 with empty output.
- TERM after the GUI clears the registration flag but before it replays
  HUP. Require the TERM handler to return to the pending HUP and the GUI
  to exit with status 129 and empty output.
- TERM once EXIT is running, before it calls the GUI cleanup function.
  Expect status 143 and one worker stop attempt. Preserve the session file
  and warnings on unconfirmed shutdown, otherwise remove the session.
- direct HUP, INT, and TERM delivery to the sole GUI PID while either the URL
  entry or progress dialog is blocked, with exact 129/130/143 statuses, bounded
  Zenity/monitor/worker reaping, and no private temporary path left behind;
- deterministic TERM injection after the worker fork but immediately before
  `WORKER_PID` registration, proving that the launched session leader is still
  registered, terminated, and reaped without leaving private temporary state;
- HUP, INT, and TERM delivered to isolated complete GUI and CLI foreground
  groups while worker PGID publication is blocked, with runtime proof that the
  directly supervised worker has identical PID, PGID, and SID and leaves no
  detached descendant; repeated pre-publication requests retain the first
  status while escalating immediately. The CLI repeat case waits for the
  deferred HUP handler to return before TERM, checks the engine's escalation
  trace while registration is active and requires exit in under five seconds
  from the second request. The mock never receives permission to publish
  the PGID. Its polling loop fails closed if the worker survives. The separate
  seven-second polling budget does not bound an individual observer call.
  In a separate handler fixture, defer HUP, provide the worker PID and
  request TERM without another poll. Require an immediate KILL request
  before registration finishes, then replay of HUP and status 129.
  The fixture records requests without sending signals.
- independent progress-monitor and Zenity statuses across the private
  owner-only FIFO, plus 64 KiB accepted-stdout and in-memory stderr bounds for
  captured dialogs. For the oversized entry, record the 65,537-byte
  response in both the Close and View log cases. Close must leave no
  viewer log. View log must display the exact size-limit diagnostic.
  For a failed entry containing a private URL, check the entire sanitized
  line, including the absence of the URL suffix. Both viewed diagnostics
  must have exactly one filename and disappear after viewing.
- process-group recovery when PGID-file publication is delayed;
- immediate readiness-record removal in standalone-PGID and shared-session
  PID paths, including before an uncatchable worker crash. Exercise a failed
  allocator emitting an unowned path with and without a pending TERM.
  Require the allocation error and status 125 without TERM, or silent
  cancellation and status 143 with TERM. Check both original files in
  either case. Exercise an empty reply, TERM on successful allocation
  and failed removal in both modes. Check launch refusal and cleanup
  after the last removal attempt.
- authenticated-descriptor publication and failure cleanup of the result-path
  file, including a deterministic temporary-inode replacement mutation;
- rejection of non-sticky shared destination/result ancestors, safe fallback
  from hostile runtime/TMPDIR/XDG roots, acceptance of sticky shared parents,
  and descriptor-first HLS/result publication with no-clobber rename fallback
  when the filesystem does not support hard links. The coordination suite
  refuses the link, then makes the parent metadata read fail. Both paths
  must refuse the rename and preserve the original media. The result
  record also requires a fresh parent identity after the link refusal.
- parallel independent writers in one canonical destination, and refusal of
  overlapping filename families; legacy exclusive-lock compatibility during
  supervised shutdown, without a guarantee after external SIGKILL removes the
  historical lock holders;
- explicit no-overwrite options and refusal of known final-video/native-audio collisions,
  checking the retained file identity and exact bytes in the mock collision
  cases and keeping a reference to the initially empty transfer log,
  while preserving authenticated native resumes bound to the full media ID and
  extractor identity; filename truncation, changed extractors and missing
  identity cannot authorize adoption, while signed transfer URLs may refresh;
  these checks do not
  establish atomic local yt-dlp postprocessing against unrelated writers;
- complete staging-inventory admission, including empty/error, partial/error,
  unknown files and a file introduced after acquisition; the last file must
  survive because deletion never rescans for new entries;
- `DiagnosticStatusTests.test_inventory_wait_requires_a_new_producer` limits
  descriptors only at EXIT inventory acquisition. With and without an earlier
  child, require no wait after pipe allocation failure and exactly one new
  child reaped after reader redirection failure. Both preserve the media and
  status 42. A working pipe must permit normal cleanup with the same status;
- active staging replacement with a structurally eligible file so that the
  directory identity check determines preservation. For metadata mutations,
  require one complete PLAN receipt and matching NUL-framed PLAN and aria2
  arguments under the fixture runtime. Leave these directories to the
  descriptor-anchored cleanup of the private test root. Publish the native
  child reaping receipt by rename before the parent requests cancellation;
- disabling of inherited yt-dlp plugins and personal configuration;
- forwarding of HUP, INT, and TERM sent only to the CLI wrapper PID;
- signal-safe CLI child registration before `$!` is published, plus bounded
  cancellation of managed-runtime preparation with restored asynchronous-child
  signal dispositions, outer ignored dispositions around no-fork `setsid`, a
  post-restoration readiness barrier exercised at the pre-`env` race window,
  immediate repeated-signal escalation, exact 129/130/143 status, and proof of
  the signal received by the runtime manager;
- interrupt a real bounded version probe with HUP, INT and TERM delivered
  to the manager's group. A local stand-in verifies the probe arguments,
  reports the received signal and waits for release. Require a direct
  supervisor child, a held lock and accessible workspace until its last
  read. Check the manager's exact exit status, terminal probe and supervisor
  pidfds and absence of live consumers before pipe drain, released lock and
  removal of the workspace and capture. A matching reader interruption must
  not produce a generic capture failure. In a separate controlled pipeline,
  keep that diagnostic for a reader failure without a shutdown request or
  with a different status. Deliver TERM during successful
  capture allocation too. Require the injection, no probe launch, capture
  removal and status 143 through the manager's own traps. Separately send
  TERM to the private group between creation and publication of each probe
  file, yt-dlp or Deno bootstrap directory and temporary GnuPG home. Require
  exactly one allocation per expected name, no subsequent probe or transfer,
  no residual object, no live consumer and status 143. Verify that a stalled
  allocator cannot hold the manager indefinitely while ignoring TERM;
- requested-signal status preservation when a supervised child exits during
  process-group discovery;
- process identity, stale-generation refusal and signal destinations with
  default, empty and colon IFS. Exercise the same multiline stat records and
  partial-read failures in each case. The installer checks direct ownership
  without granting signal authority on an incomplete record;
- forwarding of termination signals during the wrapper-managed HLS FFmpeg remux;
- preservation of immediate command failure statuses before PGID observation;
- GUI-owned engine wrappers share the outer worker session; runtime and FFprobe
  helpers stay in that SID while pinning their direct child's private SID with
  WNOWAIT through all live subgroups; engine force escalation freezes an
  authenticated target through a pidfd, then checks every thread's stopped
  state, identity and children in two stable inventories before leaf KILL or
  parent CONT. A foreign record missing the start field blocks the final
  KILL of the session leader. A complete foreign record need not supply
  numeric start ticks;
- both entry points must load the adjacent signal library. Remove each
  required function in turn from a loadable copy. Require status 66 and the
  incomplete-library diagnostic before Zenity or any media command runs;
- the two shared signal helpers close a simulated pidfd once. Inject a close
  failure alone, after a denied delivery and during interruption. Check the
  original exception by identity, the secondary errno and the CONT attempt
  after STOP even when the target disappears before resume. Reject truncated
  stat and child records, a wrong parent, and a parent that changes only after
  pidfd binding. The complete control must signal child before parent on KILL;
- FFprobe rejection of missing or structurally invalid expected media streams;
- canonical destination validation before the progress monitor emits 100 percent;
- no-target-directory publication when a destination changes into a directory;
- private XDG runtime locks and fallback permissions;
- byte-bounded Unicode output templates;
- fallback from relative XDG configuration and state paths;
- retention of process-group tracking until quiescence, distinct from permission
  to signal it: a real vanished-leader/live-descendant fixture verifies refusal
  to claim shutdown (both bounded waits return 1, with matching intermediate
  and final receipts), preservation of private state and the inherited lock,
  no signal attempt through Bash or either pidfd helper, and cleanup after the
  descendant actually exits. The ordinary signals group, including FULL, uses
  real delays throughout. The stress group checks the same retry sequence
  with the [pipe-held descendant](#stress-validation).
  An unresolved shutdown must also reject the next
  command with status 125 and the specific tracking refusal. The cleanup
  fixture compares the complete active files and ownership marker byte for
  byte. A dangling symlink does not establish removal;
- positive zombie-only quiescence without requiring an external reaper: after
  lost leader authority, two complete matching PGID/SID inventories and final
  PID/start/state and membership revalidation are required. Exercise the
  shared group predicate with a controlled signal-zero probe. Confirm a stable
  witness by group or session alone, then reject short rows, signed, padded
  or separated IDs and a witness that changes membership at the last read.
  With `failglob` set, remove the task list before either scan. Require the engine,
  sentinel and GUI to retain ownership. With `nocasematch` also set, verify
  the exact GUI marker in the leader and in a sibling separately. Reject a
  case-only change after witnessing its read, with no simulated delivery.
  Exercise all six callers of the shared Bash thread check. Distinguish the PID
  from its start ticks and compare a terminal task with an unreadable task list.
  Require each injected row to be consumed. Live members, changed inventories
  and read/parse/permission errors cannot authorize cleanup;
- Zenity timeout and unexpected-error handling, including after publication.
  Require status 1, the dialog diagnostic and the advice to check the destination
  even with worker status 0 or 143. Keep both the file and its receipt intact.
  After normal dialog and monitor closure, distinguish an unavailable worker
  status from a timeout followed by a successful stop. Require the original
  failure and destination advice in both cases;
- folder-chooser fallback behavior on Zenity 4;
- distinguish a missing `setsid --wait` option from a failed search after
  matching it. Also reject a failed help command that prints a valid option.
  Keep status 1 in the engine and 127 in the GUI, including when the GUI
  must report the error on stderr.
- minimum versions, suffixed yt-dlp versions, required capabilities, and
  behavior under a hostile inherited locale. At the direct HTTPS threshold
  for aria2 with GnuTLS, exercise mixed-case prereleases and build metadata
  alongside a distribution suffix and a word that only starts with `pre`;
- aria2 help lines containing short-option aliases and builds that omit the
  optional netrc capability. Check the actual direct arguments with and
  without support. Force a search failure after finding each of the optional
  --no-netrc and the required --dir and --stderr switches separately, and
  require the capability diagnostic before transfer;
- the portable installer test waits for the stable launcher's marker when GIO is
  available. `GIO_LAUNCH_TIMEOUT` accepts 1 through 9223372036854775807 seconds in
  ASCII decimal without leading zeroes, with a default of 20 for an unset or
  empty value. The wait compares elapsed seconds with the requested duration.
  An out-of-range value fails before the GIO launch.
- Check the portable installer's own refusals without `cat` on PATH. Use
  captured, closed, full and broken stderr. Compare the complete diagnostics
  on the working stream, including the final newline. Preserve status 2
  for usage, 127 for missing Python, 69 for an unsupported platform and 1
  for an invalid data path, with no stdout or installation.
- During installation and removal, let the helper alone return 129, 130,
  137 or 143. Require wrapper status 1 and a diagnostic naming the helper
  status after any earlier message. Check closed stderr separately.
  Confirm no extra diagnostic on 0, 65, 70 or 75. Also let the disposable
  helper terminate itself with SIGKILL. Require status 1 and exactly one
  wrapper advisory for status 137 even if Bash prints its own notice.
  Bound the captured output of this case before reading it. A repeated
  missing-process diagnostic or a blocked wait must fail the test.
  Simulate status 127 with and without a collected PID. Only the missing
  PID should trigger the collection diagnostic. After an interrupted wait
  with TERM pending, require a second wait on the same child and preserve
  status 143 without reporting the child's subsequent 137.
  Simulate HUP during registration and again in a separate run just after
  entering the waiting phase. Follow each with TERM. Require one cancellation
  attempt on the registered helper, one wait and the first status, 129.
  Check the initial empty status before resetting it for each scenario.
  In the waiting phase, simulate TERM interrupting the HUP handler at
  entry and just before its status write. Each nested handler must
  return without claiming a status or attempting cancellation.
- Start the wrapper with inherited Bash job control in a new session.
  Confirm its disposable launcher helper stays in the wrapper's process
  group and job control is disabled during the wait. Require `wait -p`
  with the registered PID and no `-f` option. Stop the helper after
  its PID and the waiter's PID argument agree. Observe the stopped state,
  resume the same helper by pidfd and require its completion message before
  the collected PID and status zero. A stop status cannot finish the wrapper.
  Check that the caller regains job control on return.
- After installer cancellation, check the exit status and rollback separately
  from the captured diagnostics. Require a readable regular log without a
  symlink. An empty log is valid. Reject the helper status advisory when
  the wrapper itself received a signal. A traceback in the wrapper or process-group
  cases, or an installation announcement after early INT, fails the test.
  In the early INT case, verify a real helper name containing both LF and
  a closing delimiter. Its TERM handler must acknowledge the same PID
  as the readiness marker. Check that the helper existed before INT
  and is gone after the wrapper exits with status 130.
  Exercise registration, waiting and idle separately with a retained
  non-child PID. If the first read finds a different parent, require
  refusal after that single read without starting the signal sender.
  During the wait, inject one failed read, require exactly one fresh probe
  and preserve the first status across a second signal.
  Reject a mismatched PID or incomplete name in the first stat record as
  unreadable. On a simulated second read after pidfd binding, change only
  the PID and require refusal without delivery and one descriptor close.
  Supply a stale parent and stale start ticks separately at the first
  observation. Require identity refusal after pidfd binding in each case.
  The child with mismatched ticks must accept a release and exit normally.
  Verify that the wrapper restores all three handlers after a rejected
  identity check. The delayed helper shim checks the wrapper's ignored
  signal mask and sends a second INT to the sender before starting
  the real Python interpreter. Require the helper's own TERM
  acknowledgement, collection and absence of any installed files even
  when the wrapper has already selected status 130.
  A missing log or failed search is a harness error (exit 2).
  Move the validator's real capture pipe above descriptor 1023 when the
  hard limit allows. Check the exact 64 KiB prefix, truncation notice,
  collected status 9 and closed pipe before fixture cleanup. Report a
  restrictive hard limit explicitly and retain the output checks.
  Check the Python launcher's validation status 65 on a broken pipe and
  with stderr absent. Require empty stdout. Inject HUP followed by TERM
  during a diagnostic write with and without a write failure. Both paths
  must return 129, and a working stream must receive the complete message.
  Compare captured and broken stdout for installation, removal and absence.
  Check the messages on a working stream, quiet stderr and all three leaves.
  On an absent root, check buffered and unbuffered Python exits with and
  without TERM at main's return (143 and 0 respectively), and the wrapper's
  ordinary success. Also close stdout before starting the helper. A launcher
  I/O error with absent stdout must retain
  status 70 and its diagnostic.
- `.desktop` launcher installation through a stable private link, exact Exec
  escaping, restrictive-path handling, validation, permissions, reinstall, and
  removal. With a regular file in place of `launch`, require uninstall to
  refuse with helper status 65 and wrapper status 1. Check the inode, mode
  and contents of the conflicting file alone and with the desktop entry and icon.
  Verify that a directory in place of a managed file and a failed backup
  link both identify the affected name without assuming an installation.
  On install, an existing conflict must leave the launcher directory mode
  and a stale desktop file with a recognized token unchanged.
  Compare every byte of the stable link target after reinstall
  and failed validation. An adjacent source directory that differs only
  by a trailing LF must never supply the launcher or the GUI's private
  helpers. The fixture checks the installed link and stops at the first
  GUI import before any dialog. Restrictions on the XDG desktop Exec
  path still apply. Verify refusal to mutate through a symbolic-link XDG root,
  parent, terminal, intermediate, or shared-writable directory plus
  ancestor ownership/mode policy before child creation and before publication
  or removal: root/current-user ancestors and sticky shared ancestors are
  accepted, foreign-owned ancestors are refused even without shared write bits,
  and managed leaves retain their stricter policy during revalidation; these
  cases use real paths/permissions and inode-targeted owner metadata fixtures,
  without changing host users or ownership;
  synchronized root and managed-directory replacements after descriptor anchoring
  while preserving victim files and rejecting false success; allocation fault
  cleanup and exact current/legacy stale namespaces are covered, with
  close-name, wrong-type, unknown-content, mount-boundary, and non-UTF-8 path
  cases preserved. A real staging `mkdir` collision after stale cleanup must preserve the
  original directory, link and target while removing owned temporary files.
  An open failure after successful creation must remove the new stage.
  Omit the desktop entry, link or icon in turn, retaining its parent.
  Require exactly the other two removal attempts in order and verify
  the final state, including the absence of backup files.
  Refuse icon publication or removal before the original changes, then
  refuse removal of its extra backup name. Require the original exception,
  unchanged launcher state, both names on the original inode and exactly
  one backup cleanup warning.
  Refuse the final lookup of the icon backup after a rollback and after
  a successful install or removal. Require one warning in each case.
  Rollback preserves the initial error and consumes the backup. A committed
  operation still reports success and retains the old icon backup.
  Fail the last publication, then refuse restoration of the icon or the
  launcher link in turn and cleanup of the extra desktop name. Check
  reverse order, both surviving backups (identity and content or link
  target), the final state of all three entries and the original exception.
  Require the rollback warning before the cleanup warning, each exactly once.
  Inject a failure after the last removal and refuse all three restores.
  Require the original exception, reverse restoration order and all three
  diagnostics. Also raise an error after restoring the icon. Check the
  warning about unconfirmed rollback, the original removal failure and
  the restored launcher state. For the three failed restores, check each
  surviving inode and its content or link target
  before and after the next removal, reinstallation and removal.
  With a relative HOME, check the resolved data path diagnostic when
  XDG_DATA_HOME is absent and when it is empty. Preserve status 1 with
  closed or broken stderr and check that the refused path stays absent.
  Begin the HUP publication test with HUP ignored. The helper must install
  its own handler, return status 129 and restore the previous entries.
  Overlapping install/uninstall transactions must follow a serial order, each
  publication/removal fault must restore the prior three-leaf state, late root
  or executable-target replacement must reject success, lock/validator waits
  and validator output must remain bounded, and cleanup must retain the primary
  failure diagnostic. Compare validator exit 9 with a signal 9 that ends
  only the validator. Require distinct diagnostics, wrapper status 1,
  cleanup and preservation of the previously installed launcher.
  Inject directory creation, open, lock, asset inspection and backup errors.
  Verify the numeric and symbolic cause, including an unknown number.
  Preserve the original exception without displaying its extra filename or
  message and check that all original entries remain intact.
  Fail the child directory lookup during installation and removal. Stop each
  temporary write after seven bytes. Fail publication of the launcher link,
  icon and desktop entry separately. For each file, check both access denial
  and lack of space at publication.
  Require helper status 70 with the correct operation, numeric and symbolic
  cause and no new launcher file, link or staging entry.
  Fail a second open of the data home, a managed branch and the launcher
  target. Require the system cause without claiming a replacement.
  Keep the existing missing-target and changed-inode assertions.
  The descriptor ownership fixture injects a late close
  error on the inspected inode only. Icon, executable and directory refusals
  and an interrupted target inspection must survive it even with closed stderr.
  A close error after successful inspection must still fail the operation.
  The bounded validator fixture combines capture, post-EOF clock, group
  inspection and wait faults with a real child. It checks the first exception
  by identity, the injection order, reaping and pipe closure before fixture
  cleanup. Fail the clock once after a pending observation and require two
  idle scans before the final wait.
  Separately, let the child close both output descriptors and stay alive.
  Verify EOF and a pending child before advancing the validator clock to
  the deadline. Require the exact timeout error after cleanup and reaping.
  For each descendant case, wait for the real child marker and match the
  inherited directory before injecting TERM or advancing the validator
  clock. Only the timeout case advances that clock, after a real poll on
  the open pipe. Require the exact timeout diagnostic, the requested
  signal status or a natural success after pipe closure. The independent
  wall-clock bound and the real termination and reaping checks still apply.
  Include a descendant in a second process group and one with a terminal
  thread-group leader but a live sibling. Observe the directory FD on the
  surviving task before cleanup. Check KILL and adoption before fixture
  reaping. Verify two idle scans on success and the order of pidfd acquisition,
  identity recheck, delivery and closure. A missing member, changed start time
  or changed session must prevent delivery without any numeric fallback.
  Simulate a cut SID, a missing start tick, a mismatched PID and malformed
  ticks alongside intact foreign and local members with a multiline name.
  Reject a missing name separator even when the whole line looks like 20 fields.
  A short record must never establish that the group is empty. ESRCH and
  the kernel reap tuple share a single retry. Check the observed calls and
  file closure for confirmation, disappearance and repeated uncertainty.
  Wrapper-only and foreground-group HUP/INT/TERM must return
  129/130/143 only after validator reaping and rollback, including deterministic
  retained-non-child PID rejection, already-reaped validator-group rejection,
  pre-Python, post-open, post-hardlink, post-publication, post-validator-fork,
  validator-finally, transaction-cleanup, diagnostic-output, and final
  entrypoint-return windows while preserving the first request through a
  flag-only asynchronous handler; an absent managed branch must never redirect
  backup, removal, or rollback operations to same-named working-directory decoys;
- construct the native RPM with phase scripts confined to the private build
  workspace. Verify the extracted package license is a regular file matching
  the source bytes with mode `0644`. A failing install-tree command must stop
  the RPM install phase before copying the license. The staging suite runs
  the spec's check phase with a local command that reports the expected
  version, reports a different version or prints the expected version and
  exits with status 73. Only the first case may pass. As a separate manual
  check, stage into two fresh trees to test the final message, once with
  standard output open and once with it closed. Compare file contents,
  modes and link targets. The latter run must fail even when the trees
  match.
- The staging suite exercises the path helpers of the RPM builder, lifecycle
  and upgrade scripts without installing a package. A relative invocation
  must find its own project by absolute path with or without `CDPATH`. Preserve
  trailing newlines in the project and output directories. For all three RPM
  inputs check the suffix of the resolved target, including through a symlink.
  Recheck the builder with a real RPM in a private output directory and
  compare the result with a sibling whose name lacks the final newline.
- Resolve a relative `TMPDIR` from the starting directory before allocating
  the workspace. Check this by running the builder outside the checkout.
  Before invoking `rpmbuild`, reject a newline in the allocated workspace
  with status 65. RPM would truncate its build directory at that boundary.
  The staging test records the cleanup arguments with NUL separators and
  checks the refusal with standard error open and closed. A cleanup error
  must preserve a prior failure and supply its own status after success.
- package install-tree layout, stable command symlinks, system desktop entry,
  dedicated hicolor icon, documentation permissions, positive inclusion of the
  native aria2 helper, and exclusion of tests, obsolete images, and the
  portable-only launcher helper. The staging test distinguishes sibling
  source directories by the first missing input with an empty search path,
  the current directory and a competing package directory in `CDPATH`.
  Check that the private path starts with the literal `/usr/` even with
  Bash `nocasematch` enabled. Reject line breaks and empty components
  before creating a staging directory.
  The coordination suite verifies the install-tree refusal statuses 2, 66,
  69 and 127 with ordinary, closed, full and broken diagnostic streams;
- the static suite checks the complete `Requires:       rpm` line for the
  architecture check. After building, verify that `rpm -qp --requires`
  lists `rpm` on its own line. The `rpmlib(...)` entries describe package
  features and cannot satisfy this check.
- Python is a declared scriptlet dependency for both RPM migration and
  final erase so the missing home check can run during either transaction.
  Before installation, the lifecycle test reads dependency types from the
  built RPM. It requires separate `python3 post` and `python3 preun` rows
  and an ordinary `rpm manual` row, in addition to the two diffutils checks.
- Fedora RPM install/upgrade migration of every verified historical per-user
  desktop schema that used `video-x-generic` and masks the system launcher:
  the three strict direct-Exec comment variants (including an exact 302-byte
  fixture) and the later stable-link variant, while preserving portable target
  links and any current, modified, out-of-HOME, symbolic-link, mode-changed,
  case-mismatched or non-regular launcher candidate observed during validation.
  Run the 302-byte fixture under a short private `TMPDIR` that leaves room for
  its fixed 81-byte target. Exercise inherited `nocasematch` on both exact
  legacy launchers and near matches. The portable installer must reject
  uppercase actions with usage status 2 under the same option. Missing cleanup
  arguments must also keep status 2 with inherited errexit and closed stderr.
- real privileged installation and removal of the generated RPM in Fedora 45
  `fresh` and `ffmpeg-free` GitHub Actions environments, including launcher and
  icon cleanup;
- invoke the Fedora bootstrap without arguments in both static jobs. A real
  or effective UID of zero must produce the account refusal (77) before
  parsing arguments. An ordinary account must receive package usage (2).
  Both diagnostics go to stderr with empty stdout. In the parser fixture,
  require usage status 2 for the development option alone and repeated
  without a package. Preserve paths beginning with a dash and paths
  prefixed with `./` with or without the development option. Verify that
  platform refusal takes precedence over missing commands. With realpath
  and sudo both unavailable, require the diagnostic naming realpath.
  After a successful platform check, omit only sudo from the command path.
  Expect 127 and the missing command diagnostic before path resolution
  for both a present and an absent RPM fixture. After path resolution,
  reject a link to a directory named `directory.rpm` with 64 and name
  the target. Accept a link to a regular file ending in `.rpm` in the
  same parent directory, whose name ends in a newline.
- fail-closed rejection of an unsigned PR RPM by the production Fedora bootstrap,
  with unsigned installation permitted only through the explicit
  `--allow-unsigned-dev` development path;
- release-RPM verification against an isolated OscarFrog trust domain,
  with the consumer bootstrap using a private RPM 6 filesystem keyring and
  independently pinning the full primary and dedicated signing-subkey
  fingerprints through GnuPG. With Bash `nocasematch` initially enabled,
  accept the aggregate signing capability `S` in `cSC`. Continue rejecting
  a primary with its own lowercase signing capability `s`;
- a package-CI negative test that imports a different ephemeral signer into
  the host RPM database, signs the unsigned PR RPM with that key, and proves
  the production bootstrap still rejects it before merge. Require both the
  bootstrap error and the C-locale RPM 6 verdict for the staged application
  with intact digests and a rejected signature. A sudo failure alone cannot
  qualify the isolated verification;
- the installer fixture checks that both RPM Fusion downloads pass
  `--disable` first to curl. The ordered source check covers the same two
  downloads in media CI. Personal curl settings must not change either transfer.
- the installer probes each managed runtime once after updating. The fixture
  checks the channel passed to the mock update, the order of path requests
  and probes, the arguments, the neutral announcement and both displays of
  the first lines for stable and nightly yt-dlp. If the update fails,
  require its original status and diagnostic followed by the installer
  context. No path request, version or success report may follow.
  Fail each path request
  both silently and after printing a path and a diagnostic. Check the
  original status and diagnostic, the name of the affected runtime and
  the exact requests up to the failure. Neither probe may run and no
  version or success report may appear. A nonzero probe keeps
  its status even after printing a version. An empty first line fails with 65.
  In both cases require a diagnostic naming the failed runtime and no
  success report. After both managed probes
  succeed, simulate an empty version from the application and aria2 and
  an empty first line followed by details from FFmpeg. Also make each
  of the three commands fail after printing a version. Verify the exact
  call order and stop at the first failed check with status 65 and a
  diagnostic naming the program. No success message may be printed.
- root-owned Fedora staging mutation tests that replace the original
  application and RPM Fusion key/package inputs immediately after copying, then
  prove that isolated verification, system key import, and DNF all consume only
  the unchanged staged bytes;
- exercise both orders of the installed-package query. Reject a failed query
  even after a plausible record, as well as truncated, empty, missing or
  duplicate records. Verify the exact pre- and post-transaction queries for
  `ffmpeg-free`, the swap request and refusal if that package remains.
  If it is absent, check the exact DNF install options and all seven
  package arguments without invoking DNF.
  For the application, ffmpeg and its vendor, fail each direct post-install
  query separately. Exercise both package failures with and without a
  diagnostic from RPM. Verify that the installer names the failed check,
  preserves the command's status and stderr, and stops before the next
  query even when the vendor output appears valid. Also check the
  diagnostic for a successful query returning another vendor, a missing
  command on an empty search path and a non-executable runtime manager.
  Expect 65 in each case. In the successful report, distinguish the
  FFmpeg command version from the vendor of the installed package.
- simulate failed RPM Fusion, dependency and application transactions (73)
  and a failed system application key import (74). Check the isolated signature
  verification, exact operation order, failure marker, stage-specific warnings,
  original status and staging cleanup without changing any system package;
- check both root staging prefixes under `C` and `C.UTF-8`. Accept mixed
  ASCII letters and digits, reject an accented suffix with status 1 and
  check the caller's character width again after each pair of probes;
- RPM Fusion staging tests that emit an unowned directory on an allocator
  failure or return success without a name. Require the exact injection,
  diagnostic and status 70, no acquisition and an intact unrelated file.
  Keep the HUP, INT and TERM checks for successful allocation separate;
- simulate a failed explicit removal of the application staging directory.
  Require exactly one retry on exit with the same path and status 70 on
  both outcomes. Only a failed retry adds a warning naming the directory.
- combine an RPM Fusion download failure with a failed local removal and
  require the original status 69. After successful mock DNF, fail the
  privileged removal and check the ordered arguments, successful local
  cleanup and status 70. Recover only the recorded empty directory after
  checking its identity again. Also exercise the EXIT handler in isolation.
  A local removal failure after success must return 70. A privileged
  removal failure must preserve status 73 and still allow local cleanup.
- a resolved target ending in `.rpm` followed by LF must not select the
  neighbouring `.rpm` file. A valid RPM below a parent ending in LF must
  still resolve to the requested inode;
- an independent release-CI negative test that repeats the wrong-signer attack
  against a copy of the actual signed release RPM before publication;

- private GUI URL transfer through owner-only URL and yt-dlp batch files, with
  the requested URL absent from GUI, engine, and yt-dlp process arguments;
- conservative preservation of abandoned private aria2 staging after SIGKILL;
  names, markers and legacy fingerprints alone do not authorize its removal.
  Compare the exact entries, identities, modes and file bytes of the four
  idle synthetic directories before the reservation check and after the
  independent transfer. Keep the actual crash workspace separate because
  its remaining users cannot be assumed quiescent. Observe mock process
  shutdown after the crash. Require a complete warning for each abandoned
  entry in this destination and none for the other destination's fixture.
  Symlink, unknown-entry, invalid-mode and cross-destination negative controls,
  plus active-session
  inode replacement of the plan and post-success replacement of the aria2
  input and manifest so cleanup never removes an ambiguous replacement;
- refusal of pre-existing direct-transfer destinations before aria2 starts,
  with a second no-overwrite check at commit; duplicate staging sources and
  foreign-owner private state are rejected before publication;
- inject a lookup error on the last direct component, each private plan output,
  a native input and an ownership record. Require the exact injected error,
  unchanged record identity and bytes, no private outputs and no attempt to
  publish an earlier component. Then exercise the successful transaction;
- for an unowned partial transfer, set an old access time and require
  `DestinationExistsError` on admission. Compare the original entry and all
  three timestamps at nanosecond precision before reading the bytes. The
  test's own read may update access time. Removing the fixture must allow
  the same request to acquire its reservation;
- private plan fixtures compare the complete component bytes for each role,
  including localized format IDs, and check that staging names disappear
  after commit. Failure cases check the specific diagnostic on stderr and
  the preserved source or destination. Counts are text on stdout. The frozen
  engine replay checks every argument and the final NUL as bytes;
- cancellation at the two activation barriers records the GUI status and
  visible consumers before rescue. A failed trial rescues workers with the
  exact private marker even after GUI exit, rechecking it after pidfd binding.
  Inspection of readable process environments is a snapshot. Missing evidence
  and secondary cleanup errors cannot convert the first failure into success;
- `DiagnosticStatusTests` loads the engine, GUI, runtime manager and Fedora
  installer without running their entry points automatically. Invoke the
  engine with an unsupported short option, with and without an attached
  value, and an unknown long option with an equals sign. Require status 2,
  empty stdout and no attached value anywhere in stderr. Check the first
  diagnostic separately for malformed uses of `-h`, `-V`, `-m` and `-o`
  and for an unknown flag. Invoke the
  engine entry point with inherited `nocasematch` and inject one classifier,
  reservation or build reply. Require literal protocol spelling, both valid
  transports and rejection of uppercase replies with status 65. Check
  distinct diagnostics for absent, duplicate and invalid transport fields.
  An empty first value must fail even when followed by a valid one. Valid
  ownership headers must reach the distinct file checks (73 and 13).
  Inject embedded NUL into all three replies, missing or surplus classifier LF
  and trailing LF after each receipt terminator. Require 65 before any file
  identity can be adopted. Keep the helper error when a read also fails.
  Make the bounded read return 142 with a complete classification and
  require status 65 before the second scan. A reservation reply of 65,534
  bytes must reach the file checks. Reject 65,535 bytes because the
  engine adds a final dot before the 65,536-byte read.
  Reject malformed private and coordination root replies with 73. Fail the
  shell's end marker after a successful build and require 65. Only the
  helper's actual collision may report an existing destination and exit 1.
  Refuse the first removal of a parsed runtime attestation. Require EXIT
  to retry only on a matching inode and preserve the original failure status
  both on a retry and when a replacement must survive. Refuse the identity
  check once after parsing. Require status 1 and a path-free diagnostic
  even when EXIT then removes the original attestation successfully.
  Check the following capture failures in both ordinary and POSIX Bash.
  Before worker launch, substitute a directory for the runtime attestation
  and transfer plan. Require 70 and 13 respectively. For publication, refuse
  an occupied receipt name (directory, hard link to the media or dangling
  symlink). Also move the metadata directory after media validation to force
  an actual open failure. Require 73 despite a stale worker status, the
  publication error event, recovery advice and an intact local file.
  On the move, check the exact diagnostic, the missing parent and the empty
  relocated directory. No case may create the dangling link's target.
  After a successful worker write, substitute an identical receipt on another
  inode and require 73 even if the close double also fails. Check the original
  descriptor identity, unchanged result path and metadata cleanup veto.
  With the original receipt intact, simulate only a close failure after a
  worker write. Require the warning, status 74, an unchanged result path,
  recovery advice and removal of the authenticated receipt without a veto.
  Exercise usage,
  dependency and platform refusals, a failed runtime probe with nonempty
  output, dialog fallback and EXIT cleanup with ordinary stderr, closed
  stderr, `/dev/full` and a pipe without readers. Refuse an unavailable
  runtime lock, move the activation journal or cleanup marker after stat,
  and change the staged signature state. Require the original failures or
  continued best-effort cleanup and the exact staging cleanup trace.
  For matching unsigned development inputs, require the warning or
  status 74 before the transaction.
  Require the GUI to continue
  after a settings write refusal or a log pruning veto in each case.
  During EXIT with a readerless diagnostic pipe, require status 130 and
  retirement of the private session. As an unprivileged user, refuse the
  identity write and both staging opens in turn, including a mode change
  between validation and reopening the pinned inode. Do not publish a log
  on failure. Require a retained log in the successful control.
  Create state and settings directories under a setgid parent. Require
  mode 0700 on each directory, successful setup and unchanged parent mode.
  Fail the first state directory stat after it prints valid metadata. Let
  later calls succeed, even when the canonical name is identical. Separately
  fail the expired log metadata read after it assigns all fields.
  Require the log to survive, a warning and continued startup. Verify normal
  removal of the same expired fixture without the injected failure.
  Fail each preference write separately after a partial write and require
  the old inode and contents to survive without a staging file. Check both
  records and mode 0600 on success. Refuse the staging open with a
  readerless stderr pipe and require status 1 from the settings writer,
  the original preferences and an unchanged directory mode at the refused
  path. A failed open must never reach the publishing rename.
  Cancel at URL, profile and folder selection. Require no directory lookup
  until the folder dialog is needed and none for a valid previous folder.
  Do not save preferences on any of these cancellations.
  Exercise the real folder capture with a synthetic Zenity reply. Preserve
  Unicode, require the terminating LF, and reject NUL and size mismatches.
  At the same capture boundary, change stdout just after measuring
  their size. Check truncation, growth, NUL and disappearance. Require an
  empty answer, technical status 70, error fallback, preserved caller
  status and a removed capture. Check empty text, exactly 64 KiB, trailing
  LFs and a multibyte response in both C and C.UTF-8.
  Check line breaks in the chosen name and resolved target in both the
  GUI and the engine before handing off to the destination lock.
  For `--result-file`, reject a resolved parent containing CR or LF before
  allocating the receipt. Keep a valid sibling present to detect redirection.
  Reject empty and unterminated allocator replies and a failed producer
  naming an existing neighbour. Verify its inode and bytes after EXIT.
  Require status 13 before opening the receipt and
  verify that no internal allocation is attempted. An unrecognized internal
  reply must preserve the metadata directory and its unrelated contents.
  Fail the URL batch allocator after it prints a neighbour's path. Replace a
  registered batch before normal removal and before EXIT. Verify the original
  status, neighbour inode and bytes, and normal disposal of an owned batch.
  Preserve failed transfer and cancellation statuses over secondary removal
  errors. Defer INT then TERM during batch removal. Require exactly one
  removal diagnostic and preservation of the initial INT status and the
  replacement. Replace the private aria2 input after registration. For simulated
  transfer statuses 0, 29 and 143 require engine exits 13, 29 and 143,
  respectively, the cleanup diagnostic, and only the untouched replacement
  and ownership marker in the metadata directory.
  Simulate `classify`, `build` and the last ordinary `check-native-final`
  returning 129, 130 or 143 with an empty, partial or complete reply.
  Require the same status, no transfer and no ordinary error diagnostic.
  Check that 70 still maps to 65, and 1 still reports a collision only
  for the builder and native check. Refuse an unterminated native template
  or an extra line with 65. Send TERM to the engine during a
  simulated `build` returning 130 and require the engine's 143.
  In the HLS video profile, check that the final native probe receives
  `--hls`. A simulated helper status of 141 must survive a complete reply
  but become 65 when the reader rejects an embedded NUL. Keep 1 and 143
  even with the NUL. None of these failures may start a transfer.
  After a simulated successful transfer, send HUP, INT and TERM separately
  to the real commit helper after it moves a component. Require the signal
  marker, `PUB_INTERRUPTED`, rollback, metadata cleanup and engine status
  129, 130 or 143 respectively. Refuse any attempt to run replay.
  After a successful commit, interrupt the simulated yt-dlp replay at
  startup and after success. Both must return 143 and remove the private
  metadata. Only the latter may retain and report the local media.
  Occupy both build names in turn, then replace each after the real
  builder returns and before registration. With modes 0600 and 0640
  require no transfer, no chmod and no removal of the replacement.
  Drop the final receipt byte and require preservation without launching
  aria2. Force ENOSPC on the output stream and require rollback instead.
  Distinguish ENOENT from ENOTDIR and, as a non-root user, EACCES in
  private cleanup, including the result record and temporary HLS remux.
  Check the retained remux name, identity, descriptor and workspace veto
  on lookup errors, then descriptor closure on confirmed absence.
  Fail a publication or retention move after the rename, then separately
  fail the final identity lookup after a successful move. Require status 13,
  the original inode at the new name, unchanged source, neighbor and record,
  and a warning that identifies the old name as the last known path.
  Place a dangling link last in the group of unclaimed
  names. Verify marker fallback accepts genuine absence and rejects a
  successful probe with no reply.
  Inject HUP with a registered worker, then TERM at entry to URL
  batch removal after collection. Require escalation without a new deferred
  status and exit 129 for both owned and replaced batches.
  A retained directory must lose each owned plan, replay and cookie file.
  Replace the original plan, selected plan and replay in turn. Check the
  neighbour's inode and bytes, and reject removal of an occupied selection
  after failed creation. Neither an expectation nor an options collision
  may leave a newly published selected plan.
  In coordination integration, occupy each resource-plan output before
  creation, replace each before registration and truncate the identity
  line before its LF. Require a refusal before locking, intact neighbour
  bytes and inode, and disposal of independently owned secrets. Require one
  reservation error for a short receipt, a dropped lock key or an unreadable
  resource lock identity. As a non-root user, deny append access to an existing
  resource lock after release. Require status 73, one final reservation error,
  the same lock inode, unchanged checkpoints and a successful admission after
  restoring access. Keep the historical lock diagnostic distinct. Send the
  receipt to `/dev/full` and inject a late close failure on each identity
  pin separately. Require one matching injection, the original error and
  no signed replay at its original path.
  For a result parent with non-ASCII bytes, check that the engine reads
  the path and descriptor identities under the C locale, agrees with the filesystem
  and preserves the caller's C.UTF-8 locale. For both lock types require
  exactly one injected failure in the C locale for each stat view.
  At completion, exercise the engine, GUI and progress monitor separately.
  A symlink in place of the media file or a multiline resolved path must
  not authorize a remux, success dialog or 100% progress. Include a valid
  directory alias and require an unchanged receipt on rejection.
  For both private directory checks, lose the second metadata read after a
  successful first component. Require refusal on that loss or an extra line
  and admission on a complete chain.
  Exercise GUI configuration and state aliases with a trailing LF and a
  valid sibling. Verify the HOME fallback and the same control-character
  policy for private GUI roots under C and C.UTF-8, leaving LC_ALL intact.
  Substitute a readable and searchable directory for the engine and then
  for the monitor. Require the precise startup error and status 1 before
  any URL prompt or retained session log.
  A failed, NUL-containing, truncated or multiline XDG reply must never
  preselect an existing sibling. Require the exact probe sequence and the
  fallback directory after each refusal. Check the YouTube menu under C,
  C.UTF-8 and Turkish UTF-8 when available. Require ASCII host matching
  and preserve the dialog locale, including for Unicode lookalikes.
  With `nocasematch` enabled, accept only the two displayed profile labels.
  Reject case variants and the other host's video label with status 2
  without assigning the output or changing shell options.
  Require the selected status, ordinary message, fixture markers and survival
  of an unrelated inode and its bytes. Exercise planning, cancellation,
  duration loss and media rejection. On HLS identity mismatches require
  the workspace cleanup veto, cleared registrations and release of the
  remux descriptor. Force a publication collision with machine progress
  enabled and stdout working, closed, full or connected to a readerless
  pipe. Require status 13, the original destination and repaired source,
  the retained verified inode and bytes, and the exact error record on
  working stdout. Refuse removal of a private Zenity capture after a real
  child writes synthetic input. Verify the retry on EXIT or before the next
  dialog, preservation of the dialog and shell statuses, absence of the input
  in diagnostics, refusal to overwrite a persistent registration and survival
  of a replacement directory. Check all three completion buttons even with
  a retained log available. Refuse live log removal for each button.
  Require one sanitized mode-0600 log with the complete footer and a
  warning before the original action. Put the media in a subdirectory
  to distinguish its parent from the chosen output directory. On restart,
  require removal of the session before the same process runs the fixture.
  Pair New download and a stale View log reply
  with statuses 0, 1, 5 and a technical failure. Only 0 and 1 allow actions.
  A stale reply must never reopen the dialog. On failure
  require the matching diagnostic and the unchanged live log. Check capture
  removal and actual handoff to a private restart fixture. With errexit
  active, refuse capture and session removal separately. Require no restart,
  the cleanup status, the saved-file diagnostic via the dialog or stderr,
  and unchanged media and receipt bytes. After successful cleanup, remove
  Bash from the search path, omit the restart script or supply a directory.
  Require the same diagnostic, no restart and statuses 127, 127 and 126
  respectively. Check that the GUI rejects a
  failed final path resolution even when its full or partial
  output identifies a regular file inside the destination. Require a real
  call to the resolver double and a positive control for the same record.
  Exercise the engine, GUI and monitor against distinct sibling directories
  differing only in case under `nocasematch`. Reject a NUL in an otherwise
  valid media path before remux, success or 100% progress. Preserve valid
  Unicode, trailing empty records and an unterminated last path. Inject a
  distinct terminal read error with and without a final LF after returning
  all bytes. Require evidence of the fault and refusal by all three readers.
  Check both
  the record bytes and the original media inodes and contents.
  No install or download is attempted;
- `DiagnosticStatusTests.test_zenity_diagnostic_rechecks_ownership_after_question`
  drives the temporary diagnostic with a synthetic Zenity reply. Check URL
  redaction, the exact viewer path and refusal of a sibling, a second hard
  link or a replacement of either the directory or the file. Exercise Close,
  replacement during creation and after viewing, a foreign entry and a
  failed first `rmdir`. Inject TERM and a failed file identity read with
  valid output at registration. Require the exact injected event.
  Require survival of foreign contents, an EXIT retry on an empty directory
  and the original status;
- `DiagnosticStatusTests.test_gui_session_registers_only_owned_paths`
  checks both session and live-log allocation. Inject failed commands with
  output, empty and extra records, foreign paths, symlinks, group-readable
  modes and TERM. If allocation fails without a path while TERM is pending,
  require exit 143 before any error dialog. Only a previously registered
  directory may reach cleanup. Reject a nonempty or multiply linked new log.
  Record the injection only after creating the intended state. Require the exact
  cleanup events, status, intact foreign inode and contents, and successful
  preparation of the FIFO and private files in the positive controls;
- `DiagnosticStatusTests.test_primary_status_survives_diagnostic_write_failure`
  checks the monitor's argument count, directory, PID, profile and log
  diagnostics on normal, closed, full and broken stderr. Move a readable log
  between admission and opening, require the move marker and its contents,
  and preserve status 66. Require the exact normal diagnostic on each path.
  The separate progress-reader tests still require a normal exit on a closed
  Zenity pipe;
- For captured dialogs, track analysis and download progress, compare a
  child that actually starts and cancels with a failed diagnostic open.
  Exercise both cases with and without POSIXLY_CORRECT in the environment.
  Bind the launched dialog to the registered PID. A setup failure must
  return 70 from the child without a dialog launch or a cancellation.
  Also require the analysis error message when the parent cannot open
  the channel in either mode, with no child left to collect.
- `DiagnosticStatusTests.test_exit_ignores_late_signal_before_retirement`
  injects HUP, INT and TERM separately into each test shell immediately
  after it disarms EXIT. Require both sides of the injection, the original
  status and all expected shutdown actions, including GUI writer closure,
  EOF on the analysis FIFO and runtime lock release.
- `CoordinationTests` exercises the engine EXIT trap with normal stderr,
  `/dev/full` and a pipe without readers. The engine runs its shutdown
  routine with signal, identity and wait doubles. Check their call order,
  the checkpoint and workspace calls, the HLS preservation veto, descriptor
  warnings, exact ordinary diagnostics and the original exit status;
- the same suite runs the GUI EXIT trap with those sinks and closed stderr.
  A failed log snapshot must still allow removal of the private URL after
  shutdown. Refuse an unsafe state directory and a failed identity read.
  Require one warning on readable stderr and no snapshot or retry after
  restoring private permissions. An empty log must remain silent.
  With two simulated active children, require both stop attempts
  and preserve the original URL inode and bytes if shutdown is uncertain.
  Simulate dialog cancellation with an unconfirmed worker and require the
  notification and status 130. Check event order and normal warnings separately.
  An unconfirmed shutdown cannot establish signal delivery or child survival.
  With no reader on stderr and a failed selection log open, require
  the error dialog, status 73 and private URL cleanup without selector or move.
  Refuse each checklist write and each catalogue reply open separately
  under the same broken stderr. Check the reached dialogs and output,
  status 73, actual worker collection (143), no handoff and session removal.
  Repeat the broken stderr test when the diagnostic header or final newline
  cannot be appended and when each Zenity capture file cannot be created.
  Require the specific error, status 1, worker collection and session cleanup.
  Pair this with the `gui-progress` mock group. Invalid audio and subtitle
  replies must reach the validator with the exact selected bytes and retain
  its fixed diagnostic after a successful reply open;
- in that GUI case, fail snapshot creation after returning a foreign path.
  Require the original diagnostic followed by the application warning,
  no input read and an unchanged foreign inode and contents. Fail the
  private diagnostic unlink after a successful append, both input read
  failures, missing, malformed or excessive
  snapshot sizes and a failed trim. Check the log is intact on refusal.
  Keep all 64 KiB at the limit. Grow the input during capture and require
  only complete tail lines after the cut. Require the exact live log bytes,
  continuation to the dialog boundary, status 7 and eventual session removal.
  With readable stderr, refuse the final newline after the diagnostic bytes
  reach the log. Require one exact append warning, the saved bytes without a
  trailing newline, snapshot removal and the same dialog and exit status.
  Exchange the staging or published inode before writing, after assembly,
  before rename and during successful or failed final validation. Require the
  injection, phase-specific warning, no advertised log and the foreign inode
  and bytes at the original name. Also reject an unexpected prefix on the
  same inode, extra payload before a valid footer and growth after the
  final footer read. Require one clean publication in the undisturbed control.
  Interrupt the snapshot copy, window trim and redaction with TERM.
  Simulate an oversized snapshot. Have the first trim process send TERM
  to the GUI after partial output. Require two size checks and two trims,
  status 143, one warning and a single sanitized log containing the
  complete lines from the retry and the exact footer. Reject a partial
  publication or a leftover staging file.
- `WorkspaceCleanupTests` checks that a filesystem root and a final `..`
  return 65 with `CLEANUP_PRESERVED` before any parent lookup. A valid child
  reaches the injected parent I/O error and returns 70 with `IO_ERROR`;
- descriptor-bound workspace cleanup rejects directory mount boundaries even
  when `st_dev` is unchanged, including a mounted workspace root. Deterministic
  fdinfo fixtures verify no descent or deletion through such boundaries and
  preservation when mount identity is unavailable or changes between passes;
  these fixtures perform no real mount. Exercise both the launcher and
  workspace readers with duplicate IDs, truncated ID and trailing lines,
  CR, CRLF and nondecimal spellings. Check the launcher's unknown identity
  and the planner's preservation error before any nested traversal.
- real-tools refusal of pre-existing ordinary-video MKVs for direct two-stream,
  native HTTP (single and merged streams), HLS and DASH transfers. Repeated runs
  and changed metadata preserve bytes, inode and modification/change timestamps,
  produce no result record and issue no additional media requests. Native final
  preflight also rejects symlinks, directories and replaced destination identity;
- private-plan HLS live/uncertainty refusals cover inherited root metadata,
  selected-download overrides and selected components, with non-live HLS,
  direct HTTP(S) and DASH controls. The real-tools suite uses the actual yt-dlp
  downloader selection and a controlled FFmpeg child to demonstrate synthetic
  URL/header exposure in the upstream live path, then requires the engine to
  refuse with status 65 and `HLS_LIVE_UNSAFE` before that child, media requests
  or a successful result. Public live
  URLs receive the same refusal; no secret-detection heuristic grants admission;
- a SAMPLE-AES recording first proves that yt-dlp alone gives its synthetic URL
  to FFmpeg. The engine must then fail with `YTDLP_FFMPEG_REFUSED` without an
  FFmpeg media invocation, an output or a private value. Private-plan cases
  refuse clips and RTMP with `TRANSPORT_UNSAFE`, including RTMP URLs with an
  omitted, null or empty protocol. Check classification, resource planning and
  native preflight. Other protocols outside the self-contained list must
  select `transport=isolated`;
- malformed or secret-bearing protocol metadata produces no traceback or raw
  protocol diagnostic, and case-insensitive duplicate header names select
  native transport without rewriting the header values;
- real two-origin aria2 qualification requires a validated GET and the exact
  response bytes for both the direct and redirected safe transfers. The
  redirect must reach its own entry point and final target. Separate server
  receipts prevent reuse of the direct result. `Referer`, `Cookie`, `Authorization`,
  proxy authorization and non-allowlisted custom headers force native yt-dlp.
  For each header and the cross-origin combination, direct build must exit
  65 with only the header refusal and its recovery advice on stderr, empty
  stdout and no input or manifest entry, including dangling links. A failed
  inspection invalidates the test;
- In the completed-media recovery fixture, inject a missing final NUL,
  an empty field or a complete prefix missing one argument. Require the exact helper invocation, evidence of the
  reply, the remux diagnostic and status 65 before the existing MKV can
  cause status 13. The complete reply must still reach the collision.
  With an admissible source, inject FFmpeg status 9 after checking the
  duration probe and remux arguments. Require the exact machine events,
  the original status and a profile-neutral recovery hint. Compare status
  130 with and without a shutdown request. Require an interruption
  message only for a request. Otherwise require the remux status without
  attributing it to a particular process. Require the last known source
  path exactly once in both cases. A missing
  file must not be attributed to FFprobe before the probe runs.
  Verify preserved media, private metadata removal and no publication.
  Load the real signal library in the source-only recovery and diagnostic
  fixtures. A vanished process must allow both inventories to finish.
  Distinguish an early exit from a timeout before the post-reap marker,
  without logging the captured streams.
- a private media handoff requiring the ordered selector, a separate summary
  and exactly six NUL-terminated arguments. Reject the old subtitle embedding
  vector, a changed selector or a substituted flag without emitting a prefix.
  Inject a terminal read failure after all six fields, the five runtime
  records and the valid transport pair. Also fail while assigning a duplicate
  transport. No failed read may authorize the next operation;
- an in-memory subtitle catalogue and resume check covering explicit empty header tables, origin-bound inheritance, conflicting master scopes and refusal before native transfer of a subtitle requiring private headers;
- Run `verified-summary` with an options file and stderr on `/dev/full`.
  Require the exact six NUL-terminated fields and status 0 for a matching
  selection. Change the selector and require empty stdout and status 65.
- Run catalogue redirects through urllib with a synthetic HTTPS transport.
  Require the second destination's own Host and check reuse of the cached
  body. Accept an explicit Host within the same origin. On a change of
  origin, refuse an explicit Host or any other nonpublic field before
  sending a second request. Check response closure on both paths.
- source and redirect admission with public headers, including an empty
  user field, invalid ports, preserved IPv6 targets, no opener or cache
  entry for rejected sources and closure of rejected redirect responses;
- an unsafe helper mutation proving the cross-origin credential-replay risk when
  that native-fallback guard is removed, while protected runs keep secrets out
  of aria2 argv and captured output;
- retained-log URL redaction even when the 8 MiB boundary crosses a
  secret-bearing URL, a strict final retained-size limit including the final
  identity section, no leaked temporary path or partial staging file, and
  private live diagnostics kept under the runtime temporary directory;
- GUI configuration acceptance at the exact 64 KiB and 128-line limits,
  atomic fallback above either limit, and non-blocking replacement of FIFO or
  symbolic-link configuration paths. For both special files, require a
  recorded first URL dialog and clean cancellation within ten seconds
  with the fixture intact and no planning or POST calls. Then use the usual GUI deadline for
  the complete request, including settings replacement, one POST call
  and the exact published media bytes. Round-trip a Unicode folder ending in
  `=` beside its shorter sibling. Check CRLF, legacy profiles, an absent
  final LF, trailing empty lines, case-sensitive keys and values, embedded
  NULs, a changed byte count and an oversized decimal size response;
- complete-video rejection when either the video or audio stream is absent,
  plus audio-mode rejection when a content-video stream remains in the final file;
- real MP3/ID3 attached-cover qualification proving the combined JSON summary
  sees the attached stream but excludes it from content video, with a temporary
  validator mutant that ignores `attached_pic` and must be killed;
- managed Deno requirements for YouTube extraction and use of the EJS
  components bundled with the managed official yt-dlp runtime, without asking
  the downloader for `--remote-components ejs:npm`;
- measured wrapper-managed FFmpeg remux progress and bounded progress arithmetic;
- a complementary real-FFmpeg `-progress pipe:1` integration, repeated three
  times, proving parseable `out_time_us`, monotone/bounded global progress and
  no global 100% before result-file publication;
- HLS post-remux duration consistency with real FFmpeg/FFprobe, including a
  reproducible truncated-input case where FFmpeg exits 0 with both streams but
  a materially shortened MKV; that result must not be published, and the
  repaired HLS source remains available until global validation/publication
  succeeds; mock replacement of the temporary remux inode proves that the
  creation-time descriptor prevents inode-number reuse from authorizing a
  replacement, failure cleanup cannot remove it, and an identity-changed
  publication is never accepted as an application result;
- `WorkspaceCleanupTests.test_remux_retention_handoff` injects TERM
  between path and identity registration for each retained file and just
  after the recovery rename. Require the injection marker, status 143,
  the original inodes and cleanup of unrelated workspace scratch files
  when present. A separate transient lookup failure after simulated FFmpeg
  must return 13 without publishing or claiming verification. Also inject
  TERM during that failed lookup and during the late collision diagnostic.
  Require 143 and preservation under the unverified and retained names,
  respectively. Check the original collision inode and its contents too.
  Interrupt both ordinary and HLS native transfers after simulated success
  but before returning to the caller. Reject a NUL in either path record.
  Require retention in each case and cleanup on interruption at ordinary
  startup with a stale successful planning status.
  Refuse an invalid record before remux, lose the record or fail the first
  source lookup and interrupt that lookup with and without remux. Replace
  the final name just after linking, with and without TERM, then separately
  between remux and validation. Require the exact status, injection marker,
  preserved source and substitute inodes, and no validation of a replacement;
- hermetic real-tool direct HTTP, AAC/M4A, Opus/WebM, combined-source audio,
  attached-cover audio, HLS and DASH transfers using generated media and loopback HTTP servers, with
  transparent shims proving that real aria2c is used for direct transfers and
  not for HLS/DASH fragments;
- controlled real aria2 Range/no-Range/redirect/error behavior plus
  cancellation and clean restart, with explicit server active-request state
  around the restart/accounting boundary, no premature result-file/global 100%,
  removal of private aria2 staging/partials, and FFprobe-valid finals. Read
  exactly one result path inside the expected scenario. Record its output
  directory device and inode before launch. Require the same non-symlink
  directory after monitored runs, around the cancellation inventory and
  when checking a result. These are point-in-time checks. On HTTP 404 and
  cancellation, require the expected engine status (1 and 143 respectively),
  no result entry and complete progress records below 100. Cancellation
  requires a complete partial response of the declared length. After restart,
  merge the intervals actually flushed by the local server, including only
  the written prefix of a disconnected response. Require fresh Range data and
  full coverage without gaps. Server observations do not prove which client
  received each byte. Native
  yt-dlp `.part` resumption remains available when supported upstream;
- simulated FFmpeg progress uses a private pipe to confirm worker readiness
  before publication. The worker accepts a finish request and sends TERM to
  itself. Require status 143 and collect the bounded monitor separately.
  The monitor must not inherit the pipe used to request shutdown;
- managed-runtime operation with Deno outside PATH, bounded lock/network waits,
  strict zero-network `require` mode, exact-tag stable/nightly/stable switching,
  isolation from personal curl/yt-dlp configuration and yt-dlp plugins, exact
  executable-version binding to the resolved yt-dlp and Deno release tags,
  bounded runtime-probe output and invalid-version diagnostics.
  Offline, reject Deno `2.2.9` and `02.02.9` with status 69 and the exact
  minimum-version diagnostic. Accept `02.03.0` under its original directory
  name and check major and minor components wider than a shell integer.
  Hold the pipe open in a separate session after the probe exits successfully,
  with SIGALRM initially ignored and blocked. Require the reader deadline,
  failure status 124, capture removal and a free lock while the writer
  is still alive. With inherited `allexport` and `noclobber`, check a
  valid help listing larger than one Linux environment string and smaller
  than the probe cap. Pre-export names matching the local buffers. Require
  the exact offline attestation and empty diagnostics. Remove an empty
  GnuPG capture between the size check and the read. Require refusal
  before activation without disclosing the capture path. Also check
  a successful Deno probe with a NUL inside the installed version, refusal of
  each missing fragment or private media switch with status 69, the exact
  diagnostic and no attestation despite misleading help text, including
  wrapped examples that start with an exact option name. The external
  engine must also refuse those examples before planning or transfer.
  Interrupt each help reader on the last, leftmost option. Require the
  incomplete-list diagnostic even if the earlier examples cover all switches.
  Require it again when the last option was read successfully but the
  following read reports a distinct error instead of end of input.
  Omit `chmod` and `env` in turn from a private PATH. Require exit 127 and
  the missing command diagnostic before storage or registry creation.
  Without GNU `timeout`, require
  the ordinary empty-store refusal and a complete five-line attestation
  with installed fixtures. The test driver still uses GNU `timeout` for the
  lock-contention check. Hold the lock on another open file description
  and block SIGALRM for the manager only. With a one-second lock wait,
  rollback must return 75 with empty stdout and the acquisition diagnostic
  before the independent five-second deadline. Check that the lock can
  be acquired again after the holder exits.
  For invalid impersonation tables, compare the
  selected reply, the three yt-dlp probe records and the exact diagnostic.
  Require exit 69 before the Deno probe, with empty stdout and curl logs.
  A mixed table with a usable target must also reach the Deno version probe.
  Inject a write failure in turn at every version and attestation field and
  verify the exact prefix, the failure status and the priority of a failed
  probe over a secondary write failure. Further checks cover rejection of
  malformed timeout settings before external operations, same-repository
  release redirects,
  single-member non-symlink Deno archive extraction, immutable attested paths
  that survive later activation changes, preservation of identical cached
  binaries after transient probes or comparison errors, and verified repair of
  a damaged same-version binary without a rollback target, canonical and
  non-replaceable XDG path chains, independent registry-path validation,
  rejection of physical targets ending in LF without touching the neighboring
  name, continued offline lookup when only the optional registry is unsafe,
  exact single-line registry markers without symlinks, offline preparation
  with unchanged empty curl logs and a five-record stdout attestation even
  when an unsafe optional registry triggers a warning on stderr.
  Compare absent directory, link and journal entries with lookup failures
  confirmed by `lstat`. Exercise a looping parent even as root. Where mode
  0600 denies traversal, preserve both link identities and targets and the
  journal inode and bytes. For these lookup failures require status 73 from path
  validation and canonicalization, status 1 from reading `current`, inspecting
  `previous` and replaying the journal, and unchanged output variables.
  A searchable directory with no journal must still return success on replay.
  Acquire a pre-existing runtime update lock with mode 0640 and require its
  repair to 0600. Refuse missing descriptor or name metadata independently
  and matching malformed identities.
  Make the metadata read return the expected identity but fail after
  opening the runtime update lock, setting permissions and acquiring it.
  Also replace the named file after acquisition. Require status 73, a
  verification diagnostic naming the failed phase and both files intact.
  Reacquire the original lock independently and check descriptor closure
  before the shell exits.
  For a registered temporary, compare confirmed absence after removal with
  a looping parent. Require an explicit cleanup failure and preservation of
  the original directory on uncertainty. Both paths must close the held
  descriptor and retire the registration.
  For an explicit rollback with a regular file at `previous`, check both
  diagnostic lines, status 1, the file contents and the unchanged active
  target. Keep the specific cause for a malformed link target as well.
  Force ENAMETOOLONG only on the rollback target during replay. Confirm its
  identity relative to the open component directory, status 1 from the failed
  inspection and intact link identities, targets and journal bytes. An
  indirect old target must still allow recovery to a real earlier directory.
  Then extend the searchable root until lookup of each activation link and
  the journal fails with ENAMETOOLONG. Prove existence by directory descriptor,
  require status 1 from each operation and preserve the output variable,
  entry identities and journal bytes. Require one diagnostic for the
  inconclusive current link inspection without printing its long path.
  Check automatic and manual recovery on an uncertain lookup. Require
  same-version repair to leave both links intact with an unusable previous.
  The `runtime-compat` mock group exercises versioned paths containing spaces,
  Unicode and `=`. It requires status 69 and the parser diagnostic before
  planning or downloading on unsupported records, NUL, missing or extra LF,
  a changed key under `nocasematch` or path/version disagreement. It separately
  checks the minimum-version refusal of a well-formed older runtime,
  a first offline bootstrap that reaches the stable yt-dlp lookup once
  (curl exits 7, update returns 1 and neither current name is created),
  descriptor/path lock identity, repair of invalid active runtimes
  without a previous target, same-channel downgrade refusal, and a versioned
  engine attestation that avoids duplicate
  path/version/capability discovery, explicit invalid-`path` and
  invalid-`prepare` diagnostics,
  lock-descriptor isolation, repeated contention/double-rollback coverage
  (three cycles in ordinary validation and ten per dedicated stress run),
  interrupted-activation recovery with a regular journal retained on interruption
  and no journal entry (even a dangling symlink) after direct replay or public
  recovery. Reject empty, truncated, NUL-containing or miscapitalized records
  without altering the journal or links. Preserve both links and the journal
  when the active name is only a prefix of the recorded new target and the
  old link was absent. Refuse journal removal and require failure with the
  journal intact. Retry with a nonempty directory matching a temporary name.
  Require successful replay, removal of a stale file and preservation of the
  directory on both the replay and the next call without a journal.
  Refuse journal removal after activating verified local versions of both
  components. An optional update must perform only the release lookups.
  An interrupted automatic rollback must fail without a network request.
  Check the active targets and retained journals, then retry offline.
  Also refuse the first journal publication before the link switch. Fail
  the next active probe and test recovery with and without a further probe
  failure on the offered version. A successful local retry must attest the
  new target. If both probes fail, require status 1, an empty receipt and
  the old target. Verify the candidate inode and bytes, no repeated file
  requests and only one download set for a fresh installation.
  Check case-sensitive cleanup under inherited glob options, explicit/automatic rollback, and
  x86_64 asset names and refusal before provisioning on unsupported platforms.
  Count every runtime probe of one update. An unchanged pair needs one complete
  validation. A file changed during the release lookup must run all its probes
  again, while the other component keeps its result. Two equal but incomplete
  file identities must neither replace a validation nor authorize a request.
  After an explicit rollback, require that `update` skips equal and intermediate
  offers on the rejected channel without requesting assets. Include Deno
  versions with leading zeros. Allow a newer offer and changes of yt-dlp
  channel. After an intervening activation, verify that rollback uses
  `previous` even when it differs from `rejected`. An unreadable record must
  fail the update check, and automatic recovery must create none. Check the
  curl stall options in the call log. Simulate an error after the real rename
  of `current` and `rejected`. Verify status 1, the actual links, journal replay
  and diagnostics that account for possible changes despite the error.
- runtime marker cleanup before lock acquisition. Deliver TERM to the
  manager during successful allocation, successful or failed chmod and
  failed rename for each record. After interruption during allocation,
  forbid chmod. After successful chmod, forbid rename. Require no warning
  in those two cases. Require status 143, no unpublished temporary and an
  intact ownership sentinel when the second record is interrupted.
- temporary registration and retirement under process group cancellation.
  Gate the name and descriptor probes in that order during registration,
  then both name checks and removal. Check the arguments and distinguish
  device and inode on the name from device, inode and owner on the descriptor.
  Require TERM status 143, C-locale stat, the full sequence
  exactly once, no surviving child and no remaining work directory.
  Inspect the removal process before it executes the real rm. Require
  ignored HUP, INT and TERM, no inherited update lock and no pending alarm.
  Check that the real operation removes a nonempty work directory.
  Repeat the group TERM at the removal of a completed probe capture.
  Verify the bytes before release and the absence of the capture after
  exit, with one size check and a single removal.
  Refuse capture creation and removal, preserving the probe diagnostic
  without printing the temporary name. Interrupt reads of current and
  previous with partial output. One recovered read of current must keep
  the healthy version. An inconclusive second read must stop recovery
  without rollback or bootstrap. With a missing active version, refuse
  bootstrap if the lookup cannot establish whether `previous` exists.
  Reject a directory at previous or at
  the installed executable before allocating a download workspace.
  For Deno, return a plausible workspace path from a failed allocation.
  Do not register it. Refuse registration separately after a successful
  allocation. End signal deferral before returning failure, or exit 143
  if TERM was recorded during registration. Never start the transfer.
  For both components, deny read access to a regular cached executable.
  When the running user cannot read it, require only the two latest-version
  lookups. Preserve its mode, inode, bytes and activation links. Also exercise
  a readable copy without execute permission and a failed byte comparison.
  Inject HUP on entry to the actual EXIT cleanup before its first local
  command. Preserve both zero and nonzero statuses, retire each slot once,
  release the lock and keep the deferral flag out of cleanup tools.
  Refuse a journal lookup in ensure and rollback. Require one recovery
  diagnostic in each case. Distinguish an unsafe registry parent from an
  invalid data root and an unreadable identity from a changed one. Exercise
  a rejected staging link and a failed removal without a retry.
  Simulate HUP reentering the TERM handler before its status write.
  Require no transient HUP status and final status 143 both during and
  outside registration.
  Inject HUP at entry to EXIT after both immediate and deferred TERM.
  Require the original status, the three retirement calls in order and
  the final unlock.
  For ordinary exits 0 and 42, inject the first HUP immediately after
  saving the status. Verify that retirement cannot replay the request.
- runtime bootstrap cleanup on HUP/INT/TERM, including creation/registration
  windows, preservation of the first signal status and replaced inodes, partial
  install recovery, and lock retention until foreground writes and GnuPG cleanup
  finish; SIGKILL and probe-capture residue collection are outside this guarantee.
  Deliver each signal while the agent shutdown command holds its response.
  Release it with a failure and require exactly one attempt, the preservation
  warning, the original home inode, work directory removal, lock release and
  the signal status. A second attempt would succeed and must fail the test.
  At the staging boundary, require status 73 without invoking install for
  an existing file, directory or dangling link. Verify identities and contents
  after EXIT and exercise both a partial and a successful install on fresh names.
  Inject the first failure only after verifying the installed file and bytes.
  At the final executable name, require retention status 1 for absence, a
  live or dangling link and a FIFO. A directory or a loop in a parent component
  must return 2 with distinct diagnostics that omit the path.
  Under a UTF-8 caller locale, require the C locale for runtime identity
  probes. Refuse an unreadable component list with status 73 between two
  successful checks of the same path. Reject stat calls that return an
  empty root owner or two equal but empty or malformed lock identities.
  Verify each injection and repeat the real lock check before releasing
  the descriptor. Require the final cleanup marker even when the child
  returns zero. Fail each version split in turn for both update paths.
  Require both update warnings, no asset request and unchanged active links.
- package reinstall plus real previous-immutable-release -> current upgrade
  validation for RPM, using the exact previously published package
  bytes rather than rebuilding the previous version from source;
- preservation of a deterministic archive snapshot of the per-user
  managed-runtime tree across previous package installation and package
  upgrade, followed by allowlisted cleanup on final RPM removal and explicit
  the allowlisted cleanup on final RPM erase;
- package-cleanup integration coverage for a custom `XDG_DATA_HOME`, exact
  legacy `-gui` paths, preservation of unrelated similarly named files, and
  preservation of a portable ZIP/Git launcher;
- force realpath failure both without output and after a valid path was
  written. Require status 73 for the required data and runtime paths. For
  the optional registry parent and registry, require the original warning,
  a valid offline receipt and no write through the unverified path.
- the runtime registry test passes `HOME` with a trailing slash and requires
  the complete ownership record with the same home spelling used by cleanup;
- automatic launcher migration skips disabled-login and maintenance shells
  while retaining root, low-UID users, custom homes, and empty or unknown login
  shells. Final erase still considers accounts with disabled logins. In both
  automatic passes, missing and foreign-owned homes must not invoke a worker
  or warn. Verify one dispatch for a matching UID, distinct diagnostics on
  timeout, a symlink loop and owner lookup failure, and an explicit missing-home
  warning. Fail a read after the HOME field of a service record in each
  source (status 74 or apparent EOF) and a split after valid assignments.
  Keep earlier complete records and the other source, including an empty
  shell. Check a complete local last line without LF. No failed record
  or later line from the interrupted source may reach a worker.
  For both automatic actions, have the fake getent return 2 or 124 after
  producing a record. Require one warning, status zero and dispatch of
  only the local record.
  Neither worker may enter its action after observing a missing home
  or uncertain owner. Empty passwd and NSS sources must produce a warning;
- adversarial cleanup coverage for forged, multi-line, NUL-containing and oversized
  custom-XDG metadata, symlinked ownership sentinels, missing homes, terminal
  runtime symlinks, overflowing UID/GID text, and refusal of direct root cleanup
  for a non-root HOME. Break each diagnostic pipe before launching the
  helper. Check that the warning cannot replace status 64 for an invalid
  HOME. Test both excluded home names with and without a trailing slash
  through the predicate alone. Exercise cleanup and migration on owned homes
  with one trailing slash. Require their normal effects and preserve unrelated
  files. Reject double separators before normalization.
  Point the default data directory at a temporary directory and write its
  physical path to the marker without an ownership record. Check that the
  warning describes default cleanup. Verify the exact link target and
  compare an unrelated file in the physical directory byte for byte,
  including its final newline. Record each
  call to `cleanup_registered_data_home` in a test copy of the helper.
  Require exactly one call with the default path. A second visit can be
  silent after the first removal. Repeat with a valid ownership record
  for the physical directory. Both names are then eligible. Require
  cleanup of the runtime, ownership record and marker without a warning
  or damage to the link and unrelated file. Do not prescribe a visit
  count in this case. Retain the distinct-directory assertion.
  Include a non-UTF-8 byte in both an allowed
  name and one with a control character. Check both UTF-8 line separators.
  Under `C` and `C.UTF-8`, a root containing
  U+0085 must be preserved even with an otherwise valid sentinel. Verify
  rejection of the marker and completion of default cleanup separately.
  A lost reader must not interrupt default cleanup after a malformed
  marker or change the result of an exact legacy launcher migration.
  Fail stable Exec serialization against an empty Exec field and fail the
  template writer after a complete write against an exact desktop file.
  With an otherwise eligible direct launcher, fail the first writer or
  comparison and verify that an alternative schema cannot authorize removal.
  Require one fault receipt per case and preserve the original inode and bytes;
- refusal to traverse symlinked intermediate cleanup components beneath
  authorized XDG roots, covered once by each full-suite environment;
- explicit production RPM-v4 pinning plus a dedicated RPM-v6 fixture that
  qualifies multi-signature ordering/corruption semantics once in package PR
  CI; the final release signature is independently checked on the signed RPM;
- exact same RPM artifact tested in Fedora `fresh` and `ffmpeg-free`;
- current stable yt-dlp compatibility in addition to the minimum supported
  version;
- exact release asset inventory and immutable-release/asset verification.
- a separate read-only post-publication job that freshly downloads the public
  release and proves byte identity with the tested Actions artifacts, rechecks
  `SHA256SUMS`, and verifies provenance against the exact tag commit.


### Final-validation scope

Multitrack catalogue, selection and assembly changes additionally require:

```bash
python3 -B tests/art-tracks-integration.py
python3 -B tests/art-subtitle-integration.py
python3 -B tests/art-media-integration.py
python3 -B tests/art-media-integration.py --real-tools
./tests/mock-integration.sh --group gui-progress
./tests/progress-monitor-integration.sh
./tests/private-aria2-plan-integration.sh
```

Require the GUI to refuse a truncated audio or subtitle choice even if the
first ID is valid. Keep the successful two-track handoff as a control.
For the output, the source, the pre-remux baseline and the retained
components, remove, add or rename a packet evidence key, then try non-object
entries for each stream. Require an inventory refusal before comparing those
clocks. Keep evidence in sync when removing a stream from a test fixture.
Check the retained inventory once per validation and reuse the checked
streams in video-then-audio order. Change a retained audio language and
require a refusal before comparing clocks.
For media validation, distinguish missing or unavailable stream origins from
invalid ones at duration, packet probing and final comparison. Exercise flags
and packet presence with Boolean and fractional impostors as well as integers.
Reject missing, non-text, malformed or repeated expected subtitle IDs before
the first probe and before the independent reference reader opens a file.
Use the catalogue key grammar and only one default in the valid pair.
Start from a valid two-track reference. Omit or corrupt the same selection,
plan or subtitle source digest on both sides. Also vary just one side.
Refuse every invalid binding before opening even the first SRT, including
a mismatch on the last track. Preserve the absent unselected reference.
Check both saved and extracted cue times against integer 0 and 1, equal
Boolean and floating values, and malformed metadata or cue maps. Require
parser import and child setup failures to retain their causes without a
cleanup attempt on a process that was never acquired.
Inject a selector failure after FFmpeg startup and refuse signal delivery.
Check both a collected nonzero exit and two expired waits. Only the latter
retains the cue files for the enclosing supervisor. Both must preserve the
original exception and close the selector and output pipe.
An interrupted launch retains a pending owner even without a returned
child handle. A confirmed pre-exec limit failure clears that reservation.

Deliver a manifest one byte at a time with a fixed length and with chunked
encoding. The analysis deadline must stop the read between two arrivals, close
the response and leave the cache empty.

The language fixtures keep script and region through selection, independently
and together. For script-only tags, check full and forced choices alongside
adapted siblings identified only by filename or title. Verify the ordinary
source survives and reject the preceding catalogue policy at apply and resume.
When updating the script table, use the public four-letter `Type: script`
subtags from IANA, omitting the private-use range. Keep a negative case
for an ordinary four-letter word before a possible role suffix.
Exercise numeric regions, primary-language mux tags and invalid trailing subtags.
Vary the case of the language key in source and final stream tags. Check a
valid baseline before changing only its language. Reject contradictory or
repeated tags, including repeated language keys and repeated parent objects
in raw probe and private input. In the final inventory, exercise duplicate
titles, encoder names and durations with different key casing and both equal
and conflicting values. Refuse non-text tag values even under allowed keys.
Check that a rejected component record leaves both files intact. Distinguish
an omitted source tag from null. Accept mixed-case `und` on source audio
and the pre-remux baseline. For a known selected language, reject `und-Latn`
on the source and reject `UND` on the final track. Keep final omissions
specific to audio selected as `und`.

The GUI selection fixture delays the reader until the parent has sent
both progress records and closed the FIFO. Require 0, 100 and EOF in order.
A failed channel open must report the specific error before any dialog
child is registered, even if stderr is a pipe without readers.
After successful dialog completion without a catalogue, distinguish a
confirmed engine failure (65) from a zero exit without output. Preserve GUI
status 1 in both cases. Show the engine status only after collecting it.
Veto the first group observation and require the second to recover status
65. With both observations inconclusive, report that the catalogue could
not be confirmed and leave collection to EXIT. Verify the final worker
status, progress events and absence of a published catalogue in both cases.
On a cleanup mismatch, show the expected and observed statuses and whether
the engine recorded its refusal.
For the delayed reader, require a wait for the registered Zenity PID after
the first confirmed exit, without another probe.
For a stalled analysis dialog, require 21 observations across 20 pauses
and the specific error. Retain the dialog PID through EXIT and avoid a
replacement window.
Fail each polling pause independently with a live child. Check the channel
state at injection and its closure before shutdown, the technical status
and the fixed diagnostic when shutdown remains unconfirmed.
The fixture reaps its own child and checks the raw wait status.
Exercise the stalled dialog with both known and unavailable identity.
While a registered PID still responds to a liveness probe, failed stat
reads must prevent both signal delivery and an unbounded wait. Check the
dialog and progress monitor slots independently through both shutdown phases.

The catalogue suite belongs to the canonical static schedule and keeps raw
ambiguous track/manifests in its fixtures: Japanese audio under a French global
version, full versus forced translations, German MAL mixed into `de-forced`,
the Japanese-labelled French alias, comfort audio, audio description and Unicode
format IDs. French, German, English, Spanish, Italian and Polish labels are
tested independently of the track language. Technical roles, dispositions,
resource names and multilingual labels must exclude the same tracks before
automatic, custom or all-track selection, at replay and on older checkpoints.
Keep unmarked neighbours, ordinary translations and forced tracks. No eligible
audio must stop planning. Audio-only replay must contain one admitted format.
Local HLS fixtures check actual requests independently of the final track count.
An ordinary title repeating its language code must remain selectable. Check
the exact private reason for forbidden tracks, stale policies and invalid IDs
before the first selection dialog, with a generic public refusal in each case.
Exercise the embedded GUI reader in both rows and choice modes. First prove
the valid Japanese audio and French subtitle exchange, then vary the schema
version, messages, disabled subtitles, duplicate JSON keys, numeric overflow
and nesting. Require status 65, empty stdout and the exact public diagnostic
for malformed state. A second hard link must also invalidate a private file.
Synthetic DASH descriptors test representation attribution and refusal of
ambiguous identities. Read shared descriptors once per adaptation set with
a valid representation. Check their order, independent nested values and
the combined 32-descriptor limit. Empty sets ignore unused descriptors.
In the multitrack inventory, reject non-text codec types with the same
diagnostic as unknown streams. Exercise video, audio and subtitle positions.
Allow an omitted attached-picture flag or integer zero in this inventory.
Reject false, a floating-point zero, null and empty collections as well as
nonzero flags. Keep the ordinary publication summary's separate requirements.
Exercise ISO 639-1, ISO 639-2 bibliographic and terminology aliases on
source audio, final audio and subtitles. Check the written remux arguments
and keep mismatches and malformed regional suffixes as negative controls.
Verify that the bounded final stream query asks for chapter IDs without
a separate probe. Reject chapters, video titles or languages and extra
active flags in the final output. Keep removable source metadata valid.
Reject arrays and objects in expected audio and subtitle roles with the
same diagnostic as an unknown role. Require status 65 and no remux arguments.
A late audio partial replacement must invalidate resume authority. Check
stream titles and dispositions on audio-only output as well.
Use the real helper for an empty subtitle choice. Inject missing, truncated,
NUL-bearing and extra records at the engine boundary. Require status 65
before progress or workspace creation even with case folding enabled. Keep
producer errors distinct and check the exact list at the 32-key size limit.
Excessive metadata nesting in either an expectation or a probe must yield
a controlled media refusal. Check the original classifier exception internally
and a single fixed diagnostic with status 65 and empty stdout at the CLI.
Generic `transcribes-spoken-dialog` does not exclude a full translation.
Check inherited, overridden and explicitly unknown download durations
against component-specific seconds. Replaying a missing, Boolean or changed
duration must fail for video and every audio, even when the plan is unchanged.
Use one-second components to exercise true and 1.0 in place of integer 1
at the root, in the chosen formats and in the replay inventory. Check the
audio-only replay as well. Reject numeric zero in place of a false live flag
and a changed live flag on the root or its selected download.
Accept the inclusive media clock boundary of 9,000,000,000 seconds. Reject
both integer and fractional excess at selection and on a retained source
with a recomputed plan digest, before any measured-duration fallback.
Automatic-selection regressions cover identified French/foreign originals,
single-language sources, unknown or ambiguous originals, deterministic fallback,
missing complete French subtitles, and multiple audio defaults. Independent
selection modes retain explicit choices and reject obsolete selection states.
Discovery must fetch only master metadata. Exercise ordinary audio and
subtitle aliases with and without URL fragments before display. Check the
selected format and original URL, distinct queries and header scopes, and
separate DASH representations on a master with a fragment. Check mixed
spellings of one master with and without a fragment. Expect one request,
preserved replay URLs and the same role exclusions. Reject conflicting
headers before fetching, including an upper-case scheme. A different query
still requires its own request. Exercise both orders of unknown and known
keys for one request, including repeated DASH representations. Keep separate
representations, quarantine conflicting primary languages and reject an
excluded alias in either order. Reject private v5 through v9 catalogues and replays.
For subtitles without an HLS rendition, exercise a forced suffix with a
missing, null or explicitly false flag. Check that the forced rendition
cannot displace the ordinary French translation. Exercise the numeric
flags 1 and 1.0 in both subtitle and audio accessibility metadata.
Reject the preceding private catalogue policy at apply and during video and
audio-only replay, including otherwise consistent saved metadata.
Reject empty audio and subtitle labels before selection. Pass Unicode
titles through the resource writer in both modes with a scaled 64 KiB
reader limit. Check the replay size, exact title and source provenance
without changing the 16 MiB production limit.
Exercise null rows, missing IDs, exchanged private rows, changed labels and
replacement sources under the original catalogue ID for audio and subtitles.
Require status 65 before any fetch or output, including when both copies of a
label change. On replay, exchange only the frozen IDs, sources or identities
and recompute the plan digest. Require the exact provenance refusal.
Also reject a missing or exchanged private video source and a different
expected video or audio format ID. On replay, remove or change
the delivered HLS protocol across the selected tables and recompute the plan
digest. Require refusal even if the recorded original is changed too.
Also change only the private catalogue protocol before selection and verify
that no subtitle fetch occurs. Exercise both HLS protocol spellings.
Unknown or contradictory subtitle languages are retained
in private quarantine, never selected or fetched. Consistent distinct resources
remain available, with selected alias content compared after confirmation.
For content-based aliases, exercise direct WebVTT resources and HLS segments
with a valid signature, an invalid signature and invalid UTF-8. Compare
the original bytes. Preserve distinct timelines across clock changes,
reject unsupported directives in each alias candidate before requesting
its segments, and check that malformed rendition quotes stop discovery.
Resuming a plan
that removed an alias must verify a proof that binds the segment timeline.
For copy-only media comparisons, reject matching missing or placeholder
codec names even when packet timestamps match.
The none mode must make no subtitle resource requests. Regression coverage
includes obsolete/forged provenance attempting to restore a quarantined track.
The GUI mock requires exactly two checklists, Cancel/Continue only, and No
subtitles first. It checks recalculation after audio Continue (French, foreign,
multiple defaults and unknown or `mul` language), coherent checked/default
labels, explicit overrides, empty choices, and conflicts redisplayed with an
error and unchanged checks before any handoff. Both cancellation points, all
audio by checking every row and a fresh catalogue for a new URL are covered.
For each simulated action the test requires a completed receipt with the
stage, occurrence, answer and status. An interrupted mock cannot prove a
cancel. The private fixture rejects mock diagnostics on cancellation.
For malformed choices it checks a digest of the response actually read by
the validator, then checks the specific refusal. Public catalogue failures
must carry the helper's expected reason. A failed or canceled
selection must leave no handoff entry, even a dangling symbolic link.
Block the initial draft move and the log open separately. Require the full
fixture path in the filesystem diagnostic, status 73, empty stdout and no checklist.
Only the failed move may leave a valid recommendation in the draft.
Send the initial rows to `/dev/full` and require status 65, empty stdout,
only the two fixed diagnostics, no dialog and no handoff. With two marked
originals and two full French translations, check both notices before
audio confirmation and only the translation notice afterwards. The dialog
must offer No subtitles as the initial choice.
Public-document
assertions in `test-static.sh` check the equivalent generic English/French
guidance without restricting technical fixtures or historical release records.

The subtitle-reference suite belongs to the same canonical schedule. It
independently parses raw STYLE-before-cue fixtures, BOM/line endings, cue IDs,
Unicode/entities/line breaks and legitimate overlaps, and tests empty/partial
conversion despite exit zero. Extra blank separator lines in WebVTT and SRT
must preserve cue IDs, indentation and internal line breaks. Vary separators
across a fragment boundary and check both repeated and distinct IDs.
Exercise NOTE, STYLE and REGION as identifiers before a timing line.
Check that a decoder dropping a NOTE cue or mishandling a nonbreaking
space fails the probe. Verify that a real conversion that loses text
after a successful probe is still fatal.
Keep space-only lines inside cue text and refuse ambiguous adjacent timings
before publishing a partial subtitle.
Fragment repetition, nonzero X-TIMESTAMP-MAP,
single-application mapping and unsupported discontinuity refusal are explicit
regressions. Test both directions across zero on the 33-bit clock, the
ambiguous half-cycle boundary, and unmapped empty fragments between
repeated cues, including discontinuities and missing anchors.
Join two native cues after a fragment without a final LF. Require both raw
timings to survive, and refuse broken raw fragments, an unrelated invalid
merge or joined timings without evidence of a missing LF. Repeat with
two empty fragments between the cues. Reject changes to the second cue's
text or timing before writing any prepared SRT. Split a class definition
and its use across fragments in both orders. Check that an
unrelated class stays admissible.
Source counts are never obtained through the demuxer under test.
The standard-mode normalization compares display text with WebVTT entities
decoded once, literal SRT ampersands preserved, line endings normalized to LF
and useful markup interpreted; it preserves
duplicate cue multiplicity and exact normalized millisecond times. At a
fragment boundary, a change of local origin can describe the same interval.
Verify that equal 90 kHz endpoints still deduplicate and that distinct
endpoints survive even when they round to the same SubRip times. For
identical display intervals and text, exercise both faithful and lossy
zero-status SRT copies after both positive and negative WebVTT probes.
Ordinary cues must avoid that extra probe.
Run the subtitle helper with a missing FFmpeg executable and with an
existing output record after successful preparation. Require status 65,
empty stdout and the same neutral diagnostic. Verify that the missing tool
leaves no reference and that the existing record retains its exact bytes.
Check the same helper with regular and unbuffered Python output. Compare
the exact successful summary with the refusal on `/dev/full`. Both output
failures must return 65, report the failed summary and leave a readable
reference for the selected plan. With stdout closed at startup, check for
status zero and no summary on either stream.

The media suite's unit tests belong to the canonical static schedule. Its
`--real-tools` qualification additionally requires actual yt-dlp, FFmpeg and
FFprobe and loopback sockets; the real-tools repository entry point runs it
as well. If a managed signal cancels a media engine capture, the suite must
stop before the next case, finish case and class cleanup, and return 129,
130 or 143 for HUP, INT or TERM when cancellation was the first failure.
An unrelated `SystemExit` remains a test error even with the same code.
The signal witness collects an actual child before injecting each signal.
A separate callback failure checks both orders. A signal during rescue
still stops the suite while the earlier failure determines its verdict.
If the case expects and catches that error, cancellation still prevents a
successful result for the shortened suite.
The long-GOP case supplies its own metadata through its instance environment
so interruption cannot leave the shared seed overwritten.

The synthetic HLS video/audio/WebVTT sources include excluded tracks and
distinct audio tones/subtitle text. It exercises the production engine and
checks one video/one Japanese audio/one full French subtitle, one video/three
audios/four admissible subtitles, and one video/one audio/no subtitles.
The no-subtitle scenarios also exercise automatic and all-audio CLI choices:
HTTP request records must contain no subtitle playlists or WebVTT payloads,
no subtitle preparation/conversion progress may appear, and FFprobe must
report zero subtitle streams. The engine boundary regression runs the real
language selector with `PYTHONIOENCODING=cp037`. Empty selection must bypass
workspace creation, acquisition and reference construction. The track CLI
test checks the exact ASCII records under UTF-16 and cp037. A short write
or absent stdout must fail with status 65 and the controlled diagnostic.
The same empty-selection fixture checks both argument-producing CLIs using
a healthy stream, a one-byte write, absent stdout, buffered output to
`/dev/full` and unbuffered output to a full nonblocking pipe. Check the
complete expected array, write arguments or pipe fill, application status
and exact diagnostic before accepting the result.
The raw synthetic alias includes conflicting own-language metadata; requests
to its second origin must remain absent, including when every admissible track
is selected. Decoded audio and re-extracted complete SRT cue lists verify real associations,
exclusions and exact timestamps. Nonzero source origins and a relative audio
delay and video B-frames qualify the common-clock merger and remux options. Negative
controls cover per-stream truncation, missing/extra tracks, language/default/
forced mismatches, stale provenance and retained-file collisions. These checks
are independent of optional network observations on the live provider; they do not
qualify a complete real programme, geographic availability, or the graphical
appearance of native Zenity dialogs.

Check the full order and deadlines of filtered probes for a multiplexed
baseline and final MKV. At 1, 1149 and 8192 MiB, require 60, 347 and 1800
seconds respectively for audio tails, sparse subtitle packets and extraction.
Keep metadata, initial packets, video tails and isolated components at 15
seconds. Verify that steady output cannot extend the overall tool deadline.

With a nine-second video and 8.5 seconds of measured audio, feed the
packet probe's evidence into the validator. Require a tail threshold of
eight seconds when the requested audio duration is missing and 7.5 seconds
when 8.5 seconds were requested. Reject a tail one millisecond short of
either threshold.

Longer synthetic sources with widely spaced video keyframes additionally check
that packet-tail probes reach EOF in both source and remuxed containers. A
fixed-length interval after an inexact seek is not a comparable media endpoint.
The five-second initial A/V windows pair individual packet occurrences in
presentation order, including repeated PTS. Every packet strictly inside
the shared window beyond one tick of either edge needs a distinct peer.
Edge packets may differ between reads. Keep one or three packets of the
initial five-second read and remove the rest through the cutoff. Require
a refusal in both directions even when the last packet of the file stays
intact. Accept an extra packet within two ticks of the cutoff, including
a reordered video packet following that boundary in the longer read.
Among maximum-cardinality pairings
covering both interiors, the comparison preserves all exact PTS matches
when jointly possible. For a repeated PTS, reserve the number of common
occurrences. A shifted neighbour may need the first occurrence and an
exact match the second. Exercise both directions with a single comparable
DTS and with an altered DTS. If an exact match needs a different occurrence
or conflicting exact matches prevent that choice, an ambiguous known DTS
within the same one-tick neighbourhood fails the qualification. A wider PTS gap separates independent groups of candidates.
Remux H.264 with B-frames at 24000/1001 and 60000/1001 fps. Compare
independent packet endpoints and preserve the last frame. Exercise a
rounded PTS and a truncated duration on the same unique video packet.
Reject a changed payload, missing decode clock, tie, inconsistent declared
end, off-grid value or a two-millisecond shift. Keep the ordinary tick
bound for all other video cases.
An absent initial DTS supplies no comparison. If both windows report DTS,
at least one pair must have two known decode timestamps.
Clock tolerances remain unchanged; altered clocks and truncated media must
still fail. AAC terminal-frame regressions cover two successive copy remuxes:
either preserving the shortened final duration or proving its bounded nominal
representation is valid. They compare every AAC packet's count, SHA-256, size,
PTS and DTS without requiring a remuxer to change the endpoint or regenerate
a duration tag. Deterministic fixtures separately exercise preserved and nominal
durations, including both permitted duration-tag representations.
Tie the maximum PTS on either side, with identical and distinct packet
contents in both orders. Refuse the partial AAC exception in each case.
Retain ordinary clock comparisons and allow a later unique maximum to
supersede an earlier tie.
For a two-sample terminal AAC frame, check the last packet hash and
count on a real copy. Exercise a duration tag including the measured codec
delay. Reject unequal, malformed or oversized delay counts and a declared
endpoint derived only from a negative first PTS. A shifted timeline must
not change the measured codec delay.
For preserved packet ends, a duration tag may also describe the full observed
packet span, including negative AAC priming timestamps. That value is derived
from the actual packets, never a fixed offset or a larger clock tolerance.
Missing terminal packets, changed clocks, packet identities or inconsistent duration
metadata must fail. Exercise truncation with real copies. Replace the saved
terminal packet on either side with a non-object and require a controlled
timestamp refusal before any AAC exception can apply.
Reject a present non-array `packets` field at the probe boundary, even
for an empty object or string. In both packet windows distinguish a malformed
section from an omitted or empty array, which supplies no packet evidence.
Exercise malformed decode times in both packet windows and the explicit
unavailable value. Reject invalid single-stream indices before selecting
packets. Check component helper import failures and require exact integers
in the recorded directory and file identities before removing components.
Network-destination regressions preserve completed multitrack components
and intermediates on validation refusal while cleaning private authentication
metadata, and retain normal cleanup for incomplete transfers and successful
publication. Replaced paths and independent cleanup refusals remain protected.
Rename a retained file during either root listing. Require a refusal and
preserve both its contents and the untouched scratch file. Exercise malformed
completion markers across registries, an unrelated final name in the same
reserved family, and integer-valued floats in both manifest identity pairs.
A barrier after a real successful worker reap checks the cancellation handoff;
an old successful planning status cannot preserve an interrupted new transfer.

Multitrack final validation uses each video/audio stream's own timeline and packet
tail, plus the selected-source expectation. A long subtitle or container does
not compensate for a truncated media stream. Every selected subtitle must
contain packets. Plan provenance and policy are required even when the MKV
does not carry an accessibility disposition. Inspect both source and final
stream tags and dispositions so remuxing cannot hide positive evidence. The exact subtitle contents and
decoded audio are checked by synthetic qualification, not by downloading the
source media twice in production.

Container duration and stream presence alone do not establish that media is
complete: physical truncation can preserve both. The real-tool regression
therefore checks a metadata-parseable truncated fixture at publication.

Final publication still checks the expected content-video/audio streams and
retains the HLS-specific duration guard. One bounded FFprobe JSON summary now
supplies stream types, attached-picture dispositions, `start_time` and
`duration`. In the ordinary summary, every stream must be an object. Each
video requires an explicit integer `attached_pic` of 0 (content) or 1
(cover). Check both orders, audio without a disposition, missing or malformed
flags including booleans and floats, and a bad entry after a valid pair.
An absent `format` section, an empty object or unavailable times still
permit structural validation. Reject any present non-object `format`,
including false or empty values, without assigning a partial summary.
For immediate FFprobe exits 124 and 137, require status 65, no published
result and the stable `probe-timeout` reason. The diagnostic must leave
both a timeout and an early process exit possible.
For the supervised track probe, test the same statuses at the source,
remux and final boundaries. Distinguish an incomplete probe from a
selection mismatch. Check the final machine events and diagnostic.
For both source and remux, check that 124 and 137 report an interrupted
check. Verify that 23 and 65 report unconfirmed tracks and identify
the affected stage. The media helper can return 65 on its own timeout.
Keep the ordinary refusal reason for 23. Exercise 129, 130 and 143 with
and without an engine cancellation request and require silent interruption.
For catalogue preparation, check that a pending shutdown takes priority
over both success and failure. Require the original diagnostic for a
normal refusal and none for interruption. For the component timing probe,
count the stage diagnostic once on refusal and never on cancellation.
With a selected subtitle, simulate a build returning 65 after saving the
reference. Keep its summary diagnostic and report incomplete preparation
without claiming that subtitle validation failed.
For track validation, interrupt the helper alone with HUP, INT and
TERM in the source, remux, final and audio-only paths. Require the
injection marker, child status, unchanged input, no publication and
engine status 129, 130 or 143 respectively. A separate refusal at 23
must still yield 65. After a successful final probe and validation, inject
the same four outcomes into local `share-media` alone. Check its source,
identity and state arguments, preserve the three interruption statuses
and require 73 with the read-access diagnostic for the ordinary refusal.
Refuse the source identity separately and require 73 without a sharing
call. In each final case, authenticate the private record and its parent,
then verify that cleanup removes the temporary and no result appears.
The coordination test substitutes the tools and supervisor, signals a real
child and exercises the actual engine consumers.
For converted local audio, reserve a WebM name and supply an Opus result.
Use both registries and the real result-file setup. Substitute the media
validation and interrupt only the sharing helper at the read-mode change,
once with the file present and once after moving it away. Require the
injection, status 143, no receipt and two passive records naming the Opus
file. In the moved case, require the checkpoint warning and absent resume
binding, then restore the file before retrying. An uninterrupted control
must publish the exact path and grant read access. All three retries must
refuse the completed name before admission without changing either record
or the media bytes.

For a separate workspace, use the real publisher and redirect progress
to `/dev/full` after the destination record passes verification. Require
status 1, no result receipt and intact media. Both passive registries must
retain the published name without owned files or a resume binding.

Exercise the FFprobe summary, duration and stream-tail paths with
interruption statuses from the probe and both Python parsers. Confirm
the exact probe and parser sequence, no fallback after interruption,
and priority of the engine's own INT request over a child status of 143.
At the Bash boundary, exercise a read that assigns values but returns failure.
Reject missing fields, another record and out-of-range or malformed times.
Preserve explicit unknown times and bounded signed starts and nonnegative durations.
Malformed evidence must produce `probe-error` and status 65 before the
tail check or publication. Keep the retained file intact. For both
`probe-error` and `probe-tail-error`, require the advice to identify the
failed media check without assuming that FFprobe started. The real-tool
mutant changes only the decision on already validated integer flags.
When finite timeline metadata is available, a second probe seeks near the
declared end and requires the final required A/V timeline to reach within 2% of
that timeline, with a one-second floor. Audio mode requires audio to reach that
boundary. Video mode requires content video and audio structurally and accepts
the tail when either required stream reaches it, so a legitimate longer audio
tail does not turn a valid video into a false truncation. The tail probe reads
packets from a near-tail interval to EOF and is bounded by the same 15-second
deadline; it does not decode the complete media. FFprobe 9.0 can return no
packet for an open-ended interval, so the mocks refuse an interval without the
explicit end past EOF. If finite timeline metadata is
unavailable, the structural validation remains the fallback.

Simulate a successful probe whose captured input is missing at read time. A lost
summary must fail without changing the output variable. A lost HLS duration
must leave an explicit unknown for the remux guard. A lost video packet
report must give `probe-tail-error` without trying audio, even when audio
would reach the threshold. A missing packets array also fails. An explicit
empty array or a parsed short video permits the audio fallback. If the
audio packet report then goes missing, require `probe-tail-error` after
both selectors and keep the audio confirmation flag false.
No case may print the private capture path.

When only audio confirms the end of a video, require success, the original
media and a path-only receipt. Check for one warning on standard error and
none on standard output. A CLI run must leave no GUI marker. Verify the
exact completion dialog text with the warning for a short video track and
without it for audio or a complete video. Reject two short tracks without
the success warning.

For each HLS duration probe, require one complete LF-terminated ASCII
decimal record. Reject embedded NUL, surplus records and partial lines.
Check the full value against 9 000 000 000 000 seconds before truncating
to microseconds. Exercise the exact bound and a sub-microsecond excess.
For an excessive source duration, verify exit 65, the retained source and
the absence of both MKV and result file.
For unknown source and remux durations, require exactly one successful
empty probe reply for the expected input. Bind the temporary MKV to the
recorded FFmpeg output. A failed probe with no stdout must fail the test
even if the engine rejects the download with the expected status.

The permanent real-tool regression injects a metadata-parseable physical
truncation immediately before final validation and requires exit 65 with no
published result-file. The mock suite separately qualifies the tail threshold.

Race-sensitive qualification continues to repeat process-group cancellation,
PGID publication, quiescence, and clean-restart scenarios. Every asynchronous
GUI-child launch uses a short signal-registration critical section: the first
HUP, INT, or TERM received before the relevant PIDs are recorded is deferred,
then replayed immediately after registration so cleanup never loses a child.
The mock signal group exercises the worker boundary with the production
registration and cleanup functions in the exact launch-handler-PID-replay
order. A static ordered-source assertion binds that composed regression to
`start_download_worker`; adjacent blocked-entry and blocked-progress scenarios
independently deliver real HUP, INT, and TERM signals. The blocked-entry scenario
retains its outer watchdog. Blocked progress separately bounds preparation and
shutdown to eight seconds each, with all readiness markers sharing the first
deadline and an additional 6000-ms shutdown assertion. A single readiness
observation requires the GUI PID file, worker and Zenity markers together.
Keep the start and post-delivery uptime, observed exit duration and total
through reap and custodian shutdown separate. Only the complete elapsed
time determines the additional shutdown assertion.
Include the two pre-created call counters in this observation for phase
diagnosis without recording arguments. An empty set or a missing member
cannot satisfy the marker predicate, even if the first path exists.
Exercise the predicate independently of the real timeout. Clear inherited
progress capture for this blocked dialog only. Otherwise the worker can
wait for a progress read that Zenity defers until worker readiness.
The test-only observer
pins the direct child identity and preserves the real Bash wait status. Both
scenarios retain watchdog status 124 as failure even if diagnostic rescue later
produces an expected signal status. This separation avoids the version-specific
semantics of delivering a signal from inside Bash's `DEBUG` trap while retaining
both behavioral guarantees.

## GitHub Actions

Fedora 45 x86_64 is the only officially supported platform. The standard GitHub runner hosts containers from the official Fedora registry. Check `/etc/os-release` for the userspace and `uname -r` for the shared host kernel. A container run qualifies the userspace. Only a native Fedora 45 Workstation Wayland session qualifies the graphical platform. The runner checks `uname -m` and the RPM architecture before qualification. All three FULL runs use x86_64. The current matrix exercises 123 tasks with 186 Zenity headless tests across those runs.

The five qualification workflows run on pull requests, with manual dispatch
available for diagnostics. Each checks event/checkout identity, version
coherence and Bash syntax before its own qualification jobs. `shell.yml`
qualifies Fedora 45 with root and ordinary-user permissions. Package, real-tool,
FFmpeg and stress work need not wait for that complete shell contract. Root
jobs retain `needs: identity` and downstream package/shard dependencies.
This avoids four allocated runners polling for shell completion and overlaps
independent qualifications. Cheap local failures still stop that workflow's
fan-out, but a later functional failure can occur after other work has started.
The tradeoff improves successful PR latency rather than minimizing work on
every failing PR.

The stress aggregator requires all four shards, ten runtime-manager cycles and the other qualified workflows. For a protection migration, require the new Fedora non-root and Git-free archive checks after both have actually passed on the candidate.
Manual current-stable checks remain independent diagnostics.

`codeql.yml` checks GitHub Actions, Python and Rust on main pushes, PRs targeting main and manual dispatch.
`promotion.yml` runs on main pushes and checks
qualification identity without running the suites again. `release.yml`
independently requires the same proof before building, even if the main
promotion run was skipped, cancelled or failed. No successful main status,
cache, version string or artifact filename can substitute for source proof.

### Content qualification and promotion

`scripts/ci-validation.py` uses authenticated, read-only GitHub API responses.
Each qualification workflow has a job named `Source identity ${{ github.sha }}`.
GitHub resolves that name from the event; the isolated job checks that checkout
HEAD equals this SHA before any dependent test job. For a PR this is the virtual
merge, while Actions REST `run.head_sha` identifies the branch HEAD. Do not
confuse these identities or infer the tested merge from `head_commit.tree_id`.

Promotion requires one merged PR for the exact squash commit, an ancestor of
canonical main; the five expected workflow IDs/paths and latest PR-head runs;
their latest attempts and complete expected successful job inventories; and
equality of the **entire** qualified and promoted Git trees, including scripts,
workflow definitions, pins, documentation, file modes and test parameters. The
virtual merge parents must be the squash parent and final PR HEAD. This supports
the repository's enforced squash policy and deliberately refuses other merge
shapes or a changed base. A deleted fork, missing Git object, disabled workflow,
unknown/skipped job, pagination overflow, unavailable API or concurrent change
of run/attempt fails closed. The current-stable real-tools job is the sole
expected skipped job in PR evidence. GitHub clears some run PR associations
after merge; the verifier uses the authoritative squash-to-PR API relationship
and exact Git parent identities instead.

A historical qualification of immutable content does not expire merely because
time passes. Obsolescence is concrete: changed tree/base/head/parameters,
workflow identity, newer failing or unfinished run, or withdrawn/unavailable
GitHub evidence. Timestamps must remain well formed, non-future and consistent
with the run. Manual current-stable diagnostics detect upstream
movement; release installation, signer checks and previous-release verification
inspect current external inputs independently. Latest run/attempt identities
are re-read before accepting the proof; an older success never masks a newer
pending or failed run. No PR artifact, cache or attestation permission is
introduced. The trust root is GitHub's authenticated run/job records plus
immutable Git objects and the reviewed workflow definition in the equal tree.
This proves what the source passed with the qualification environment; it does
not claim compatibility with every future distribution update.

Both permanent Fedora checks install the same reviewed wheel from
`scripts/dev-tools/yt-dlp-requirements.txt` with pip hash checking.
The shared-destination check must install all impersonation prerequisites, run
the real GUI/CLI fixture and stage its evidence. Each step must succeed.
To inspect a historical release, use its signed tag's checkout and its own
source verifier. The historical run identities and job inventory belong to
that tree. Run the current verifier for the current PR and promotion.

An authorized maintainer can inspect a merged candidate without publishing:

```bash
python3 -I scripts/ci-validation.py verify --commit <full-squash-commit-SHA>
```

Provide `GH_TOKEN` through the environment. Never put it in command arguments.
The command returns the qualified tree, PR number and five run/attempt/source
identities. There is no automatic fallback that runs tests or accepts incomplete
evidence. If a newer attempt fails, explicitly correct the cause or rerun
**all jobs of the original PR workflows** under the normal authority, preserving
event/source identity. Their independent qualifications may run concurrently;
the final required gate still needs the complete successful cohort. Then retry
promotion or release from the exact existing tag. If
original runs/merge objects/fork identities are no longer available, prepare a
new normally qualified PR and a new version/tag under the usual authority.
An old tag predating source-identity jobs cannot use this new proof protocol.
Manual diagnostic dispatch runs do not replace PR evidence.

| Class | Content and place | Reuse |
| --- | --- | --- |
| A | Event/checkout identity, version, syntax; formatting, ShellCheck, static and workflow contracts early in shell CI | Cheap rejection before costly work |
| B | Three Fedora 45 x86_64 FULL runs (checkout, non-root checkout and Git-free source ZIP) | Once in each complementary environment on PR |
| C | Git-free source, pinned real tools, Fedora FFmpeg compatibility, signal jitters, native package candidate qualification | Once per candidate tree; complete required gate before merge |
| D | Tag/signer/main/version, final ZIP identity, release build/sign/install/upgrade, newly resolved distribution runtime, provenance, immutable assets and public download | At release, on final objects and current external inputs |

The full source archive is qualified once on PR without `.git`. At release,
`scripts/release/verify-source-archive.py` compares the ZIP commit identity and complete
paths, extraction modes and bytes with the immutable Git blobs, reading members
without extracting or executing them. Its strict Git ZIP format rejects altered
inventory, unsupported metadata and content; a new intentional archive/export
format needs a corresponding verifier change. RPM construction is inexpensive
relative to qualification, so release builds new candidates and tests their
final bytes. Cross-run package promotion would introduce digest/provenance and
retention obligations for little wall-clock gain; it is not used here.

The PR source proof does not contain a cryptographically bound fingerprint of
every installed distribution package and library. Even an unchanged FFmpeg
version string can hide a changed distribution revision. Therefore release
retains `release-runtime` for the pinned wheel against freshly resolved Fedora
dependencies. It exercises direct routing, aria2, FFmpeg progress and HLS
duration once. It runs alongside builds and gates final source verification.

Removing this gate would require verified environment identity/reuse;
installation and `--version` checks alone cannot establish real transfer and
conversion compatibility.

`tests/ci-validation-integration.py` and `tests/source-archive-integration.py`,
called by static validation, exercise rejected proofs and source archives and
protect the graph against reintroducing full PR/main/release qualification.
Dated baseline measurements and implementation evidence are in `CI_AUDIT.md`.

The Fedora shell, FFmpeg and RPM lifecycle/upgrade qualification containers
mount anonymous Docker volumes at `/tmp` and `/var/tmp`, with `TMPDIR=/var/tmp`
for test fixtures. These
provide separate local storage rather than treating the container's overlay
filesystem as a qualified private filesystem. Production checks still validate
the actual filesystem, ownership and modes; a volume whose backing filesystem
does not satisfy those checks fails qualification. The volumes belong to the
disposable GitHub-hosted job and contain no host home or credential bind mounts.
The isolated shfmt verifier retains its private `/tmp` tmpfs and adds an
anonymous `/var/tmp` disk volume for the media workspace cases; both normal and
failure cleanup remove that volume with the verifier container. The RPM `rpm`
job in `packages.yml` and `rpm-test` job in `release.yml` exercise installed
helpers after installation and upgrade, including private JSON plans and engine
workspace checks. Both RPM test scenarios and the Git-free Fedora source job use these volumes.
RPM build-only and isolated signing jobs do not execute the installed helper.

`.github/workflows/packages.yml` validates the Fedora 45 RPM. Before package
upgrade testing, a dedicated `previous-release` job resolves the immediately
preceding semantic-version release, requires it to be immutable, downloads its
exact published RPM and SHA256SUMS, and verifies release identity,
checksums, release-asset identity, and SLSA provenance bound to the expected
repository, release workflow, and exact source commit. The RPM upgrade
jobs consume those verified bytes through a short-lived Actions artifact and
recheck their transferred SHA-256 digests before installation.

Ordinary PRs retain their source version even when its release tag exists or a
working branch has a higher number. Upgrade qualification still selects the
immediately preceding published semantic version strictly below the candidate,
and requires its exact immutable assets and ancestry. This tests a real version
upgrade rather than substituting a same-version reinstall. Missing compatible
release evidence fails qualification. It does not authorize re-publication.

The development RPM Actions artifacts include the full source SHA,
and `github.run_id` in their names. Their Actions records
also identify the producing attempt and digest. A consumer-only rerun can
still download the successful producer artifact from the same run. Keep this identity when downloading or
sharing a CI build: its plain package filename and numeric `--version` alone
are not release identity. RPM version comparison and Git-free installed
payloads are unchanged. Official releases remain separately signed/attested,
immutable and bound to their authorized tag; CI packages are never promoted as
those final objects.

The root and non-root Fedora suites exercise both installer command lines
with a deliberately mismatched architecture and an absent RPM. Require
identity refusal (77) for root and platform refusal (69) for an ordinary
account, with exact stderr, empty stdout and no sudo invocation. Exercise
the transaction body separately for staging, signals and primary errors.

The two disposable RPM matrices create a dedicated ordinary account for
the public installer. The CI-only sudoers fixture is scoped to the staged
commands in each test step. The wrong-signer case excludes system transactions.
Only the PR development install substitutes the unsigned application argument.
Check the installed runtime owner and versions as the same user, then its
removal on erase. The independent lifecycle and upgrade tests retain root.
Never install this fixture on a workstation.

Pull-request CI builds one unsigned x86_64 RPM and proves that the production
bootstrap rejects it unless `--allow-unsigned-dev` is explicitly selected.
The separate Fedora RPM Fusion dependency bootstrap never admits an unsigned
package: its signature must verify against the exact pinned public certificate
in an isolated keyring. Require the exact name, epoch zero, Fedora version
45 and noarch architecture independent of the packaging revision. Check each
field's refusal independently before system import. The authenticated certificate
is then imported into the transaction keyring and DNF must enforce
`localpkg_gpgcheck=True`. The RPM6 suite executes this workflow block with
synthetic authorized, unsigned, foreign-signed, corrupt and wrong-identity
packages, including mutations of each guard. Its DNF stand-in checks the
transaction arguments without installing anything on the host.
PR CI qualifies RPM-v4/v6 signature semantics once; the fixture also covers
multiple signers, signature ordering and corruption. For the two negative
v6 checks, require status 1 and a complete C-locale verifier report with
intact header and payload digests. The A-only keyring must report B's key
ID as missing. With both keys, the packet recorded before adding B must
fail for A while B still verifies, identified by their full fingerprints.
An unrelated verifier error cannot satisfy either check. Release CI reuses that
source qualification, builds the RPM once, explicitly requires RPM package
format v4, then signs those exact bytes once in the
isolated `rpm-signing` GitHub Environment. The signer has no
repository checkout, uses the same private RPM 6 `fs` keyring model as the
consumer bootstrap, removes materialized signing secrets as soon as they are no
longer needed, and explicitly terminates its temporary `gpg-agent`. The
identical signed RPM is then installed on Fedora 45 in `fresh` and
`ffmpeg-free` scenarios through the authenticated RPM Fusion bootstrap.


The **Fedora 45 media compatibility (pinned yt-dlp)** check exercises direct
HTTP, AAC/M4A, Opus/WebM, multistream, HLS and DASH transfers, native routing,
argument privacy, duration, progress, cancellation and preservation using real
media on loopback. It uses the RPM Fusion FFmpeg and FFprobe installed from
the stable Fedora 45 and RPM Fusion Free repositories. The bootstrap
synchronizes installed packages and checks binary ownership, reported version
and DNF origin. Job initialization records the pulled image digest; the
provisioning log records the RPM NEVRA and repository.

The **Fedora 45 shared destination (pinned yt-dlp)** check runs real aria2
behavior and the shared GUI/CLI fixture. Both checks and release runtime use
the reviewed PyPI wheel. Their logs record its version and verified SHA-256.
The shared check installs the wheel's exact `pin-curl-cffi` dependencies on
Python 3.15 and validates the selected Deno. The application continues to
authenticate its upstream standalone runtime. The HLS cancellation witness
with the standalone executable remains a documented limitation reproduced on
both A06 trees. A successful wheel qualification applies to the wheel.

The controlled
aria2 behavior suite repeats
Range/no-Range/redirect/error three times, the silent-active quiescence
negative control ten times, and interrupted resume ten times. A failed
polling sleep while waiting for the silent response to become active
or for the server to become idle is an observation error (70).
The silent-response control must still stop and wait for its client.
The fixture suite injects both failures and checks the requested signal
and actual wait against the launched child. A separate manual
job resolves and logs the current stable yt-dlp
version and runs the same qualification, including shared-destination GUI/CLI
cycles, without changing PR pins. A manual `workflow_dispatch` runs this
job alongside the pinned shared-destination job, allowing a candidate commit to
be checked before merge. Only dispatches on main qualify as post-release
evidence. PR proof remains independent. The job selects the published stable version
from `https://pypi.org/pypi/yt-dlp/json`, with an eight-MiB response bound and a
30-second request timeout. Redirects, prereleases, malformed versions and
withdrawn releases fail explicitly. Its isolated pip installation then requires
that exact version with its own `pin-curl-cffi` extra over the explicit HTTPS
PyPI index instead of copying the earlier wheel's four dependency pins. Only
wheels are accepted. Unavailable dependencies or an incompatible interpreter
must fail; resolver backtracking cannot silently select an older yt-dlp.
The version installed in the same venv must match the selected package version.
The manual current-stable and pinned jobs use the reviewed Deno 2.9.8 archive and
official SHA-256. The manual job checks the dynamically resolved wheel's Deno
compatibility metadata and refuses a newer minimum or missing constraint.
Pip's bundled PEP 508 parser evaluates markers and version constraints in this
disposable venv; it is not a new dependency of the local test suite. The manual
run records the PyPI source, observation time and selected package version in
`stable-resolution.json`, records every resolved tool/package version, checks
the selected yt-dlp version again before the shared fixture, and retains these
records and allowlisted
pre-rescue diagnostics under a source/run/attempt-specific artifact name.
Fedora media jobs use the shared authenticated RPM Fusion bootstrap and DNF with a six-minute command budget. Each media test retains its own existing deadline. In the pinned job, native Python installs the exact reviewed CPython 3.15 cffi wheel. The manual stable job checks its own exact resolved upstream dependencies.

`.github/workflows/release.yml` is triggered by tags matching `v*`. It runs
the exact-source qualification proof and release-specific identity checks, verifies
tag ancestry, project versions, and coherent source/published-release metadata
before it builds immutable artifacts. It then resolves the previous
semantic-version release. This guard is intentionally pre-publication: the
candidate source version must match the tag, while README asset references
continue to identify the latest immutable release until post-publication
documentation alignment has completed.

That previous release must be immutable. Its exact published RPM are
downloaded and verified with the published SHA256SUMS, `gh release verify`,
`gh release verify-asset`, and SLSA provenance constrained to the expected
repository, release workflow, and exact source commit.

The current ZIP and RPM are built in separate jobs. Every release checkout
uses `${{ github.sha }}` directly, making the immutable event identity explicit
to Actions security analysis. Tag validation requires its target to equal that
commit before checkout; job outputs remain proof data, never checkout refs.
Signer and publisher independently refuse a tag-object change; the final read-only `verify-source`
job requires the validated output to equal `GITHUB_SHA` and rechecks all source
proof for that event commit after package tests and the signing-environment
wait. The publisher does not execute a repository verification helper. GitHub
API checks and publication are not one transaction; the immutable-tag ruleset
and fixed source/artifact identities remain part of the trust boundary. The release RPM is
built exactly once as an unsigned artifact, then a secret-bearing signing job
with no repository checkout verifies the expected primary and dedicated
signing-subkey fingerprints, requires exactly one usable signing subkey,
requests that exact subkey, and cryptographically verifies the result before
publication. RPM `OPENPGP:pgpsig` output is diagnostic metadata only and is not
treated as a full-fingerprint authorization primitive.
The resulting signed RPM bytes are the exact bytes
requalified in Fedora `fresh` and `ffmpeg-free` and later published. RPM
upgrade tests use the previously published immutable package bytes and verify
that a deterministic archive snapshot of the per-user managed-runtime tree
remains unchanged across installation and upgrade. Final RPM erase then verifies
allowlisted managed-runtime cleanup.

Build, signing and test jobs propagate immutable Actions artifact IDs in their
outputs. Downloads request one exact ID at a time with `digest-mismatch: error`;
they never select a current release candidate by name or pattern. Missing IDs,
deleted artifacts and changed digests fail explicitly. Publication and public
download verification consume the same IDs accepted by the package tests.

The publication job downloads the exact tested current artifacts, adds the
public `RPM-GPG-KEY-OscarFrog` certificate, generates one shared SHA256SUMS file,
verifies the exact release asset inventory, requires the
resulting GitHub Release to be immutable, and verifies the release attestation
and every local asset.

A separate `verify-published` job then starts with read-only permissions,
downloads the immutable public release again, reconstructs the expected
inventory from the tested Actions artifacts, compares every public asset
byte-for-byte, verifies the shared checksum file, and constrains attestation
verification to this repository, `release.yml`, and the exact tag commit.

After the complete release workflow succeeds, `.github/workflows/release-docs.yml`
revalidates that exact successful run, semantic tag, source SHA, and immutable
release. A read-only job invokes `scripts/release/update-published-version.py` to update
only the known English/French release references and
`EXPECTED_PUBLISHED_VERSION`; exact reference counts make documentation drift
fail closed. The [English](README.md) and [French](README.fr.md) READMEs
reference the last published packages throughout release preparation. Before
advancing them, verify the Fedora 45 x86_64 RPM and ZIP names against the
new immutable release. All replacement and backup files are staged before publication.
A caught publication failure restores the previous generation with renames;
failed restoration preserves the backup and reports its location. This does
not claim recovery after SIGKILL or a filesystem-wide failure. The updater
accepts only a published version between the previous published version and the
current development version. When the published references already match, the
workflow finishes without creating a branch. Otherwise the publisher prepares
the documentation branch for a qualified PR.

When an update is needed, preparation uses current main or an existing target
that descends from it, preserves that base's source version and changes only
the two READMEs and the static published-reference assertion. Divergent branches require maintainer
reconciliation. A fresh read-only verifier reconstructs the exact patch from
that authenticated base, compares candidate bytes and runs the complete local
contract. Only the final job receives content-write permission. It performs no
checkout and executes no repository code. Fixed isolated Python verifies the
exact published-reference transformations, unchanged source version, file modes,
manifest paths and digests using GitHub API data. Large blobs are streamed into
JSON payloads, never passed through a command argument.

The publisher rechecks main, target and tag identities before writing the
`automation/release-docs-vX.Y.Z` reference. It creates an absent branch or uses
an explicit fast-forward-only update (`force:false`) whose commit parent is the
verified target. It never writes directly to main or receives PR permissions.
Reference-catalogue checks and the final branch update are separate operations:
this is not a global atomic transaction with all branches and tags. A detected
race refuses publication; ordinary protected-branch review remains required.

The successful workflow summary identifies the exact branch and commit. Open
the pull request with a maintainer-authenticated GitHub session, inspect its
checks, and merge through the normal protected-branch path. The repository
intentionally leaves GitHub Actions pull-request creation disabled. The
updater's local non-mutating consistency check is:

```bash
python3 scripts/release/update-published-version.py --check X.Y.Z
```

GitHub only delivers this `workflow_run` trigger when the documentation
workflow already exists on the default branch. It does not backfill a release
that completed before the workflow was merged. Align any such missed release
through a separate reviewed documentation change.

If a newly created release unexpectedly remains mutable, the workflow attempts
to delete it and verifies that cleanup succeeded. Failure or unconfirmed cleanup
causes publication to fail explicitly. Only the final job receives
`contents: write`.

## Controlled real Zenity qualification

The real Zenity requirement can be satisfied by either a complete manual route
or the complete autonomous route below. Human gestures and visual confirmation
are required only for the manual route. Both routes exercise the actual GUI,
engine and real Zenity dialogs; headless mock answers alone do not qualify
graphical behavior. Neither route is part of the ordinary `tests/run-all.sh`
or GitHub Actions matrix. The autonomous validator's headless regression tests
are part of that matrix, but do not constitute graphical qualification.

Retain evidence for the exact candidate source tree and environment. All nine
scenarios must pass, including ten `cancel-success-race` repetitions, under one
complete route. Partial manual results, isolated real-event runs and earlier
candidate evidence must not be assembled into an autonomous PASS. Changing
the protocol or candidate contents requires qualification of the resulting
tree. These procedures authorize no tag, publication or external mutation;
the other source, packaging and release requirements continue to apply.

### Manual route

`tests/zenity-real-session-qualification.sh` is the interactive end-to-end
protocol. An operator performs and confirms visible desktop interactions in a
real Fedora 45 Workstation graphical session.

Run one documented scenario at a time:

```bash
bash ./tests/zenity-real-session-qualification.sh success
bash ./tests/zenity-real-session-qualification.sh cancel-transfer
bash ./tests/zenity-real-session-qualification.sh signal-entry
bash ./tests/zenity-real-session-qualification.sh signal-progress
```

The accepted scenarios are `success`, `error`, `cancel-transfer`,
`cancel-ffmpeg`, `cancel-success-race`, `new-download`, `open-folder`,
`signal-entry`, and `signal-progress`. The signal scenarios send TERM only to
the GUI PID after the operator confirms that the requested real Zenity window
is active; they require status 143 and no residual process or visible window.
The harness prints the exact operator steps and records environment versions,
process topology, exit state, potential URL exposure in process arguments, and
residual descendants. Its default output is under
`qualification-evidence/zenity/`, which is ignored because it is local,
generated evidence rather than permanent source documentation. Pass an
explicit second path when another evidence store owns the result.

Before the graphical campaign, the coordination suite simulates a late Cancel
with a collected worker status and an independently readable result. Verify
that errors 13 and 73 survive, a missing status cannot prove success, and 143
requires a confirmed result. Without a result, a canceled nonzero exit
remains a cancellation and an unconfirmed zero exit must fail.
Move the media between the progress and completion checks for worker status
0 and for a late Cancel with status 143. Require a confirmation error, an
unchanged receipt and intact media at the new location. If the dialog times
out and the worker returns 143, require exit 1 with or without a receipt.
In the mock Cancel race after publication, wait for the real result link
before closing the dialog. Only this marker spans download and validation
and gets up to 200 polls at 100 ms. Keep 100 polls for startup, the
30-second default GUI timeout, and all receipt and cleanup checks.
A case-changed reply must not restart the GUI or
open a log even under inherited case-insensitive matching. Only an empty
reply with status zero can request the folder viewer.

### Autonomous route

Use Fedora 45 Workstation in a graphical Wayland session with Zenity,
Xwayland, D-Bus, `gdbus`, libX11, libXtst and Nautilus. Nautilus is currently the only
supported autonomous folder viewer. The real tool prerequisites are usable
yt-dlp (including its `curl_cffi` impersonation dependencies), Deno, aria2c,
FFmpeg and FFprobe. An explicit
`YTDLP_REAL_BINARY=/absolute/path/to/yt-dlp` may select an existing candidate
binary under the same admission checks. Run from the source checkout:

```bash
python3 -B tests/zenity-autonomous-qualification.py
```

For a campaign that collects subsequent verdicts after a failed scenario, pass
`--isolated-trials --evidence-dir DIR` inside the same delegated launcher.
The harness receives and authenticates all 18 admissions in canonical order
before starting the first trial. It releases every received descriptor if the
packet or a stream is rejected. Each trial closes its own admission, and the
campaign holds the remaining descriptors. Waiting for the packet is interruptible.
The optional `admission_observation` records the first admission operation
failure and the first observed HUP, INT or TERM. A stop outside admission has
phase `unknown` and appears only if an admission operation also failed. The
report includes a fixed error category, a bounded system errno when
available and the signal number. With only one observation, `observed_order`
is null. Two observations have an order only when separate events establish
it. A signal received during the same unfinished system call that later
reports a failure leaves their order unknown. The campaign records the
worker's returned status independently.
The manifest binds one random campaign ID to the ordered leaf identities and the complete source inventory. Each child runs
the ordinary scenario, screenshot and pre-rescue checks as PID 1 of its own
Bubblewrap PID namespace, with a private Xwayland, D-Bus, temporary and state
roots, and only its own admission. Before launch, copy just the executable
returned by the observer build helper into the new private temporary root.
Check the copied bytes before granting owner-only execute permission. Each
worker still resolves its own source and toolchain key and checks the binary.
Do not share writable caches between trials or skip the Rust checks.
On return the parent waits for an empty
`cgroup.procs` and `populated 0`, rechecks both leaf inodes and verifies the
original trial report. The campaign records a returned worker status before
releasing either socket, its temporary staging or its admission. A worker
exception remains primary if release also fails. The first failing release
and any subsequent release failures retain their own phases in cleanup order.
These failures retain diagnostic recovery and stop the campaign. Every
attempted failure remains in the campaign result.
Interruption, inconsistent evidence, missing containment or incomplete setup
stops the matrix. A PASS requires all 18 validated rows in this invocation.
An admitted isolated worker writes a bounded, non-qualifying progress journal
to its fresh export. On its first failure it records a closed category, errno
when available and candidate source line numbers. Later entries identify
cleanup operations reached and successfully acquired before/after measurements.
If the worker or its evidence is unavailable, the parent retains the validated
prefix and independently samples the original leaf after failure. Missing
observations remain unknown. These diagnostics never admit another trial or
establish the child's natural status, privacy or functional result.

The per-trial JSON, JSONL, log and PPM exports survive removal of the private
worker roots, including their synthetic media. The dialog reader opens a
regular journal without following a symbolic link. A missing journal is
expected only while waiting for the first event. A live read can defer an
unfinished final record. LF commits each JSON record and a terminal read
requires the last record to be complete. An explicit trial label and a
qualification title on one record must identify the same trial. Inspection and parsing errors
propagate to the trial. The default invocation retains
its stop-on-failure behavior. Leaf inventory
faults report the failing open, read, UTF-8, integer or zero-member check.
No failed read establishes an empty leaf.

This entry point uses private HOME/XDG roots, loopback media fixtures, real
download/remux tools and the isolated display adapter in
`tests/zenity-x11-events.py`. It reports its local evidence directory. The
optional `--evidence-dir DIR` selects another store for the report, while
application state remains in its private temporary roots. That destination
must not already exist; exports contain selected JSON, JSONL, log and PPM
evidence, excluding private request seeds and runtime/media data. The
dedicated Xwayland server and service-free D-Bus prevent selection of personal
windows or activation of personal desktop services. Initial URL, profile and
destination answers may be scripted; progression, completion, error,
cancellation, restarted entry and folder-viewer observations must concern real
mapped windows belonging to the fixture. Keyboard readiness proves receipt of
complete key pairs in a disposable window before semantic actions; accepting
an XTest request alone is insufficient. The fixture selects
`GSK_RENDERER=cairo` only in its isolated graphical environment; other
renderers are outside this qualification.

| Scenario | Required autonomous evidence |
| --- | --- |
| `success` | A mapped progress dialog receives numeric progress; the mapped success dialog agrees with the engine's confirmed result record and the final file's content and location. |
| `error` | A controlled real transfer failure produces a mapped error dialog, no success and no confirmed result record. |
| `cancel-transfer` | The actual Cancel button is activated while transfer is observed; the GUI reports cancellation and the transfer stops within the existing deadline. |
| `cancel-ffmpeg` | The actual Cancel button is activated while real FFmpeg remux is observed; remux stops without confirming an incomplete result, preserving permitted native partials. |
| `cancel-success-race` | Ten actual Cancel actions: five before result confirmation during late real FFmpeg progress, requiring status 130 and no confirmed result record; five after verified confirmation, requiring status 0 and the correct success dialog/file. |
| `new-download` | The actual New download control opens a new real entry dialog after success; closing it leaves no stale session, descendant or window. |
| `open-folder` | The actual Open folder control starts isolated Nautilus; its `OpenLocations` D-Bus property equals the selected directory URI, its window is captured and survives GUI exit, and its owned primary later exits with status 0. |
| `signal-entry` | TERM is sent only to the GUI PID after the real entry window is mapped; status is 143 with no residual application process or window. |
| `signal-progress` | TERM is sent only to the GUI PID after a real progress window and active transfer are observed; status is 143 with no residual application process or window. |

For each Cancel action, match the mapped progress window ID and trial title.
Check the event order through the progress dialog's cancellation response
and the GUI's exit. The dialog's response and the application's final status
are separate observations, especially after publication.

The five pre-publication races require progress of at least 97%, a live real
FFmpeg remux and absence of the engine's confirmed result record before the
actual Cancel action.
For the five post-publication races, the adapter holds the monitor's real 100%
line before forwarding it to Zenity, for at most ten seconds. The coordinator
verifies the engine's atomic result record and the named media's decoded
content before activating the still mapped dialog's Cancel button. This
controlled input barrier makes both sides
of the completion boundary observable without changing an application timeout
or substituting a synthetic result. Expiry fails; an already closed window
does not count as an actual Cancel action.

The native-remux fixture uses the application's normal postprocessing phase
estimate, not an injected FFmpeg percentage. Its real yt-dlp `post_process`
boundary must reach the monitor on stdout even when quiet-mode postprocessor
templates are withheld by the stderr privacy filter. The real-tool regression
`YtdlpRealDiagnosticTests.test_real_postprocess_phase_precedes_remux_through_closed_stderr`
checks this boundary against an owned remux-start barrier and then executes
real FFmpeg. That focused regression is not graphical qualification; the
eighteen real trials still require the original 97% threshold, live remux,
unconfirmed result and actual Cancel interaction.

Publication evidence follows the actual private `--result-file` record passed
by the GUI to its attributed engine. The presence of a media-shaped filename
alone is insufficient: a canceled native transfer or remux may legitimately
retain a partial under that name. Qualification preserves those permitted
partials and records them as unconfirmed; it never promotes them to successful
results or requires their deletion. A confirmed result must name the expected
contained file and pass the content check.

During process sampling, the result witness asks the native observer to
recognize the GUI's engine command. A complete argument read must identify
the Bash script and its fixed option prefix in an attributed session leader.
The launching shell can carry those arguments before it executes the script,
even with the same PID and start time. The native reply supplies the witness
with the generation and whether the result operand matches its admitted path.
These private candidates are removed before the sample is written.

Initial discovery checks the generation on both sides of the argument read
and opens the private result parent. A fresh positive sample for the same
generation and operand can reuse that held parent. Publication still requires
checking the named parent's identity and reading and validating the result
record through its held descriptor. URL observation covers every
attributed group, including positive findings from a partial read.

Each scenario records source/environment identity, mapped-window and monotonic
event evidence, dialog responses, GUI status, output assertions, privacy
observations and attributed process topology. Captures contain only owned
fixture windows in PPM format, with dimensions and SHA-256 identity; uniform
images are rejected. For the first autonomous dialog frame, a completely
read but uniform image may precede GTK's first paint. Discard that image
and check the same unique mapped window within the original 15-second
readiness budget, including the time to read the frame. The adapter binds
the progress capture and dialog action to that admitted window ID.
The first distinct frame records any discarded count in
`initial_uniform_frames`. A changed or ambiguous window, an X11 error or
an expired wait fails the trial. No action or later capture is retried.
Dialog adapter failures retain a bounded phase and category without exception
text. Check this event before attributing an early exit to a missed signal.
Dialog classification combines the application's dialog
arguments with the real response and actual output state. Progress records
identify the monitor's values and capture the painted real dialog; only the
explicit post-publication 100% barrier withholds a value from that dialog.
This does not perform OCR, verify every rendered word or pixel, or
judge visual layout. A screenshot alone cannot prove button semantics,
consumer shutdown or file contents. No human gesture, manual visual judgment,
personal file-manager integration or unsupported desktop configuration is
claimed by the autonomous route.

The schema-1 `summary.json` requires all eighteen trial records, with separate
source identity, tool/environment versions and per-trial continuous topology
and pre-rescue observations. The complete tracked/non-ignored source inventory
is bound before the run and checked again afterwards; a changed candidate
cannot retain a PASS.

The application verdict is established before fixture rescue or destruction of
the dedicated display. It requires complete process observation, no private
URL/header exposure, no residual application window or live consumer, and the
expected output/cleanup state. The deliberately opened viewer is identified
separately and must survive application cleanup before the fixture closes its
own viewer. Missing graphical/tool capabilities, unsupported environments,
incomplete observations, absent required events, a deadline failure or an
uncertain cleanup fail the qualification; none may become a skip or a scripted
PASS. Fixture rescue is bounded, restricted to authenticated owned processes,
and cannot repair a failing verdict. Individual application, event and
shutdown deadlines remain unchanged.

On the result witness's `STAT … GENERATION` route, native failures distinguish
opening the admitted task's `stat` file (`generation_stat_open`) from reading
its bytes (`generation_stat_read`). The diagnostic also identifies whether
the generation check preceded or followed the command-line read. Protocol and
transport errors keep their own origins. Other procfs operations retain their
operation-specific disappearance rules.

After a failure, the worker may poll its owned GUI process and inspect the
result record through a previously acquired private parent descriptor. The
before-rescue record reports a running, exited or unknown child and a result
state of parent not acquired, record absent, record verified or unknown.
The worker preserves the initial verdict. If rescue runs, a separate record
labels the later child status. Both measurements have `qualifying=false`.
Admission of a failed worker that attempted rescue requires the ordered
before-rescue measurement, rescue marker and after-rescue measurement.

`python3 -B tests/zenity-autonomous-integration.py` exercises the evidence
validator with valid controls and rejected incomplete or contradictory
records. This headless proof protects the oracle; only the complete real run
above can satisfy the autonomous graphical requirement.

The same suite exercises both qualification programs' complete `main` functions
and actual Python entry points with inert dependency models from
`tests/terminal-proof-fixtures.py`. These controls retain the scenario assertions
and finalization code while replacing external media, graphical, process and
procfs operations with deterministic data. They check interpreter exit status,
absence of premature PASS, terminal evidence and failed exports; they do not
qualify real process transitions, media tools or desktop interactions.

Every required observation, including the last one before rescue, must be
complete and explicitly validated. A late live process, URL finding or read
error vetoes success. An earlier failure survives a later clean observation and
successful rescue. Final PASS messages follow successful finalization and
evidence export. Autonomous summaries remain non-passing until export commits
the final verdict; failed exports attempt to retain a non-passing summary or
remove a summary that cannot be rewritten. If storage refuses both operations,
the nonzero program status remains authoritative: a retained summary alone
cannot qualify an unsuccessful export. Multi-instance records ordered, controlled
failure categories in `qualification-errors.json` and preserves its private
fixture when observation or cleanup is uncertain.

In `cancel-ffmpeg`, a native registered-task `cmdline_read` refusal with
`ESRCH` may interrupt the wait for the authenticated GUI child after Cancel.
If the live remux was attributed, the gesture returned and its mapped progress
window, action and Zenity response are correlated, the driver may wait
passively for that same child until the original ten-second shutdown deadline.
The time at which the response is observed bounds the event evidence. The
pre-rescue measurement reports the child's collected status when available.
The first observation failure and any positive URL findings retain their
verdicts. A missing action or response gives no additional waiting time.

The multi-instance driver registers a launched child before closing its log.
If launch admission and log closure both fail, the partial report retains the
admission error first and the log-close category and errno second.

Multi-instance rescue opens a pidfd, rechecks the observed generation, sends
through that descriptor and closes it. The partial evidence record retains
signal-delivery and close failures in their observed order. If the validation
runner cannot publish a child's completion time, it returns infrastructure
status 70 and records the child's collected exit code or signal in the worker
log. For the native file-manager trial, the failure event records the current
phase and any known viewer or quit-client status before rescue.

The optional `--watch-diagnostics` records the first failure. Add
`--observer-diagnostics` for the native operation, phase, attribution and
errno. Failure to acquire optional metadata marks the diagnostic summary
incomplete even when the primary native refusal is fully identified.
An unavailable positive-observation or authenticated-identity inventory after
the refusal also marks this summary incomplete. Previously observed positives
are retained and the independent inventory is still requested.
The result witness requests the process leader's start tick on both
sides of its argv read. The live inventory supplies the leader attribution.
For a failed cgroup membership read, the optional diagnostic identifies initial
enumeration, confirmation of a bound group, or confirmation after an attempted
binding reported a disappearance. A failed confirmation preserves the earlier
binding error and records the membership operation and errno separately. A bound
group releases its directory and pidfd on a failed confirmation. The diagnostic
records a failed membership-file close, the first group release errno when known,
and whether both group releases failed. A zero PID still refuses the entire
sample. Older records without the stage cannot distinguish these cases.
This projection checks the complete Fedora Linux stat
record and its PID. For a positive start tick it accepts the kernel's paired
unavailable process group and session only with zero parent and thread count.
It returns a tick only, and an absent process directory yields null. Attributed
group queries, sampling and supervision retain their full-row checks.
On the result witness's STAT requests, the public failure records
whether the query came before or after reading argv, and whether a validated
native refusal, a nonconforming reply, or a transport error caused it.
Only a validated native refusal contributes native operation details. A complete
diagnostic still describes a failed observation. Further sampling and result
refreshes preserve that refusal through terminal validation.

The additional `--observer-identity-diagnostics` option requires
both switches and permits fixture-local identity correlation. Public
records use bounded aliases. Keep numerical mappings in the private fixture.
These options affect diagnostic output and may affect timing. The verdict
still depends on the same observation and cleanup checks.

## Shared-destination and process qualification

Run the deterministic process/observer controls through the `signals` group
(or `python3 -B tests/process-supervision-integration.py` while developing).
The deterministic cases exercise production supervision functions with
controlled consumers; real-media cycles are qualified separately:

| Cases | Required observation before rescue |
| --- | --- |
| Process fixture readiness | A consumer PID becomes visible only after a complete write. Check for the marker after polling the owner. An exit without a marker reports the signed status without draining or exposing inherited pipes. The fixture owner collects streams during bounded cleanup. Propagate marker I/O errors other than absence. |
| Orphan observer and intentional external viewer | The actual Zenity harness rejects a marked orphan in another SID. Match the synthetic argv URL and both live samples to that orphan's generation. The explicitly opened viewer must remain alive and excluded without being signaled. Verify its external identity, running state and absence of a TERM marker before fixture cleanup. |
| Timed command with early leader exit | A resistant descendant in another process group retains its pipe/resource until the helper signals the pinned private SID and returns 137 after KILL |
| Runtime timed probe | The actual runtime capture path retains the original manager's update lock and registered temporary through the child's last access, then cleans up and returns 124 |
| Timed shutdown requests | Deliver a pending HUP when the parent restores its mask after a successful fork. Inject TERM during delivery. Check the first and repeated HUP, no retry just for a refusal, KILL at the original deadline, one collection and status 129. |
| Timed session escalation | Hold the same leader status across mocked timeouts. Verify 124 if no KILL is accepted, including inventory or delivery failures. Require 137 after one accepted KILL even if close or another send fails. Check exact handles, all attempts, final quiescence and one leader reap. |
| Engine wrapper exit, GUI and CLI modes | Keep the resource and lock after the producer exits and through cancellation. Require last access, status 143 and a terminal consumer pidfd immediately after the engine wait, before draining inherited pipes. Check the fixture's exact 143 receipt with one newline and absence of the resource entry. Leave adopted zombies unreaped until after the production verdict. |
| Engine FFprobe cancellation, GUI and CLI paths | Authenticate the controlled FFprobe leader in the actual `capture_media_probe` path and verify its exit at 23 before TERM. Require a fresh TERM timestamp within five seconds. Observe the exact stop receipt within five seconds for GUI delegation or seven for CLI including the two-second supervisor grace, always before the probe's independent 15-second timeout. Record elapsed time, TERM presence, consumer readiness and launcher status on observation failure. Keep the original capture until the resistant consumer's pidfd is terminal. Only then allow fixture removal. Require 143, no surviving marked consumer and no remaining capture. In GUI mode verify the engine's collected 143 separately from the wrapper exit, successful CONT delegation and the force call from that trap. Reject any direct GUI escalation attempt even if its marker write failed. |
| Uncertain stop with closed consumer lock FDs | With KILL failure injected only for that consumer, the admitted engine remains alive, preserves its resource and denies an old-style exclusive lock; an independent lock remains available and release occurs only after the consumer stops |
| CLI escalation before sentinel retirement | Explicit escalation reaches the helper's private command session while its leader is pinned, before the outer sentinel can be retired. Authenticate the private group through the engine, sentinel, supervisor and consumer before TERM. If the final wait times out, preserve the timeout and record the status already collected and the matching sentinel observations before rescue. For a valid witness include its approximate wall-clock age when available, without drawing a delivery or timing verdict from it. Distinguish an absent, unreadable or invalid witness without exposing process identifiers or collecting another status. After the verdict, include terminal children adopted between samples only in that group and session, with a matching generation on collection. Leave unrelated statuses untouched. |
| GUI shutdown after worker leader exit | A token-bearing GNU-timeout subgroup remains observable. Verify that the admitted consumer's pidfd is terminal immediately after waiting for the GUI wrapper, before draining inherited pipes. |
| Zombie leader with surviving threads | Real orphan and direct-child witnesses retain a pipe after pthread_exit; observer, GUI/CLI predicates and timed supervisor must still detect and stop the live thread before return. A revalidated consumer pidfd must be readable immediately after helper wait, before pipe draining; a premature-return mutant fails this assertion before rescue |
| Timed command registration | Hold the real forked child before or after creating its SID. Confirm the barrier, interrupt the first parent or arm the second deadline only after the post-setsid marker and let it expire, then require 130 or 137 respectively and an actual KILL wait result for the held child before rescue. |
| Capability admission and degraded observation | Exercise the real private-child pidfd/WNOWAIT probe and pre-launch refusals. Witness denial of the non-consuming waitid for the admitted child and the task read failure between STOP and CONT. An unrelated error cannot substitute for either injection. If waitid has no event or fails and the session appears empty, deny the direct child's stat read. Require one polling delay and another observation before collection. Errors never authorize cleanup. |
| Final timed child status | After quiescence, inject failure of the consuming wait. Verify a single recovery for the same PID, exit and signal decoding, no new lookup after ECHILD and preservation of the first cancellation. An unconfirmed result cannot be success. |
| Observer procfs failure | The real Zenity harness rejects an incomplete observation, including when an older success file exists. Native tests exercise identity binding, permission and I/O errors, and distinct thread and group readiness. |
| GUI signal target after token validation | Observe the token read and refuse a different token even for a stable process. Change the modeled stat after the token and its first recheck. A name with an embedded newline or a replacement with a new start time and no token must prevent individual delivery and let shutdown continue. Stable controls check the exact TERM and escalation arguments, including leader retirement. No kernel signal is sent. |
| GUI cancellation with a failed field split | Exercise the predicate context used by `stop_worker`. Require an injection marker and no delivery after a failed token recheck, subgroup split or wrapper SID split, even with usable fields. A truncated SID from an unmarked consumer must veto leader retirement before reading its token. Verify the stable wrapper still reaches the recording helper with the expected PID, ticks and SID. |
| GUI process names and generation changes | Read the entire procfs stat record. Verify a member with LF and a closing delimiter, a rename between reads and a multiline direct wrapper. Require unchanged ticks and SID. Reject missing final LF, short fields, replacement, missing token and an ambiguous token-only leader. Veto escalation while an unmarked consumer has a live sibling. Verify retirement after two matching terminal task inventories and a generation check. Reject a replacement wrapper. |
| Direct-child registration | Refuse the GUI signal-zero probe and verify that neither start time nor session ID is set. The engine must read the start time without a probe and reject an extra output argument. Remove the shared reader from an otherwise loadable library and require both launchers to exit with status 66 before invoking aria2c, FFmpeg, FFprobe or Zenity. |
| Launch identity and early exit | Exercise the engine and GUI with a direct or forked session and distinct parent and child start ticks. Check discovery with a published group marker and via the child list when the marker is absent or still empty. Reject a partial list after a failed read. Require the original launch, reject missing, stale and changing identities, and witness the replacement. Cover urgent discovery and both GUI fallback targets. A live child before setsid must veto a blocking wait. A possible session after early exit must veto GUI cleanup without granting signal authority. In the engine, a replacement at the launched PID must end both registration polls before their first delay and keep the collected status 23. |
| GUI cancellation while the worker enters its session | Hold the real launch child before `setsid`, request TERM during registration and release the child after the GUI read its SID. Require refusal 75 for the launcher, one TERM to the new group, a single receipt in the engine fixture, status 143, no survivor and removal of the private session. The model checks a refused repeat, an unchanged session, a replacement, a session already entered and a close failure after delivery. Only a refusal with an authenticated new session permits the repeat. |
| Bash quiescence decisions | A private procfs model changes an enumerated parent to a zombie and adds a live child before its stat is read; GUI session reuse, GUI observation and the CLI sentinel retain supervision. Removing the second inventory fails each oracle without creating or signaling the modeled processes. After glob expansion and after a failed read, a directory lookup loop vetoes cleanup and GUI leader retirement while an independently confirmed disappearance permits it |
| Bash session and start fields | Keep malformed ticks stable across reads and vary the member and task independently. Require all three inventories to retain supervision for either fault and for malformed or zero-padded SIDs. Replace the record of a live member with the complete record of a different PID in another session. All three readers must retain supervision. With the correct PID, a foreign SID, including 0, permits release even if foreign ticks are unusable. Check that bad member ticks suppress individual TERM and KILL and that uncertain consumer SIDs or a mismatched PID veto GUI leader retirement. |

The orphan control starts a marked worker in another session, waits for its
parent to exit, and requires the real Zenity harness verdict to fail before
rescue. The observer follows the enrolled generations and current child links,
not all processes of the user. It neither ptraces nor reaps the application.
The open-folder scenario marks the deliberately launched external viewer via
its fixture launcher; the observer excludes that application and its children.
An independent positive control verifies this exception without signaling it.
Polling cannot prove absence of a process that erased its marker and escaped
before any observation. Test-only subreaping changes reparenting and collects
already stopped zombies; it is never counted as application wait-status proof.
The manual route registers the GUI session PID and any viewer PID published by the private launch wrappers. Its inventory covers authenticated consumers. The terminal observer sample starts after the harness's stop request is observed.
A real-process gate holds a pre-exit sample until the child has exited and been
reaped and the harness has requested stop. The final sample must refresh that
state; a still-live orphan or a final procfs observation failure remains a refusal.
The former sample-before-stop ordering must fail these independent controls.
The engine wrapper cases deliberately defer that collection until after their
verdict. The test-only `finish()` service harvests only already attributed
children of its controller, revalidates PID/start/parent and WNOWAIT exit state,
and leaves managed Popen statuses to their owner. Its real ESRCH counterexample
must not turn an unrelated process's stat race into a harvesting prerequisite.
The frozen-parent causal tests bound the root inventory to their complete known
fixture while reading real task states, children and descriptors and delivering
real pidfd signals. Their ambient-inventory control demonstrates how unrelated
ESRCH can mask the intended missing-freeze mutation; separate uncertainty tests
still require conservative production refusal.
The fork fixtures require the explicit trigger byte before creating a late
child. Closing the pipe during an earlier failure must leave no unregistered
child for the next controller.
The late-fork oracle also bounds enumeration to its real, pinned participants
and requires the late child in the second snapshot. Its single-inventory mutant
must report the live child absent; an unrelated read error cannot mask that
defect. A separate foreign-stat ESRCH witness requires conservative refusal,
including rejection of a mutant that silently skips that error.
The Bash late-fork test keeps the real glob, then selects the shell and the
two reported children in the predicate under test. The complete predicate
must read the live child in its second inventory. The single-inventory
mutant must release without observing that child when the test supplies an
admitted GUI leader or uses the engine or sentinel. A second GUI variant
keeps the real token lookup. The snapshot still misses the child, but the
child’s inherited token must independently prevent cleanup before the
absence fallback. The separate procfs model checks uncertain lookups and
rejects malformed or negative session IDs.
The direct zombie-leader retirement oracle likewise enumerates only its complete
known fixture, with real task/child/FD reads and real pidfd signals. Every subcase
has separate resource paths so a conservatively refused predecessor cannot leave
a last-access marker for the next case. The leader-only mutant must be rejected
while its sibling thread still owns the release pipe, before release or rescue.
The correct case observes pidfd readiness after delivered KILL and before wait or
pipe draining; this test observation does not claim application status collection.
The thread witness publishes its PID marker by renaming a completed private
file. A gated real open pauses its writer before any bytes are written: the
final marker must remain absent. The same oracle rejects direct publication
before releasing the writer or the consumer, without changing readiness deadlines.
For timed zombie-leader cases, a slow startup can consume the short timeout
before the witness publishes its PID. Keep supervision and real polling active.
Arm the test supervisor's expiry clock only after observing the zombie leader,
its live thread and the retained descriptor. Close the private gate's only
writer to arm the clock, so observer failure also releases it. The consumer
must not inherit the extra pipe across exec. Require the same 300 ms timeout,
100 ms grace and terminal pidfd before draining the pipes. Apply the same gate
to the premature-return mutant. Normal exits and production use the real clock
throughout, including command registration.
A held foreign stat descriptor produces real ESRCH after reaping: retirement must
refuse, resume the authenticated parent and leave its sibling/pipe alive until
the test releases its own barrier after the verdict.
Confirmed zombie-only state requires stable inventories of every
thread. The timed supervisor and the embedded group and escalation predicates
must reject a repeated nondecimal start tick on the leader or a sibling.
The valid case must read both full inventories. Reordering two tasks with
equal start ticks must preserve quiescence. Replacing one TID at the same
tick must prevent it. A zombie leader alone is insufficient.
Quiescence means no live consumer can
use a descriptor, not that the application reaped every descendant. Production engine/GUI
lost-authority checks require two complete, stable inventories and identity/state
revalidation, with uncertain observations preserving state. Timed helpers also
require two complete unchanged member inventories with no live member, then
reap their own direct child retained through WNOWAIT. Reverse two quiescent
members on the second pass. At equal count, a new PID or a new start tick
for the same PID must keep the session under observation. A child forked after
the first `/proc` enumeration must be caught by the second complete inventory;
rechecking only the already enumerated zombie PIDs is insufficient.
For the shared group predicate, let a directory entry disappear before
the first two zombie witnesses are read. Reverse their order on the second
pass and require revalidation of both identities before accepting the group.
The timed-thread test uses its known consumer's pidfd as the independent stop
oracle, not another global procfs scan. An unrelated process can exit between
opening and reading its stat file: a real-kernel control requires this ESRCH to
remain unknown in the production predicate, even after that process is reaped.
The test observer independently reopens an ESRCH stat exactly once: it retains
a revalidated live identity, skips only a now-missing pathname and propagates
every repeated or different error. A real held-stat descriptor after child
reaping and injected transient/persistent failures exercise these distinctions.
Pidfd readiness proves all threads in this fixture's thread group have stopped;
it does not prove general session quiescence or application reaping.
The same requirement covers the Bash GUI, engine session-reuse and CLI sentinel
paths: two complete inventories must retain identical zombie PID/start identities,
with any live consumer, changed inventory or uncertainty vetoing cleanup.

Ordinary duplicate TERM delivery must retain the helper's original grace
deadline. The outer supervisor's CONT control forces private-session KILL only
after a graceful signal was recorded; a helper with a pinned child cannot be
retired as an outer leaf. Deadline/forced KILL repeats until private-session
quiescence, covering members missed by an earlier enumeration.
With a controlled clock, inject CONT before HUP, after HUP but before
delivery, and during the first delivery. Require HUP alone, immediate
KILL, and HUP followed by KILL, respectively. Check each subsequent
poll while the session is live and require status 129 in all three cases.
With no cancellation, deliver CONT during the timeout grace period.
Require TERM alone and status 124 when the session stops before expiry.

At registration, replay an accepted timeout TERM to descendants only.
Include the leader if the direct send failed or the grace period expired.
Inject a fresh TERM or HUP during the direct send and check both the
leader and the descendant, the signal delivered and status 143 or 129.
A failed descriptor close must not change which targets receive a signal.

After one accepted send, deny the next pidfd open. Do not reread that
member or close the previous descriptor again. Change the next member's
session ID and the following member's start time during revalidation.
Keep both values decimal. A change of process state alone must still
allow the first send. Check each path again after opening its pidfd,
skip both changed identities and attempt TERM for a later member in a
different process group. Fail that last send and require the first
success to stand. Check that all four descriptors are closed.

The force path requires Linux pidfds and Python's `os.pidfd_open` and
`signal.pidfd_send_signal`. Entry admission actually probes pidfd open and
0/STOP/CONT/KILL delivery on a private child, WNOWAIT stop/exit observation,
waitpid collection and procfs process/thread access. Admission also reads every
visible process stat and validates its session/start identity fields; only a
pathname that disappeared during enumeration is skipped. A pre-existing unreadable
or malformed stat refuses admission before any command is launched. A real stat
descriptor held across an attributed child's normal exit and reap exercises
ESRCH at the first read: admission reopens once, accepting confirmed ENOENT but
rejecting repeated ESRCH, permission or I/O failure before a new process starts.
A separately captured real stat from concurrent reap has PPID 0, PGID/SID -1
and numeric start. Its deterministic replay requires the same confirmation;
it never grants absence by itself. ESRCH and this coherent kernel sentinel
share a two-read limit. Tests cover every known kernel state sampled before
reap, a fresh valid identity, disappearance, persistent/transposed transient
errors, permission/I/O errors and malformed identity fields. Refusals precede
even the disposable capability probe; invalid tuples cannot request a retry.
Trace the selected process stat, our own task stat and children read in
order before blocking signals or forking. An exit before the initial stop
must wake the non-consuming probe wait. Also simulate an exit after the
stop, before CONT. Both must fail admission without resuming the probe.
Simulate a missing retained exit after KILL. All three must fail admission
and still reach child retirement, close and mask restoration.
For each real admission refusal check the error reported by the supervisor,
the number of forks and the absence of the consumer marker. Verify ECHILD
for each probe after restoring the real waitid. PID reuse alone must not
make the test fail. In the GUI and the engine with both managed and external
tools, require the simulated supervisor's refusal followed by the exact
launcher diagnostic, status 69, empty stdout and no media or dialog command.
Reject ignored or handled SIGCHLD before forking the probe. Inject ECHILD
at the stop, poll and exit observations independently. Require no further
signal or wait on that PID, but still close the pidfd and restore the mask.
When both releases fail, retain ECHILD and both cleanup notes in order.
Check session and start identities before and after opening a simulated
pidfd. A malformed generation must not authorize delivery.
If its final kill fails, the disposable probe must attempt a nonblocking
wait on the owned PID. Keep that failure primary even if reaping also fails.
A still-live child must not be reported as reaped.
If the blocking waitpid fails after the probe's retained exit, inject EIO
and check one consuming waitid on the same PID with WEXITED and WNOHANG.
Keep the original error even on successful collection. A refusal, no event
or a different PID leaves collection unconfirmed. ECHILD forbids another
lookup. Verify pidfd closure and mask restoration in each case. Combine
the failed wait with an earlier send failure and later cleanup errors.
Check the collection note on the wait error separately from the original
send error and its cleanup notes.
The disposable capability probe retires its child, attempts pidfd closure and
restores the caller's signal mask even after a failed close. A cleanup OS error
keeps an earlier failure primary. A Python interrupt delivered while restoring
the mask propagates without printing a preceding private exception. If the
probe child's sleep raises, it exits immediately without running caller code.
After a successful probe, refuse the command fork with EAGAIN. Require the
original exception without cancellation and status 130 with SIGINT queued
during fork. Both cases must reach the injection and restore the original mask.
Refuse the parent mask restoration separately after fork refusal and after
a real child stalls before setsid. Check the original fork exception by
identity in the first case. In the second, require the injection marker,
the child's actual KILL wait result before the original timeout, status 69,
an allowlisted diagnostic and no surviving consumer. For mask restoration
and lost status after the command fork, require the exact diagnostic warning
that the command may have run. With SIGINT already
recorded before blocking, require the same collection followed by 130.
Check the timed supervisor's second poll with a controlled clock. A successful
wait without an exit event can defer the census only after registration.
Require the normal 20 ms pause in steady state and shorten it to 6 ms when
6 ms remain. Check the inventory at expiry, after a failed wait and on a
cancellation received while reading the clock. Require a final inventory
before collection in every case.
During timed command retirement, refuse the polling sleep after TERM and
after KILL. Interrupt the first fallback delay. Require both fallback calls,
the original escalation deadline, one final collection and status 137 for
the accepted KILL even when the child status is zero.
A named-thread witness covers ASCII, valid UTF-8 and kernel truncation inside a
multibyte name. Readiness precedes the real stat read; an independent byte oracle
checks SID/start while admission, presence and quiescence ignore name encoding,
including the actual Python predicates extracted from the GUI and engine.
The independent Rust observer parses identity fields separately from arbitrary
process-name bytes. Incomplete memory observations for an attributed live
group block qualification. A thread pidfd can establish the end of one task.
A separate group reference is required to distinguish that exit from an
active sibling. Failure of an earlier required privacy check remains latched.
Only a non-leader thread is renamed, keeping other parallel suites' root procfs
inventories unaffected. Its private barrier is released after the verdict.
The same method models two leaders whose names contain a false state and
a newline. Both Bash entry points must recover the correct start time and
reject the wrong parent. Model a read-only variable masking a terminal
state. Both identity readers must refuse before probing the PID and leave
the caller's outputs unchanged. Only the owned child may reach the GUI's
recording signal function. The runner must accept the observed generation
and reject a different start time. No modeled PID receives a kernel signal.
The engine must route both TERM and forced escalation for the multiline
member to the recording helpers with the expected PID, ticks and SID.
Change the ticks after discovery and require that revalidation vetoes delivery.
At escalation, reject a nondecimal parent or session even when integer
conversion would recover the expected ID. Resume an already stopped parent
on refusal and close every acquired pidfd. For a well-formed SID change
with unchanged start ticks, require both direct and escalation helpers
to close the pidfd without sending even the first signal.
In the GUI model, give two children the same worker token and parent.
Require the member to publish its start ticks. A child in a new session
must be refused without changing the output, even though its parent ID
matches the worker's session ID.
In both PGID recovery paths and the GUI's TERM fallback, start with a
missing procfs children file. Require silent discovery failure and only
the authenticated wrapper fallback in the GUI. Keep the error redirection
around the entire read, including the open. Then create a children file
with a trailing space and no newline. Remove just the final
space so the truncated PID still names an otherwise eligible child. Reject
that token and an injected failed read that left an array populated.
Require direct TERM fallback to the authenticated wrapper in both refusals.
With a valid child followed by a truncated PID, keep the complete candidate
for group discovery and send just one simulated group request. Frozen-tree
inspection needs the entire list. If the last PID is incomplete, resume the
parent without opening even the first child's pidfd.
Require pidfd delivery to the verified leader's group. Check the order of
open, identity read, signal with the group flag and close. Reject a changed
generation, PGID or SID, unexpected scope and group KILL. Simulate group
refusal and a close failure after sending. Check exact transcripts for the
CLI primary group and subgroup, GUI member, known and newly discovered
leaders and wrapper. Only a definite refusal permits individual fallback
to a group member. Replace the launcher after a group refusal and require
no direct fallback. After an individual attempt on a child identified by
its token, forbid a second individual request. If that child starts a new
session, require the first request to its new group. Check the distinct
launcher fallback and the single request when the launcher itself is marked.
Expose a separate child after the first discovery and refuse the launcher
request. After a late close failure on the group or
child, require registration without repeating delivery, even if only
the SID changed. Check another marked member and a subgroup. Two definite
refusals or a different child generation must allow group delivery.
A different leader start tick must veto group delivery
without consulting the token. A later token check can still veto cleanup.
Never retry by numeric PID or PGID. Check the SID
independently of the PID and group. For the engine's direct TERM and KILL
fallbacks, require the exact PID, start ticks and SID. Include a multiline
wrapper for KILL. With engine supervision active and the launch PID equal
to the PGID, check CONT by registered generation even without a token.
For a multiline name, only the current direct child may be escalated.
A failed SID split or a generation change on the final read must prevent escalation
without changing the supervisor's status.
For GUI TERM, make the final identity read fail after the token and subgroup
checks, even though it assigned plausible fields. Require no individual send.
For direct engine fallback, a failed reread that fills the buffer, a
different PID prefix or a missing final LF must stop before field splitting.
Fail the 10 ms startup pause in both engine registration modes. Require
two isolated timer recoveries before the fixture announces readiness.
If both timers fail, reject even a marker written during the failed pause.
After collecting the fixture command, fail the engine, GUI and sentinel polling
pauses. Require the isolated timer fallback only after the late child vetoed
retirement, with errexit active in the sentinel and the original status 23.
With unreadable GUI child and worker identities, fail each polling pause
and check both a successful and a refused fallback. Neither permits a
blocking wait, a fabricated status or removal of the PID.
For each shell inventory (engine, GUI and standalone sentinel), retain
the second-enumeration fork witness and its single-pass counterexample.
With no new child, require retirement despite a multiline name in a foreign
session or in the zombie and its task. Remove only the final newline or
fail one field split after assignment, isolating the process inventory,
first task read and final leader recheck. Each fault must be observed
and veto retirement. Also change only the valid start ticks of a terminal
task between the two inventories. Require a veto before the leader reread.
For Zenity and the monitor, check the direct child without a signal-zero
probe, with zero, one or two output variables. Verify that the delivery helper
receives the registered start ticks, current SID and intended signal.
Reject a changed generation under the same parent, a different parent and
missing launch ticks. Refusing pidfd delivery must never lead to a numeric
retry. In the locale fixture, require a clean stderr and collect the
monitor double's distinct status before accepting the progress dialog.
For each GUI child slot, a refused signal-zero probe with a visible process
or a terminal leader with a live sibling must exhaust both shutdown phases
without entering wait. Confirm collection after all tasks terminate or
the process directory disappears.
At the first observable Bash command boundary, require the worker PGID
and start time together in both launchers. Exercise the engine's marker,
child list and urgent discovery paths before delivery. With an empty marker
and no listed child, a direct session leader alone must leave registration
unconfirmed and both group fields unchanged. Check GUI marker
and recovery paths for direct and supervised workers. A stale direct worker
must publish neither field.
After successful registration, refuse marker removal and replay a deferred
INT. Make the first group identity check inconclusive. Require two checks,
one group request, child status 23 and cancellation status 130. The engine
must retain the marker path after a second cleanup refusal. Before registration, the
same inconclusive check must not trigger a second observation.
In a reused GUI session, an interrupted wait must retain registration
until the engine collects the child and releases the session.
Exercise the GUI worker wait before PGID publication with missing ticks
and an unreadable identity. Refuse the signal-zero probe with a live worker,
a non-directory entry and an absent PID. Only the last permits collection
when there is no group veto. In the first two cases the bounded attempt must retain the worker
without entering wait. After a terminal state, exercise the independent
group veto, collection of status 23 and preservation of an earlier 143.
For GUI completion before group confirmation, check a valid result and a
NUL-bearing record after collecting status zero. With no result record,
require the final file diagnostic and destination advice for an exact PID
marker and the startup diagnostic alone if the marker is also missing.
Check the media bytes in both cases.
When stat prints the exact marker size but fails, require the startup
diagnostic and status 1. Check the emitted size against the marker on disk.
Refuse missing, mismatched or extended PGID records, an unconfirmed stop,
an absent status, an engine error, a technical startup failure or a pending
track selection.
For an early exit with status 73, confirm collection on the first clear
observation or after a single inconclusive one. Two consecutive vetoes must
retain the worker without calling wait. A technical startup failure keeps
the single observation, as does a PID or group ID alone during ordinary
cleanup. For an inactive registered worker, veto the first
group check after the tree probe. Collect status 65 on a clear second
check. Two vetoes must retain both IDs and start ticks without waiting.
None of these inactive-tree cases may send a signal.
When startup cannot confirm the group and the worker stop fails, require
the warning that a download may still be active in the group diagnostic.
For both the engine and GUI, distinguish an interrupted wait from an
attributed child status 143. Within one polling loop, interrupt the first
wait without a PID, then collect the registered child at status 0 after one
pause. Require the fresh status, cleared tracking and an unchanged outer
PID variable. Reject a different returned PID. A child exit of 127 must
remain distinct from a missing result, which requires independent procfs
proof of absence or a changed generation before releasing tracking without
a child status.
The monitor and its fixture must continue observing a live worker even when
its name looks like a zombie state, and stop on real Z or X states despite
a successful simulated kill -0. The engine, GUI, monitor and monitor fixture
must keep observing a worker if the terminal record names another PID or
lacks its PID and name. In the engine and GUI, also check an X record for
another PID with matching start ticks. Refuse the probe for a visible worker,
a looping entry and a missing PID. Without a recorded generation, only
the missing PID permits a final drain in those cases. Exercise a stale
generation on the live test parent and require the complete last record
without a success verdict. Check the GUI passes the registered ticks and
preserves the independent session veto. Separate an attributed 127 or 143
from an unavailable, interrupted or foreign wait. A different direct
child must never be collected as the original worker. Exercise replacement
before group publication and retain a same-generation zombie without a wait
result until the process directory is confirmed absent.
Simulate an absence reader that prints 1 then fails with both empty and
nonempty progress logs. Require one 400 ms polling pause before the retry,
a final drain only after recovery, and a technical failure without a drain
on persistent faults. Exercise a progress event split across
worker exit without a final newline. The complete event must render.
A distinct read error during polling or final drain must drop the pending
prefix and report unavailable progress without skipping result verification.
Include a delimiter followed by a complete metadata event in the failed
polling read. Neither the damaged prefix nor this event may advance progress.
After a polling read error, check recovery on both a short read at EOF
and a full 65,536-byte read. For the full read, separate two failed worker
probes with a confirmed presence. Require both complete events to render
and final verification to run after confirmed exit.
Repeat the polling and final drain errors with a diagnostic on stderr. Closing only the diagnostic
reader must preserve the read status and the entire progress stream.
For the engine, forbid wait on the looping entry and require the
worker to remain tracked. Inject a failed field split with a
plausible prefix of the start ticks. Require a marker for each injection
and refuse both assignment and identity confirmation from that prefix.
Refusal diagnostics retain status 69 and expose only a bounded category/errno;
injected private exception messages, filenames and custom type names must remain
absent from both the capability CLI and timed-command boundary.
Observe an injected refusal in a separate interpreter with ordinary,
missing, closed and broken stderr. Require the exact injection marker alone
on stdout and status 69 after shutdown in all four cases. Only the working
stream should deliver the bounded diagnostic.
Missing APIs, kernel
support or permissions cause status 69 before media activity. Revocation
following admission preserves protection; it is not a successful shutdown.
A TGID marked Z is not quiescent while sibling threads are live. Refusal and
post-admission failure injections complement native Fedora interpreter runs. Its safety assertions require an authenticated
PID/start/SID and pidfd STOP, followed by two complete inspections while frozen:
every live thread must be in `T`/`t`, terminated threads may be `Z`/`X`,
and the nonempty sets of task IDs/start identities must match. Every thread's children are checked; same-session children are stopped
while the parent stays frozen, then revalidated as quiescent before its retirement.
A different-session child vetoes retirement even when it is a pinned zombie of
a timed helper. A child created by a non-leader thread must not be missed when the
leader's children list is empty. The pre-env double-signal fixture retains its
two-second limit and verifies that a startup loop cannot recreate a child between
escalation attempts. Its private readiness marker is published from the registration
loop after the first signal handler returns, so a second INT tests escalation
instead of signal coalescing while an instrumented handler is still active.
The pre-env observer returns one LF-terminated launch identity or elapsed
time for operations that publish data. Reap, harvest and signal requests
return status only. Validate the record before opening the launch gate or
using a duration in arithmetic. Reject embedded NUL bytes even when Bash
command substitution would discard them. A lost status diagnostic fails
the observation without replacing a prior error or the child's wait status.
For double INT, keep the first exit observation separate from the total
through collection and custody closure. Record the observation mode and
the decision and deadline in CLOCK_BOOTTIME nanoseconds on expiration.
Distinguish late signal requests from pending observations. For an exit
already proved, distinguish deadline checks before and after the handles
close. A late final timer reports post-reap-total without emitting a
successful duration. Exercise both recheck boundaries. Preserve status 124
when a diagnostic write fails and skip an already full diagnostic pipe.
Identity rejection, foreign parent and cached status additionally require a
successful second observation. Check it after reaping the child. Other cases
must not count a default success as evidence of that observation.
The descriptor probe checks each reader's executable and FIFO on standard
input, then collects both readers before reporting success. An empty table
or missing metadata for a descriptor still present in procfs cannot prove
isolation. A descriptor that has closed since enumeration may be skipped.

Uncertain-stop fixtures publish their first escalation
observation once, so retries cannot truncate a witness while it is being read.
The runtime contention fixture holds the update lock in a foreground subshell.
The read-only lookup has a two-second deadline. Both the lookup and the
contended update close the fixture's lock descriptor before execution. The
test verifies that it can acquire the lock again after the subshell exits.
Session-leader retirement additionally requires two complete
quiescent inventories of its other members. A running,
missing or unreadable thread, or changed task inventory, must also refuse KILL.
Parents resume with CONT. Missing pidfd support or any failed observation must
refuse unsafe force delivery and preserve
unconfirmed resources; process names and UID matching are never substitutes.
With `WORKER_ENGINE_SUPERVISION`, a registered group and a confirmed
engine identity, the GUI requests escalation with CONT. It leaves freezing
to the engine for that attempt even if the send fails. If the GUI cannot
confirm the engine's identity, it may use its own authenticated fallback
even while the engine is escalating. Generic workers also use the fallback.
These escalation deadlines do not bound closure of an
uninterruptible consumer. A retained active checkpoint protects new-protocol
admission after a crash, but an old executable cannot read it. The controlled
legacy-lock fixture qualifies owner retention during uncertain shutdown, not
exclusion after external SIGKILL destroys every historical lock holder.

```bash
python3 -B tests/multi-instance-real.py
```

This local qualification also runs in the required latest pinned yt-dlp CI
entry and the manual current-stable job. Both provision verified Deno first;
the pinned entry keeps its hash-pinned impersonation prerequisites, while the
manual entry resolves the selected stable wheel's own extra and checks Deno
compatibility as described above.
Its managed-runtime admission requires a usable `curl_cffi` target: successful
`--version`, `--help` or `--list-impersonate-targets` exit statuses alone do not
satisfy that contract. At least one complete Client, OS and Source row
must name exactly `curl_cffi`. Require a versioned client and an OS token
or the placeholder `-`. A three-word warning without a client version,
a longer provider name or an unavailable dependency cannot establish
support. This bounded probe combines both streams and assumes the vetted
executable uses that row format only for an available target.
A wheel without those dependencies is refused with 69.
This real-media fixture uses the wheel's own impersonation table.
It uses real yt-dlp, aria2, FFprobe and FFmpeg,
a loopback media server and scripted Zenity answers. It shares HOME, all XDG
roots, preferences and managed runtimes between instances. HTTP barriers prove
active transfer overlap, decoded frame hashes verify distinctive content,
and monotonic events record closure and quiescence before any rescue. It covers
three bounded GUI/GUI, GUI/CLI and CLI/CLI cycles, transfer and real remux
cancellation, D admission while B/C run, and authorized native partial resume.
These are bounded qualification cycles, not an unbounded soak test; barrier
expiry or a closure deadline failure remains a failure before rescue.
It also covers two URLs with identical names, different profiles sharing an
input, title truncation, and conflicts through a destination alias and a
different XDG runtime root. A real aria2 consumer paused with an open staging
descriptor proves that both staging and reservations survive until its stop;
independent transfers continue during that interval. Legacy exclusive locking
is exercised in both launch orders against the historical inode. To also run
an available, separately preserved 2.3.29 executable, set
`YTDLP_LEGACY_ENGINE=/absolute/path/to/old/download-video.sh`; its adjacent
helpers must be from that version. Application workspaces remain private
`/tmp/shared-destination-real-*` directories, independent of an artifact root
whose ancestors may not satisfy the application's private-directory policy.
If `TMPDIR` selects another evidence store, only the exact launched labels'
logs, statuses, pre-rescue inventories and fixture metadata/events are copied
there. Media, seeds, configuration and runtimes are never exported. The printed
evidence directory retains ancestor modes/filesystem metadata and redacted
scripted-dialog diagnostics so a startup refusal cannot become an empty log.
For both real-tools CI jobs, the container's `RUNNER_TEMP` holds that private
evidence store. After the run, `--stage-evidence` checks the expected scenario
labels, process statuses, observations, events and versions before writing
validated records to a fresh `shared-destination-public` directory in the
checkout. The upload action uses paths relative to that checkout. A failed
run retains its verdict and can export the available validated records with
`--partial`. Raw application logs and filesystem metadata stay private.

Scripted answers do not qualify visible desktop gestures; complete real Zenity
qualification, through either route above, remains separate. No network outage
or actual CIFS qualification is implied.

On a graphical Linux host with Xwayland, Zenity, D-Bus, libX11 and libXtst,
run the optional real-event variant through the same bounded wrapper:

```bash
YTDLP_QUALIFY_ZENITY_EVENTS=1 ./tests/repeat-qualification.sh --runs 1 --jobs 1 -- \
    python3 -B tests/multi-instance-real.py
```

`tests/zenity-x11-events.py` starts a dedicated X11 server and a private bus
without service activation. Startup reads the complete newline-terminated
Xwayland display reply before closing its pipe. The private bus must also
return a newline-terminated Unix address within ten seconds and 4096 bytes
including the newline. It requires one Unix path or abstract endpoint from
the daemon configured for this fixture. Startup retains ownership of each
child before closing its log and preserves its first error during cleanup.
A canonical headless regression
uses a real pipe with a separately gated newline and rejects the premature-read
control, incomplete EOF, malformed replies and oversized frames. Before semantic keyboard actions,
a disposable private window must receive two complete KeyPress/KeyRelease pairs
with matching window/keycode within a bounded readiness wait; accepted XTest
requests alone do not prove delivery. Readiness records carry their own `title`
so the New download reader can consume the shared event stream.

Both adapters compare completion replies after removing only trailing LF
bytes. New download requires its exact label and status 0 or 1. Open folder
requires empty text and status 0. Forward the original bytes on acceptance.
In the multi-instance path, record the returned status and label match
before refusing a selection. Check the dialog events before the restart
marker. The marker alone cannot prove that a new entry window appeared.

The adapter injects window-close and activates the real Cancel button in
entry/progress windows, including transfer and real remux cancellation while
other instances continue. It selects New download in a real completion dialog
and closes the new real entry. Ordinary URL/profile/folder selection is still
scripted. Event records identify real windows and monotonic emission times;
this is not a human gesture. This subset alone does not satisfy either complete
real Zenity route; the autonomous entry point above uses the adapter with the
remaining scenarios and outcome assertions. Missing graphical capabilities
fail this opt-in run, never silently turn it into a scripted PASS. Cancel uses
Tab then Space for entry and Space on the initially focused Cancel button for
progress; `escape` is a separate action.
Short response controls distinguish `ZENITY_CANCEL=41` from `ZENITY_ESC=42` and
retain the normal cancellation status 1; progress input stays open until the
verdict so EOF cannot fake cancellation. Keyboard readiness does not extend the
adapter's 10-second dialog-result timeout or retry a failed semantic action.
The ordinary headless CI matrix remains independent.

In `tests/coordination-integration.py`, check the private aria2 helper's
top-level and `classify` help with ordinary, closed and full stdout.
Require 70 when help cannot be delivered, including unbuffered output.
Check that a closed stdout does not redirect the help text to stderr.
A missing required option must still return 2 with no standard output.

Exercise the engine's `media-local-safe` decision with a temporary
destination. Only a complete `workspace` line under status 0 may allocate
a separate directory. A complete `local` line under status 0 stays in
place. Test empty, truncated, NUL-containing and extra records, status 1
with and without a reply, and other errors. Require 129, 130 and 143 to
propagate unchanged. All other failures must stop the engine with 73.
Check both the storage announcement and the actual directory contents.
With a full or closed stdout, require `IO_ERROR` and the result-channel
advice, retaining ENOSPC or EBADF. A directory open failure must still
report the underlying inspection error. On `commit`, direct the receipt to
`/dev/full` and verify the components were published, the advice identifies
the failed reply and the private filename remains absent. Also check the
reply to `progress-plan` and the separate `publish-media` case below.
Compare the original silent check with `--print-verdict`, including a
failed directory open and a failed output write. A relative or empty path
or a `..` component must give 65 with no verdict in explicit mode and
remain a silent refusal with status 1 otherwise.
For metadata, coordination and disk workspace roots, return a valid path
with status 129, 130 or 143 and require the same exit without a storage
diagnostic or any new entry. Repeat the coordination probe with an
embedded NUL and status 143. Check that 1, 65, 70 and 137 still give 73.
For `check-space`, verify the in-place
bypass, success before transfer, and rejection before transfer with the
same interrupt statuses or 73 for all other failures. An unsuccessful
check alone must not produce a disk-full diagnosis.

The private-plan suite exercises shared/exclusive ancestor reservations,
including `tests/coordination-integration.py` against isolated copies of both
historical UID roots. Real locks cover nominal conflicts, old/new launch orders,
independent families, transient write-probe failure and recovery. Checkpoint
controls cover the other registry's active/ambiguous record, passive ownership,
partial activation and nonce-bound cleanup. ENOSPC is injected at the probe;
the actual disk is never filled. A failed or unreadable registry must not become
a new coordination namespace. During save, pair a missing root or corrupt JSON
with an ambiguous entry in the remaining owner's inventory. Check the original
ENOENT or JSON decoding cause, the collision note, the untouched checkpoints
and the preserved symlink.
Cancellation retains both sets of descriptors
until consumers are confirmed stopped.

The batch cleanup actor checks both consumers of the native output template.
Inject a relative or unterminated record on admission, then an empty,
multiline or NUL-containing response at the last Firefox HLS preflight
in separate runs. Require an injection receipt, status 65, no transfer and
an empty private workspace. A failing helper retains its own HLS status.
With a NUL in the reply, preserve 143 without a diagnostic at admission
and 70 at the final probe. Check cleanup in both cases.
The valid control checks both output arguments in the final transfer.
The resource resume scenario verifies the exact non-ASCII template bytes
with and without ownership under `ascii:ignore` and `utf-16` stdout settings.
That scenario also checks the exact filesystem bytes and final LF from
`publish-media` under lossy ASCII. Direct its result to `/dev/full` after
a real local copy and require 70, `PUB_UNCERTAIN`, stage `result-record`
and ENOSPC. Attribute the failed receipt to standard output and retain
the advice to inspect the destination and recovery files. Check both file
contents and preserve the original source.
In the private roots and publication scenario, replace a valid plan and a
local media source with writerless FIFOs at their respective opens. Guard
against a blocking open before entering the kernel. Require a real open in
each case, descriptor closure, status 65 with the specific refusal, empty
stdout, an untouched destination and preservation of both original inodes.
In the copy-phase check, distinguish the staged media descriptor from
the result stream. Force a one-byte initial result write and require
the remaining bytes exactly once after the complete file appears.
The frozen replay scenario checks direct classification bytes and the
engine's reservation handoff with CP037 stdout. The multitrack progress case
requires a complete UTF-8 plan and a controlled status 70 on `/dev/full`.
For private outputs, inject EIO on the first metadata read after creation.
Require the distinct `PRIVATE_STORAGE` reason, EIO and status 65 with no
output or private name in the diagnostic. Check that the descriptor closed
and the file remained empty. An open refusal must not claim creation.
For private JSON inputs, inject EIO while inspecting the opened descriptor.
Require PRIVATE_STORAGE with the original errno before decoding and verify
descriptor release. A lone stream close error uses the same diagnostic.
When decoding already failed, require PLAN_INVALID and retain the close
error as a secondary note.
The resource and late-signal cases check exact ASCII build and commit counts
with CP037 text streams. A pending signal during handler restoration must
preserve the committed components and suppress the success record.
The same commit fixture substitutes NUL and an unencodable surrogate in
each manifest directory. Require status 65, a controlled validation reason,
empty stdout, a private path absent from diagnostics, unchanged staging
content and identity, and no destination entry.
In the reservation fixture, force the component commit through its no-replace
fallback. Require the rename error number and status 65 for each refusal.
Only an unsupported operation warrants the filesystem support diagnostic.
Require an unchanged staging file, no destination and no name in stderr.
In the two-component staging fixture, inject EIO while inspecting the
second `.aria2` entry. Require the exact injected exception before any
publication attempt. Verify the control and both components, then check
the independent duplicate-name refusal.

Run `python3 -IB tests/zenity-autonomous-integration.py -v LocaleProtocolTests`
for the dialog encoding boundary. Confirm each injected reply, including
NUL, missing or surplus LF, stderr alone, both streams and a nonzero exit
with valid stdout. For a failed session probe require the encoding error
and status 69 even with a usable fallback. Skip a malformed candidate and
check the next alias in the child while preserving the parent categories.

The GUI allocator witness requires one invocation with the isolated helper
arguments in both `C` and `C.UTF-8`. Verify an intact non-UTF-8 path and
reject NUL, missing or surplus LF, another path, empty or oversized output
and a failed producer without assigning the destination variable.
Check the exact bytes emitted by `private-root` and `coordination-roots`
under UTF-8, lossy ASCII and UTF-16 stdout settings. A failure admitting
the second registry must emit no paths. An output failure on `/dev/full`
must report the original I/O error with status 70.
At the Bash boundary, inject a failed read and a successful prefix read.
Both must return 73 before creating any lock. Verify that a complete
single-root response after alias deduplication still admits the destination.
Interrupt a real exclusive key read in each registry separately. Check
that the read was reached, the engine returned 73 and no admission or
active checkpoint was published.

Disk-space controls compare inherited and explicit selected metadata at exact
thresholds, with overrides, null/invalid sizes, approximations and multiple
formats. The actual engine admission branch must refuse before transport and
publication sentinels can write media; its adequate-space control reaches both.
The original delta-only estimator must fail that oracle, independently of the
diagnostic wording. This does not claim to reserve disk capacity.

The private-plan reservation tests also fix a 255-byte filesystem name limit
and independently exercise 231-byte derived names plus the 24-byte suffix
reserve. ASCII and two-, three- and four-byte UTF-8 identifiers are admitted
at that boundary; 232- and 233-byte components are rejected before state or
replay publication. Counting characters instead of bytes, or reducing the
suffix reserve, must fail these oracles. A separate unpatched observation reads
the actual `PC_NAME_MAX` of the processing and final directories and exercises
its exact reserved byte boundary. Controlled limits `(255, 254)` and `(254, 255)`
prove that either directory can impose the smaller budget without a mount.

Literal extractor and compatibility-character IDs remain unchanged in the frozen
replay and direct manifest, separately from NFKC/casefold alias exclusion for
reservation families. The helper then commits these components privately and
publishes a synthetic assembled Unicode file to a distinct permissive directory.
A different second source cannot replace that published file: status, bytes,
identities, timestamps and the unrelated witness are checked independently.
Real media assembly is qualified separately by the real-tools suite; the
permissive local fixture never claims CIFS validation. Separators, controls,
metacharacters, bidi/joiner/variation marks and decomposed combining marks in
format IDs remain refused; the tests do not silently normalize those IDs.
Colon-bearing IDs are accepted literally, without claiming their filename
portability on every SMB/Windows server.

In the private-plan suite, save a verified publication from a separate
workspace with a simulated mapped UID. Require a passive name veto with
no ownership or binding in either registry. Repeat for a disappeared file,
checking the error and the veto if it returns. A local file with another
UID, a sidecar, a link or an ambiguous file without a receipt must still
prevent saving. After interrupted receipt handling with an ordinary local
UID, a later local run must not adopt the published audio as an input.
These cases do not qualify a real CIFS mount.

In the coordination suite, fail a read in the second registry and the
subsequent save in the first. Keep the read error and cause, record the
write error as a note and verify both records remain unchanged. After a
failed cleanup save, verify the warning and a later refusal with status 75
even without a partial file.

Fail the first state replacement during native
preflight, both at admission and just before a native transfer. A new
partial file must remain intact. Require two passive checkpoints without
resume authority and refusal on retry. With an unchanged admitted partial,
the same early failure must preserve its prior resume eligibility.
Introduce a partial component and a subtitle after admission of ordinary
plans. Require a preflight refusal, no replacement of either file and a
refusal in each registry on retry.

Use the literal filename from the plan when reserving titles with a leading
ellipsis, a fullwidth solidus, a care-of sign or a literal leading dot.
Confirm the normalized family, conflicts with aliases and child tracks, the
native output template, exact partial resume and refusal after a change.
The original tests for invalid literal path components still apply.

The remaining private-plan cases exercise
Unicode/case aliases, different URLs and overlapping intermediate families,
unchanged owned resumes, ambiguous legacy partials and active-record retention
after uncertain shutdown. Incarnation cases distinguish a recreated destination
from an active checkpoint for an older directory while retaining lock keys,
old records, alias convergence and refusal when handle identity is unavailable.
A bounded real inode-reuse experiment complements the deterministic checkpoint
oracle; failure to obtain reuse is inconclusive, not a successful witness.
Keep the media digest fixed and vary the checkpoint's directory, family,
incarnation and schema type independently. For version 1, keep the accepted
legacy filename and binding when varying directory identity or family.
Test a current binding on its own and a version 1 record carrying the
current incarnation separately. For current and legacy records,
substitute JSON `true` and `1.0` for a one-byte size. Require the precise
ambiguity refusal before any write, with valid positive controls and vetoes
from the other registry still exercised. Reject invalid stat types at both
plan reads. A plan with a directory incarnation but no original binding
cannot adopt an older record. Keep a positive original-plan control.
Exercise both directions of a handle availability change with coexisting
records in one registry. A completed file in either history must prevent
admission before any write. Verify that a proven different incarnation
does not veto and that a superseded partial cannot grant a resume.
At the target checkpoint path, contradict the active owner's identity,
family and handle independently. Require a busy refusal before any write.
Keep the positive control for an older generation under its own name.
The descriptor barrier replaces the visible destination after observation and
requires refusal while the authenticated inode remains pinned. A second
replacement at the inventory's first successful identity observation must
never redirect the directory listing. Verify the injection, identity refusal
and preservation of the replacement file. The real shared
matrix compares checkpoint digests before and after its own cycles: its records
must become passive, while older active records must remain byte-identical.
Resume cases keep the request, filename and formats
fixed while changing the full media ID beyond its 64-byte filename prefix, or
changing either extractor field. Both inherited and per-download identities
are covered; refreshed signed URLs and either available extractor field remain
valid positive controls. Missing, null or malformed identities permit a fresh
transfer but never authenticate its later partial. Pre-identity checkpoints are
not upgraded into ownership. The regression must fail against the former
binding; removing the missing-binding admission guard must also fail.

Qualify the following four independent oracles on disposable source copies.
Each mutant must fail its intended assertion before rescue; a startup error,
unrelated timeout or rescue killing the witness is not an oracle success.

| Oracle | Controlled input and positive control | Mutation that must be detected |
| --- | --- | --- |
| Process observation | Marked orphan in a new SID, plus the intentionally opened external viewer | Disable marker observation: the actual Zenity verdict must no longer satisfy the orphan-rejection assertion |
| Deno checksum | A valid ZIP with a deliberately wrong expected checksum; reject before extraction, execution or activation | Disable checksum verification: the integrity/no-extraction assertion must fail |
| Copy stability | Change the source in place after the first write, at constant and changed size. Separately shorten or lengthen only the copy by one byte at sync. Reject both causes at copy validation, identify the affected side and preserve the source. An intact copy succeeds. | Disable source-stability verification or attribute a size mismatch in the destination alone to the local source. The corresponding rejection or diagnostic assertion must fail. |
| GUI result containment | A separate engine returns success with an outside path; an inside path is the positive control | Disable GUI containment: the outside-result rejection assertion must fail |

Record source identity, the intended assertion and pre-rescue outcome for each
run. These procedures describe qualification requirements, not evidence that a
particular working tree or mutant has already passed.

## Release maintainer preflight

The preferred preflight is the repository helper:

```bash
bash ./scripts/release/release-preflight.sh \
  --confirm-single-maintainer-self-review \
  vX.Y.Z
```

The single confirmation records that single-maintainer self-approval is an
intentional operating choice. The script verifies through the GitHub API that
administrator bypass is disabled and the sole selected `v*` deployment policy
is a **tag** policy. It also verifies Immutable Releases, exactly one required
reviewer, that the reviewer matches the authenticated GitHub account, that
self-review remains allowed for this single-maintainer mode, secret scope, the
pinned public certificate, the dedicated signing subkey,
signed-tag/HEAD/version identity, and source/published-release metadata
coherence. It warns when the signing subkey is within 90 days of expiry.

For manual workflow recovery, invoke the workflow from the exact same tag:

```bash
gh workflow run release.yml   --ref vX.Y.Z   -f tag=vX.Y.Z   -R OscarFrog/yt-dlp-aria2-downloader-gui
```

Before pushing a release tag, confirm that GitHub Immutable Releases are
enabled for the repository:

    gh api \
      -H 'Accept: application/vnd.github+json' \
      -H 'X-GitHub-Api-Version: 2026-03-10' \
      repos/OscarFrog/yt-dlp-aria2-downloader-gui/immutable-releases \
      --jq '.enabled'

The command requires repository administration read access. A successful
preflight must return:

    true


Before approving the `rpm-sign` environment deployment, also verify the
`rpm-signing` GitHub Environment itself:

1. `RPM_SIGNING_PRIVATE_KEY_B64` and `RPM_SIGNING_PASSPHRASE` are environment
   secrets, not repository-level secrets;
2. exactly one required reviewer is configured for this single-maintainer
   repository, that reviewer is the authenticated maintainer, and self-review
   remains intentionally allowed;
3. deployment branch/tag rules are restricted to the minimum release paths
   required by the tag workflow and any intentionally retained
   `workflow_dispatch` recovery path;
4. the public certificate still has primary fingerprint
   `7B54065FE061E78ED2C96252E3BE996196ABEA7F`;
5. the dedicated signing subkey is
   `1F5B769CE48A08AAC0A7D9DDECC9894B41830245` and has not expired or been revoked;
6. a temporary import of the environment private bundle shows the primary as
   an offline `sec#` stub and the dedicated signing subkey as usable secret
   material; the primary private key itself must not be present in CI.

For a maintainer-requested publication of a named version, use the authenticated
GitHub deployment review. Re-read the canonical repository's `release.yml` run
and current attempt, its event and tag ref, the signed tag object's ID and its
peeled commit. They must match the authorized release and preflight. Confirm
that the validated build succeeded and that `rpm-sign` is waiting in this run.
Read `actions/runs/{run_id}/pending_deployments` and match the environment ID
to the live `rpm-signing` environment. Require `current_user_can_approve: true`
and the authenticated maintainer as the configured reviewer. Recheck the
identities immediately before submitting `state: approved`, a release-specific
comment and only that environment ID to the same endpoint. Verify the recorded
review and follow the signing, publication and public verification jobs. A
changed attempt or mismatched identity requires fresh evidence. An ineligible
account must leave the review pending for the authorized reviewer. [GitHub deployment review API](https://docs.github.com/en/rest/actions/workflow-runs#review-pending-deployments-for-a-workflow-run)

After the final `publish` job succeeds, download the release RPM and independently
confirm its signer and isolated trust binding on Fedora 45:

```bash
rpm -qp --qf '[%{OPENPGP:pgpsig}\n]' ./yt-dlp-aria2-downloader-gui-X.Y.Z-1.fc45.x86_64.rpm

VERIFY_ROOT=$(mktemp -d)
VERIFY_KEYRING="${VERIFY_ROOT}/keyring"

mkdir -p "$VERIFY_KEYRING"
chmod 700 "$VERIFY_ROOT" "$VERIFY_KEYRING"

rpmkeys   --define "_keyring fs"   --define "_keyringpath ${VERIFY_KEYRING}"   --define "_keyring_lockpath ${VERIFY_KEYRING}/.keyring.lock"   --define "_rpmlock_path ${VERIFY_KEYRING}/.rpm.lock"   --import ./RPM-GPG-KEY-OscarFrog

rpmkeys   --define "_keyring fs"   --define "_keyringpath ${VERIFY_KEYRING}"   --define "_keyring_lockpath ${VERIFY_KEYRING}/.keyring.lock"   --define "_rpmlock_path ${VERIFY_KEYRING}/.rpm.lock"   --checksig ./yt-dlp-aria2-downloader-gui-X.Y.Z-1.fc45.x86_64.rpm

rm -rf -- "$VERIFY_ROOT"

gh release verify vX.Y.Z -R OscarFrog/yt-dlp-aria2-downloader-gui
gh release verify-asset vX.Y.Z   ./yt-dlp-aria2-downloader-gui-X.Y.Z-1.fc45.x86_64.rpm   -R OscarFrog/yt-dlp-aria2-downloader-gui
gh attestation verify   ./yt-dlp-aria2-downloader-gui-X.Y.Z-1.fc45.x86_64.rpm   -R OscarFrog/yt-dlp-aria2-downloader-gui
```

A specific release is considered qualified only after its final `publish` job
has completed successfully. The presence of immutable-release, attestation, or
asset-verification commands in the workflow alone is not evidence that a
particular release actually passed those checks.

## Post-release evidence qualification

After publication, `scripts/release/release-evidence-qualification.sh` independently
binds the immutable public release, its assets, checksums and attestations to an
expected tag commit. It also requires the exact-SHA successful release run, the complete PR tree
qualification proof described above, and recent successful runs of
`real-tools.yml` and `shfmt-update.yml` on `main`.

When fresh evidence is needed, start both workflows from Actions on `main` or
use the following commands. The shfmt workflow can prepare a review branch
when it finds a newer formatter. Wait for both workflows to succeed.

```bash
gh workflow run real-tools.yml --ref main
gh workflow run shfmt-update.yml --ref main
```

Then run the read-only verification in the repository checkout.

```bash
release_sha=$(git rev-parse 'vX.Y.Z^{}')
bash ./scripts/release/release-evidence-qualification.sh vX.Y.Z "${release_sha}"
```

All five source workflows, including `qualification.yml`, are mandatory; the
former optional extended-qualification flag no longer changes this contract.
By default, the generated Markdown report is written below `qualification-evidence/`, an ignored local output.
Supply a third path to place it in a separately managed evidence archive.
Quote paths containing spaces. Relative paths start at the repository root.
Before collecting evidence, the script rejects extra arguments with status 64
and directories or paths ending in a slash with status 65. It creates the
parent directory only when writing the report.

For each workflow the collector takes the first eligible run in GitHub's
newest-first list of the last 20 successes on `main`. It accepts
`workflow_dispatch` and historical `schedule` events. Both timers remain
disabled. The report lists each event and run URL. A failed freshness or
proof check stops collection without falling back to an older run.

For real-tools, `scripts/ci-validation.py verify-dispatch` requires the source
identity job, pinned shared-destination job and current-stable job to succeed.
The current-stable job retains its historical name, `Scheduled current stable
yt-dlp`, even for manual dispatches. For historical timer runs,
`verify-schedule` requires the pinned job to have been skipped.
The verifier checks the selected event, canonical repository, main branch,
workflow path, source identity and exact attempt twice around job inspection.
Every reported step in an executed job must have a nonblank text name.
All required steps of each executed job must occur exactly once and succeed,
including prerequisites, media checks, shared GUI/CLI tests and evidence
uploads. The report records the verified attempt and source tree.
These checks remain separate from release and PR qualification.

Both triggers use the same `MAX_SCHEDULE_AGE_DAYS` setting. The collector uses
the original `createdAt` timestamp exported by GitHub CLI, never a rerun's update time. The collector requires a complete absolute
RFC3339 string with a timezone (`Z` or a numeric offset), allows optional
fractional seconds through nanosecond precision, and checks calendar validity.
It validates the JSON value before shell extraction can discard trailing LF or
NUL bytes. Empty, relative, malformed and partially recognized dates fail with
65. The existing whole-second comparison rejects future dates and ages greater
than fourteen days; the exact fourteen-day boundary remains admissible.
Both date conversions must succeed and produce canonical signed decimal
seconds with at most 18 digits. A failed clock probe is a refusal even if
it printed a plausible time. The comparison handles large positive day
limits without multiplying a value that could overflow. A collection
failure must stop before either run is handed to the report writer,
including when the caller tests the function in a conditional.
`ScheduleDateTests` in `tests/ci-validation-integration.py` exercises these
boundaries with an independent fixed clock, timezone variants and a mutation
that removes the JSON date guard. The test clock does not change the host clock
or provide a production override.

## Real-world checks on Fedora 45

Keep separate verdicts for synthetic cases, real tools, the actual Fedora 45
Workstation graphical session and live providers. No category substitutes for
another. Follow the [controlled Zenity procedure](#controlled-real-zenity-qualification)
and keep the full graphical journey on one candidate in one campaign.
Use authorized examples for each provider in the private campaign plan,
including the authenticated video profile and a multilingual catalogue.
Record unavailable media, permissions or providers as gaps. Keep URLs,
credentials and private destinations out of shared evidence.

Exercise URL entry, analysis, video and audio choices, resolutions, formats,
audio tracks, subtitles, destination, progress, cancellation and errors.
Verify persistence, inspect and open the saved files. Include sequential and
simultaneous transfers and a new successful request after cancellation and
after an error. Record each expected and observed outcome separately.

After the automated suite passes, perform lawful manual tests:

1. download one complete MKV video;
2. download one native audio track;
3. download one YouTube video with the authenticated Firefox HLS profile;
4. cancel one direct transfer and one fragmented HLS transfer;
5. test a destination containing spaces, Unicode characters, and `%`;
6. verify that a second concurrent download targeting the same output cannot
   corrupt files created by the first one;
7. interrupt the authenticated HLS profile during the final FFmpeg remux and
   verify that no FFmpeg process remains;
8. verify one audio and one video result with FFprobe before opening them.

Verify that cancellation stops the download, the final files open correctly,
the audio extension was not forced by the interface, and no worker process is
left behind.

## Locale-stabilized probes

Version, help, and progress output is generated under `LC_ALL=C` for stable
parsing. Zenity windows remain in the graphical session's locale.
The startup probe checks the capture, track selection and progress launch sites.
Record exactly one positive Zenity PID equal to the child's own PID.
Capture directory updates without a child must leave that evidence intact.

## Stress validation

`.github/workflows/stress.yml` qualifies pull requests after its cheap
identity/coherence/syntax gate, retaining twenty distinct timing tuples in four
shards. The full shell contract is still required by the final aggregate. Each tuple
runs `tests/mock-integration.sh --group stress-signals`: the complete signals
group plus network cancellation and runtime error/progress scenarios that also
consume startup/cancellation delays. It covers cancellation/late completion,
PGID publication, worker startup, FFmpeg startup and `setsid` startup. Staging
mutation fixtures synchronize on readiness before replacing an inode, so their
startup delay does not change the tested state; they remain in the full suite.
The unrelated engine, GUI configuration, installer and static scenarios remain in
the full suite and are not repeated for each timing tuple. Each shard retains
five bounded five-minute iterations and ten-second termination grace periods.
A failed iteration stops its shard. The other shards finish independently,
and the aggregate requires every shard to succeed.

Every iteration runs the rescue tests. Seven negative cases deliberately
leave one private child alive. Only in those cases, the fixture advances its
local deadline clock once non-consuming pidfd observations show that the
intended child alone survives. They check the injection, deadline check,
terminal `EBUSY`, independent rescue and cleanup. They exercise an expired
deadline without measuring the physical grace period. Real signals, kernel
observations and the owner's final collection still run.

In the three lost-leader cases, only the controller can release the descendant
by pipe after checking the live process, retained files and destination lock.
Only in `stress-signals`, after collecting the leader and before release,
the fixture records the engine's 100 ms wait requests without sleeping.
It checks the two initial polls, both 30 + 20 shutdown budgets (direct and
EXIT) and the persistent force state. A missing or extra pause fails the case.
All process scans, refusal checks, lock attempts, release and final reaping
remain real. The application and other cases keep their clocks and deadlines.

The FULL and every stress iteration use the same diagnostic policy in
`ProcessTests`. Observations of real fixture consumers use
`sample_consumers()`. This includes the GUI and CLI engine-wrapper and timed
FFprobe cases immediately after readiness, and the first observation used to
admit the timeout launcher or inspect a subgroup before escalation. The
existing pre-rescue observation in teardown is covered when the fixture has
registered child processes. The final independent rescue check retains its
ordinary observer settings. The
consumer's ready marker establishes its own progress. Helpers and descendants
can still exit or change parent while procfs is sampled.

For the GUI and CLI engine-wrapper cases, park the producer on a private
FIFO instead of spawning polling children. Park the engine at its first
ordinary worker delay on a second FIFO. Observe consumer readiness and the
engine barrier before sampling. The controller releases the authenticated
producer with `R`, confirms its exit by pidfd and checks its reply before
releasing the engine. Keep the actual engine delays, lock checks, TERM,
last resource access and final status. The timed FFprobe cases retain their
file handshake and sample after producer exit.

Record the consumer generation for possible adoption before the required
registration. This never authorizes a signal. If admission or the first
sample fails, send `C` on each pending gate and let the owner shut down
its subtree. Inject both refusals in both modes. Only the sample refusal
emits the public sample diagnostic. Withhold a cleanup receipt separately.
Require both release bytes, the original exception, terminal pidfds before
independent rescue and collected children afterwards. A later HLS case
still requires an idle controller. A missing reply, failed shutdown or
secondary teardown error cannot make a refused observation successful.

In the GUI timeout subgroup case, two private FIFOs keep the worker and
its owner from spawning polling children during the first sample. The
worker publishes the timeout identity and opens its gate before notifying
the owner. Wait for group recovery and consumer readiness. Only a complete
sample and a live, matching consumer permit normal release (`R`). A refusal
uses a separate cleanup byte (`C`) and stays fatal. Require the exact
acknowledgement, TERM and worker shutdown. Preserve incomplete cleanup as
a note on the first refusal, including a missing acknowledgement after
a successful wait. Check the pidfd before draining pipes. Never retry
a refused sample to obtain a verdict.

A successful observation emits nothing. On the first refusal at a covered
boundary, the test writes one `process_first_failure` JSON record to stderr.
It identifies the native operation, phase, attribution and available errno.
Public correlation uses fixture-local aliases. Teardown propagates the saved
error. A traceback may therefore report the same refusal again. Read the
packet alongside the method name and the runner's iteration header. The
diagnostic path also accepts synthetic errors in closed test fixtures.

The Bash mock scanner reports a refused observation on stderr as
`mock_scan_failure`. Its stage identifies owner authentication, announced
consumers, retained identities, sampling or output. A valid errno can
accompany the stage. Only a matching, validated native refusal adds the six
public diagnostic fields described below. Keep the first refusal and any
shutdown failure separate. Status 70 leaves the previous registry unchanged.
An incomplete observation establishes neither a surviving child nor an empty
process set. It cannot authorize a signal or a fresh sample to claim success.

A refused native `SNAPSHOT` adds a `snapshot_failure` note to the original
exception when the observer supplied validated detail. Its public fields are
`schema`, `complete`, `errno`, `operation`, `phase` and `source`.
`complete` describes the diagnostic packet. The snapshot itself failed.
`stat_parse` identifies a malformed stat record. Invalid PID, state, parent,
group, session, flags, thread count and start time each have a field-specific
operation. Every such refusal preserves EIO and omits the field value.
On a refused group field, `SNAPSHOT` distinguishes a missing field, invalid
syntax, an unsigned overflow, a negative value, and the complete Linux
no-sighand tuple. The last category requires the original record to match
the enumerated PID and the full stat layout. All five reject the stat record.
Only the complete no-sighand tuple (PPID 0, PGID and SID -1, zero threads,
positive start) can trigger a separate check for concurrent reap. It supplies
no identity, membership or absence evidence. After clean descriptor release,
`SNAPSHOT` may omit that entry only if two consecutive fresh opens of the
same PID directory under the same procfs root both return `ENOENT`. This
requires stable procfs visibility, as for a PID already missing at first open.
A present or reused PID, `ESRCH`, any other error or a failed close stops
confirmation and preserves the original refusal and any close failure.
There is no second stat read or retry of the census. This checks pathname
absence only. It never proves exit, reaping or argv coverage. The observer
must still appear in its own census. The public packet carries no PID, field
value or start tick. Other commands retain their existing stat diagnostics.
After `communicate` returns the captured streams, an observation refusal during the
HLS terminal quiescence check retains its primary error. When both streams are
available as bytes, the private controller may attach a public
`hls_terminal_quiescence` note. Its `success_message` boolean records whether
either stream contained the complete fixed success message. The note contains
only that boolean. The failed census and the final scenario verdict remain open.

After a successful census, the per-group `QUIESCENT` request can still fail.
A native refusal can carry a `quiescent_failure` note with the same six
validated public fields as `snapshot_failure`. Require the query scope,
the original errno and the requested leader identity on both coordinates
before projecting the diagnostic. No PID, start tick or command is included. The refusal
remains fatal even if the note cannot be recorded.

For a rejected process group field, `quiescent_<read>_<reason>` identifies
the initial stat read or the check before or after pidfd binding
(`initial`, `before_pidfd`, `after_pidfd`). The five reasons match the
census categories above. Only the original bytes are classified. Even a
complete kernel sentinel remains an EIO refusal here. No census exception,
additional lookup or retry applies to that refusal.

After recording a selected HLS process, the witness reads its identity again.
A refused leader STAT at this step can carry an `hls_selected_stat` note with
the same six public fields. The diagnostic must match the queried leader,
zero start coordinates, query phase, unknown source and original errno.
No PID, start time or field value is published. A refusal still fails the
sample. It cannot establish disappearance or authorize another census.

Only the intermediate capture iterations after the nominal TERM call returns
use the held group pidfd instead of binding a new handle while the engine is
reaping its children. Each iteration still inventories adopted children,
records new handles and rechecks the selected leader's start time before
polling its exact generation. No event means still active. Accept only a
single POLLIN, optionally with POLLHUP, for that descriptor as an exit
observation. A different event fails the sample without another query.
A missing handle requires a fresh group check. A refused check never falls
back to polling. Registration, the pre-signal sample, both final censuses
and rescue still require fresh group checks. No intermediate observation
authorizes fixture release.

A refusal in the HLS capture loop during the census, selected identity
recheck or group check can carry a separate `hls_capture_loop`
note. Its value is `before-nominal-term-return` or `after-nominal-term-return`
according to whether the nominal SIGTERM call has returned at that iteration.
This note identifies the controller step only. The original observation error
and its available native diagnostic remain authoritative. Other sampling sites
do not have this note.
During SAMPLE or SAMPLE_RESULT, binding a new member of the trial cgroup uses
the same original stat bytes and expected leader PID to distinguish a missing,
malformed, out-of-range or negative pgrp and a strictly validated kernel
sentinel. These five registered_group diagnoses retain EIO, attribution phase
and registered source. The candidate has no established generation or public
alias. None of the five grants disappearance, group membership or argv coverage.
For these refusals, the optional integer `registered_group_read` in the
Watch failure event identifies the initial stat (1), the confirmation before
pidfd binding (2), or the confirmation after binding (3). A historical
event without this field leaves the read unknown. An invalid ordinal marks
the diagnostic incomplete and preserves the original refusal.
`inventory_incomplete` identifies a census missing the observer itself. On a
successful wire reply, the Python client also requires the native child's PID
in the table and checks each canonical positive Linux PID and stat row before
handing that table to a cancellation witness. A malformed success is a
protocol error (`EIO`).
The system operations retain their own labels. The detached HLS regression
exercises a refused census and checks collection through held pidfds. The GUI
registration test checks its two announced processes directly before and after
the signal. It verifies both generations, their parent, group and session,
the consumer's open resource and both live pidfds. A refused post-signal STAT
for either process remains the test error even if releasing the fixture then
lets the launcher collect its child normally.

Sample each new cgroup member immediately after its own confirmation,
before attempting to bind the next candidate. Store one report per PID
within this pass only. Keep the PID and start tick for generation checks.
Recheck the bound pidfd before reporting a live group or engine candidate.
A confirmed exit retains the privacy finding, without supplying a wait status.
A later admission failure must preserve earlier positive URL observations
and any earlier sampling refusal. It still prevents a successful census.
Explicit registrations are already known. The ancestry-only order is
unchanged. A two-child gate releases the first child during the second
confirmation and checks both acceptance and refusal, including a malformed
engine operand before the refusal. No read can recover arguments already
released by a process.

For a cgroup trial the observer reads the leader's arguments for privacy
immediately after the first live pidfd check, through the procfs directory
already bound to that generation. This read has no engine query. Only a
nonempty read through EOF with a successful close can cover the current
sample if the same pidfd confirms termination during the leader stat.
No earlier sample supplies coverage. An empty read, disappearance or HUP
alone cannot establish what the command line contained.

A live group still requires the ordinary post-stat read after the pidfd
recheck, even with PF_EXITING set. A zombie leader with live siblings
still requires the authenticated thread path. Only that ordinary read
can establish an engine match. A missed required read on authenticated
exit increments `argv_exit_gaps`. A read error remains a refusal even
after a successful early observation. Positive URL detections from either
read persist. An error before stat carries no sampled state or flags.
The environment-marker lookup retains its own admission path. A bound exit
between a live stat and marker open gives no admission. Cover both unreaped
and reaped exits. A failed marker open or read stays fatal even if the group
has terminated by the time the failure is handled.

A successful cmdline open can be followed by ESRCH on the first read or after
a prefix. The native qualification observer retains positive URL detections
from that prefix and propagates the original read error. The terminal evidence
records the incomplete observation separately from its positive findings.
When available, the separate read diagnostic reports the failed read's ordinal,
the number of bytes already received, the task role and the bound pidfd state.
The optional paired fields `sampled_state` and `sampled_exiting` describe the
authenticated task row already read before the failed argument read. The latter
records the PF_EXITING bit. The pidfd observation is taken after the failure.
Collecting a child or seeing its pidfd become readable cannot establish the
contents of the unread portion. The deterministic fixtures cover EOF, a read failure
before any byte, and failures after neutral and URL-bearing prefixes. After
an observer refusal, the driver polls the owned child and attempts a fresh,
non-qualifying result observation through its previously admitted directory.
An unavailable observation stays explicit before rescue.
If terminal observation fails, an older live identity guides a fresh identity
check before rescue. A live-residue finding requires a current observation
of a live process or a still-running owned child. The harness records the
rescue attempt even if the earlier identity has already disappeared.
A pre-publication cancellation still requires the live remux observation.
Failure to close the topology stream after a failed write is a secondary
diagnostic. The first write error remains available to the caller.

The runtime-manager job runs each hardening group once: `validation`,
`rollback-admission`, `recovery`, `cache-identity` and `transactions`. Each group
has its own initialized private fixtures and a two-minute wrapper with the
existing ten-second termination grace. The job records every group status and
fails if any group fails; its required check name and job deadline are unchanged.
The transaction group retains ten internal lock-contention and double-rollback
cycles, with updates, rollbacks and journal recovery sharing their state in the
original order. No scenario is removed or repeated merely to fill a group.

The full runner schedules the same five groups through its existing bounded
worker pool. Direct invocation without `--group` still runs every phase in the
original order. These semantic groups cover the expanded exact-admission and
recovery matrices without imposing one serial deadline on all independent
fixtures. The runner-manifest and phase-coverage controls require their union to
execute every original phase exactly once. This retains stateful transaction
stress without multiplying ten internal cycles by ten complete-suite wrappers.
When adding or moving a phase, update the independent ordered lists and
the expected unique phase count in `test_runtime_hardening_group_dispatch`
in `tests/test-runner-integration.sh`. Its fixture replaces each listed phase
with a recorder. A missing entry can run a real test in the inert fixture
before the dispatch check compares the two sequences.

For both components, rollback admission first proves that a direct probe
can write its marker. An invalid version directory name must prevent that
probe through the active link, explicit rollback and automatic recovery.
Require advice to check the active versions when explicit rollback fails
or automatic activation fails. A rejected candidate followed by a successful
fresh installation must report the fallback without asking for a retry.
Recovery with a missing active link also checks the report and both links
when the verified rollback target is already active.
The cache-identity fixture simulates boot changes in private manager copies.
Check both components across repeated activations, active-file replacement,
receipt refresh and a subsequent stable boot. Compare the entire directory
inventory before and after. Change the mode of the open root, component
and active version directories separately. Also simulate losing a previously
observed `previous` link during `readlink`. Each case must reach the injected
condition and leave both receipts and all versions unchanged. Check that
a link absent at the first lookup still allows normal operation.
Inject truncated mount IDs for obsolete yt-dlp executables and duplicate
IDs for obsolete Deno executables. Require all four injection markers,
an unchanged inventory and refreshed active receipts. On the following
boot, deny one yt-dlp unlink and a different yt-dlp directory removal.
Require both attempts, one warning, preservation of the refused entries
and normal Deno collection. A retry in the same boot must change nothing.
Only a later healthy boot may collect the remaining marked executable.
Keep the empty directory from the refused removal. A host without local
receipt support reports preservation-only coverage.

The cache-identity fixture fails only the second version probe of an active
binary. For each component it requires both probe markers, the injected
diagnostic, a local rollback, a release lookup for the other component
alone and an exact final engine receipt.
The same group exercises both checksum readers with a late read failure
and duplicate entries. A similar archive name with a different separator
must fail at Deno checksum selection while the valid yt-dlp update proceeds.
The update status alone cannot prove refusal. Check the injection log,
component diagnostics and activation links.
For fresh yt-dlp installations, close stderr or direct it to a full device.
Record the actual verifier status once and require the complete engine receipt
on success. With a wrong digest and the same full device require verification
failure, an empty receipt and no installation or active link.
For GnuPG commands that exit successfully, emit 262,145 bytes during key
import or a NUL during signature verification. Require status 1, an empty
receipt and no active yt-dlp link. Check that the oversized diagnostic is
truncated and that a rejected verification capture never repeats the
successful import message.
The bootstrap cleanup fixture reports a failure after removing the GnuPG
home, the yt-dlp workspace or the Deno workspace. It checks the exact
removal sequence, preserves any initial signature failure and requires
status 1 with an empty receipt. After activation, verify the current
links and require a cleanup diagnostic without declaring the newly
installed runtime invalid.
For each component, also fail the absence probe after it emits the real
staging result. Check the exact event order, cleanup diagnostic, status 1,
empty receipt, renamed executable and absence of a new active link. A Deno
failure must preserve the already activated yt-dlp version.
The recovery group replays both old and previous links named `-` or `v=`
with a real `v` sibling. It checks both links and the journal after replay.
Duplicate fields across spellings and invalid literal values must return 1
with the journal and links intact, even when current matches the new version.
An ordinary file occupying `previous` must block removal and preserve both
files. Replacing it with a dangling link must allow the same journal to finish.
Deterministic package-cleanup scenarios are already covered in the full suite
on each supported environment and have no separate stress repetition. The
required aggregate check covers all shards/runtime plus the other four complete
qualification workflows before merge. It preserves its existing required name.

## Network destination regression and opt-in CIFS qualification

Under umask 077, require 0644 for completed media on local POSIX fixtures,
including simulated shares. Require 0600 for private receipts and retained
recovery sources. Exercise both no-replace operations, a replaced final
name, an ineffective mode change and a denied change. The latter two must
keep the completed file and warn once with MEDIA_READ_ACCESS. A simulated
share cannot demonstrate access by another account on a real SMB server.

Run the selected checkout's scripts explicitly. Record its absolute path,
`download-video.sh --version` output and source identity; the installed command
may refer to a different release or tree even when its version string matches.
The network mock group uses entirely fictional URL/header/cookie sentinels and
checks both active download phases and cleanup. It runs the production
`media-local-safe` decision with CIFS (`0xff534d42`) or SMB2 (`0xfe534d42`)
filesystem types injected only for the opened destination inode. It simulates
permissive modes only on the selected destination, leaving the private local
workspace protected:

```bash
./tests/mock-integration.sh --group engine-network
./tests/private-aria2-plan-integration.sh
./tests/real-tools-integration.sh
./tests/real-tools-integration.sh --simulate-network
```

The helper suite separately exercises the actual `filesystem_type()` buffer
decoding through an injected `fstatfs`, local filesystem controls, SMB/CIFS/NFS/
FUSE/unknown types and syscall failure. No production override is used. Network
success cases require local processing during planning, aria2 and yt-dlp phases,
removal of that local workspace after completion, and exactly the final media
plus unchanged preexisting entries in the destination. An old staging directory
with a mode-`0755` marker must survive. Local audio/video success cases require
active staging removal; identity replacements and active directory/marker mode
changes must instead preserve ambiguous state with an explicit diagnostic.

Exercise the legacy staging report in an empty destination and with an old
directory. Inherit each combination of Bash failglob and nullglob. Require
the original options on return, an unchanged directory inode and a warning
only for the existing entry.

The network mocks require complete, regular, non-link path receipts. Each
planned transfer records cookies and the plan. A completed aria2 phase adds
cookies and its input, and native replay adds cookies and the replay plan.
Both receipts must be absent for the injected planning failure, which
precedes the observer. This case cannot establish the names of unobserved
paths. An injected aria2 failure leaves only the planning records. Verify
one workspace entry per observed phase. After success or an incomplete
transfer, that workspace must be gone. Check the recorded metadata and
its parent with `lstat`. A dangling link is a surviving entry. Retain the
separate recovery checks for remux and publication failures and the phase
and signal evidence for cancellation.

For network cancellation, the competing mock engine must return 75 with the
media reservation conflict line. Other temporary failures cannot qualify the
case. The original engine must still be running before signal delivery and
return the requested status. Neither the network supervisor nor the GUI
orphan fixture may replace an initial failure with a cleanup exception.

For GUI network cancellation the setsid double records the worker's single
result target in the private session. The confirmed cancellation dialog
must observe that target absent before GUI cleanup. Even a dangling link
fails the check. A missing observation or a failed directory traversal
cannot establish absence. The parent separately checks session removal.
This observation covers the dialog instant only. The CLI cases use their
own explicit result targets.

All five cases require the actual worker signal before cleanup can pass.
CLI HUP, INT and TERM must reach the blocking double unchanged. Both GUI
cases request TERM. Require the exact sequence of simulated filesystem,
plan and transfer observations. Direct HTTP uses aria2. Native HLS and DASH
must replay the protocol selected for the case from one unambiguous input.
Only the CLI competitor adds a second plan, in separate private storage.
Check complete metadata and workspace records and require all recorded
entries to be gone, including dangling links. These mocks observe the
specified phases on local storage. They do not qualify a real SMB mount.

The real-tool simulation serves tiny generated media over loopback and makes
only its disposable output directories permissive. It exercises real direct,
audio, HLS and DASH processing followed by destination copy. Native M4A/MP3
repetition and metadata changes must preserve hashes, inodes and
timestamps without new GET requests; a changed native input extension must be
refused before GET or postprocessing. Literal dollar/percent destinations cover
both native and direct transport with defined and undefined environment names.
The runtime directory also contains a literal environment reference. Keep
transfer metadata outside that directory, check the batch path before replacing
the extraction input and exercise the real cookie and plan paths.
The real-tool runner requires one complete LF-terminated result path, a
nonempty source codec for codec comparisons and an intact invocation log
when proving that HLS or DASH bypassed aria2. Simulated staging must report
one absolute workspace path, which must be gone when the engine returns.
Both local and simulated cases check for destination staging, path and
publication residues. The simulation does not reproduce
SMB caching, reconnects, Unix-extension behavior or kernel-blocked syscalls.
For negative media cases, require status 65, no published result entry,
the final media validation diagnostic and exactly one matching validation reason.
Truncation expects `tail-inconsistent`, a video without audio expects
`missing-audio`, and the cover and unextracted audio mutations expect
`unexpected-content-video`. An earlier refusal cannot qualify the case.
Helper fault injection covers unsupported hard links/rename, copy/write errors,
collisions, signals, identities and private-root selection; simulated failures
must not be reported as actual network failures.

The publication matrix injects EIO, ESTALE, ENOTCONN, EACCES, ENOSPC and
EOPNOTSUPP at read, write, fsync, rename, hard-link and confirmation boundaries.
It independently compares source and preexisting-file contents, inode and
timestamps, checks failure status and empty result output, and rejects private
exception sentinels in diagnostics. Server-applied rename/link errors preserve
the final name and local source. Require exactly one `TEMPORARY_PRESERVED`
warning for a remaining partial name, including a server-applied link.
A completed rename with a lost reply must not warn about a consumed name.
Fail both the residue lookup and warning delivery and preserve the original
stage, errno, status, files and empty result.
HUP/INT/TERM during synchronization, atomic
publication and confirmation cannot produce success. A signal received during
an unsupported rename must prevent the hard-link fallback. Check the attempted
rename, absent link call, signal-specific exit, empty receipt, unchanged source
and absence of new names in the destination. Directory replacement
before or after publication cannot redirect writes to the replacement.
After a real copy and publication in the simulated network fixture, insert a NUL
before the final LF, replace the LF with a NUL, append a line or report a different
existing name of equal byte length. Replacing the LF preserves the byte count but
makes Bash `read` fail after it discards the NUL. Require status 73, no success
record, local recovery and unchanged destination contents.
After a real hard link, deny removal of the temporary name. Require status 70,
an empty receipt, both names on the private inode and unchanged local media.
Check for one `TEMPORARY_PRESERVED` warning before `PUB_UNCERTAIN` if the
temporary name remains or its absence cannot be confirmed. Apply the same
warning rule when closing the copy fails after a successful hard link.
A lost rename reply followed by a close failure must produce no warning
if the temporary name is already gone.
Keep the original EACCES at `temporary-cleanup` even when reporting fails with ENOSPC.
Inject EINVAL, ENOTSUP, EIO and EDQUOT when the destination directory is
synchronized, separately from the fault matrix. The first two keep the
publication. The others must fail at `directory-sync` with the published name
and the local source intact. After synchronization returns, fail the close
of each publication directory separately. Check for `directory-close` with
status 70, an empty receipt, intact files and no temporary-copy warning.
An interruption alone during handler restoration keeps `directory-sync`.
The Bash network group separately checks ENOSPC, a server-applied rename with
lost acknowledgement, and TERM after rename through the complete engine,
including retained source, absent result record and stopped consumers.

The runner suite exercises the real qualification parser against local Unicode
paths and injected descriptor filesystem observations. Removing its CIFS check
must fail the same no-mutation/refusal oracle. These controlled positive CIFS
probes exercise classification only and never qualify a real mount.

After focused tests, follow [Validation discipline](AGENTS.md#validation-discipline).
This network qualification includes both runner profiles. For ordinary
changes, reuse overlapping checks under [the evidence rules](#codex-session-setup-and-task-routing).
Do not infer FAST scheduling or selection from FULL.

```bash
python3 -B scripts/check-push-version.py coherence
./tests/run-all.sh --doctor
./scripts/check-shell-format.sh
./tests/run-all.sh --fast --jobs 4
./tests/run-all.sh --full --jobs 4
./scripts/git-inspect.sh diff-check
```

Preconditions: host dependencies and a local loopback socket must be available.
A sandbox that remaps system ownership or blocks loopback is not a qualifying
runtime; use the authorized host test environment. A failing test must be
investigated before rerunning. The full profile runs Bash/Python syntax checks,
ShellCheck, formatting, integration and package-tree checks; no new checker is
required merely because the implementation is Python.

### Actual SMB/CIFS test: opt-in, not part of ordinary tests

Record the mount result separately for each tested tree. Use a disposable
share explicitly authorized by its owner, never a production destination.
`--network-destination` accepts one nonempty directory. A missing, empty
or repeated destination or a final symlink even with a trailing slash is
rejected with status 64. The directory requires an observed CIFS (`0xff534d42`) or SMB2
(`0xfe534d42`) filesystem. It pins the parent directory, checks the filesystem
before creating its unique child, and rechecks parent/child identities and
filesystem types before reporting success. Non-CIFS or unavailable observations
return 77 with `CIFS qualification: NOT EXECUTED`; mixed
`--simulate-network --network-destination` arguments return 64 before any share
write. Ordinary and simulated real-tool runs explicitly report real CIFS as
not executed. A successful real-share verdict covers only the exercised media
flows, not server outages, quotas or mount configurations left untested below.
Before starting the engine, flush and reopen each HLS preservation witness.
CIFS may refresh timestamps on the first read. Verify the created identity,
size and bytes and require two matching snapshots after that read. Compare
device, inode, size, mtime, ctime and digest against this same reference
after refusal and retry. Never refresh the reference after an engine attempt.
An operator may prepare a Fedora 45 mount with SMB Unix extensions disabled
and fixed `file_mode=0755,dir_mode=0755` (or an equivalent test configuration).
A media file must be writable while `chmod 600` leaves its visible mode
permissive. Mount credentials belong in an operator-managed private credentials
file, not shell arguments or the test log. Mounting is an operator prerequisite;
ordinary tests never require sudo or change fstab, SELinux or mount options.

Set the exact authorized test mount path, then run:

```bash
CIFS_TEST_DIR=/absolute/path/to/disposable-test-share
./tests/real-tools-integration.sh --network-destination "$CIFS_TEST_DIR"
```

Expected: direct video/audio and native HLS/DASH results pass FFprobe, each
result-file points inside the chosen test share, and no plan, cookie, batch,
manifest or browser database is written there. The harness creates and prints
one unique `yt-dlp-network-qualification.*` subdirectory and preserves it for
operator inspection. Inspect filenames/types without printing credentials;
remove only the individually verified test media, then `rmdir` their exact
empty directories. Never recursively remove a wildcard match.

Use the GUI from the same physical checkout for complete video, audio and the
YouTube profile. Automated tests never use actual Firefox cookies; a real
YouTube-session test is an explicit operator action. During transfer and final
copy, cancel once; then send HUP/INT/TERM in separate runs to that specific
process. Verify no success is displayed, no preexisting file changed, and
controlled cleanup follows confirmed termination. Preserve residues if a
server outage leaves a syscall blocked; cancellation is not guaranteed instant.
Test an already-existing final name and a concurrently created final name.
Test a read-only share and a deliberately quota-limited *test* share: expect
failure, no complete final name for a partial copy, and retained valid local
source after a failed/ambiguous publication. These outage/quota/mount behaviors
remain **NOT EXECUTED** unless recorded in a separate operator qualification.

For an authorized manual check, start the selected checkout's absolute
`src/download-video-gui.sh` and select the intended test destination normally.
No production-share mutation is performed by the development tests. Identify
the code using the checkout path, its actual development version and source
SHA-256. A successful simulated qualification does not close the real
CIFS qualification requirement.
