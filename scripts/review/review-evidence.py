# SPDX-License-Identifier: MIT
"""yt-dlp-aria2-downloader-gui: scripts/review/review-evidence.py.

Import-only helpers for private, already authenticated audit inputs. The host
owns source admission, session checks, expected selections and publication.
"""

import hashlib
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence

_EVENT = re.compile(
    r"Runner event: phase=(static|integration) task=([a-z0-9-]+) "
    r"event=(start|complete) monotonic_ms=([0-9]{1,19})(?: status=([0-9]+))?"
)
_NAME = re.compile(r"[A-Za-z0-9_.-]+")
# New collector kinds stay open until their names have a reviewed meaning.
_NAMED_KINDS = frozenset({
    "ClassDef", "FunctionDef", "AsyncFunctionDef", "FuncDecl",
    "Function", "Method", "TraitMethod", "ForeignFunction", "Trait", "Impl", "Module", "MacroDefinition",
})


def site_partition(expected: Sequence[str], groups: Mapping[str, Sequence[str]],
                   pending: Sequence[str]) -> dict[str, str | None]:
    """Invert an exact partition of selected sites. A proof ID is a link, never a verdict."""
    def checked(ids: Sequence[str]) -> Sequence[str]:
        if not isinstance(ids, (tuple, list)) or not all(isinstance(s, str) and s.strip() for s in ids):
            raise ValueError("invalid site list")
        return ids

    selected = set(checked(expected))
    if not selected or len(selected) != len(expected):
        raise ValueError("empty or duplicate selection")
    links: dict[str, str | None] = {}
    for proof, sites in groups.items():
        if not isinstance(proof, str) or not proof.strip() or not checked(sites):
            raise ValueError("invalid proof group")
        for site in sites:
            if site in links:
                raise ValueError("repeated site")
            links[site] = proof
    for site in checked(pending):
        if site in links:
            raise ValueError("repeated site")
        links[site] = None
    if links.keys() != selected:
        raise ValueError("site selection mismatch")
    return links


def _owner_sites(sources: Iterable[tuple[str, str, Mapping]], direct: Sequence[str],
                 embedded: Sequence[str]) -> dict:
    """Partition verified syntax by source and lexical owner, including top-level calls."""
    remaining = {"direct": set(direct), "embedded": set(embedded)}
    grouped = {}
    seen = set()
    for scope, source, records in sources:
        if (scope not in remaining or not isinstance(source, str) or not source.strip()
                or source in seen):
            raise ValueError("invalid or duplicate progress source")
        seen.add(source)
        grouped[scope, source, None] = []
        for declaration in records["declarations"]:
            owner = declaration["id"]
            if not isinstance(owner, str) or not owner.strip() or (scope, source, owner) in grouped:
                raise ValueError("invalid or duplicate progress owner")
            grouped[scope, source, owner] = []
        for call in records["sites"]:
            key = scope, source, call["owner"]
            if key not in grouped:
                raise ValueError("unknown progress owner")
            site = source + "@" + ":".join(map(str, call["span"]))
            if site not in remaining[scope]:
                raise ValueError("unexpected or repeated owner site")
            remaining[scope].remove(site)
            grouped[key].append(site)
    if any(remaining.values()):
        raise ValueError("incomplete owner selection")
    return grouped


def site_progress(*, commit: str, tree: str, direct: Sequence[str], embedded: Sequence[str],
                  rows: Iterable[Mapping], sources: Iterable[tuple[str, str, Mapping]] | None = None) -> dict:
    """Report scoped review of distinct calls, never infer contract closure or execution."""
    if not all(isinstance(s, str) and re.fullmatch(r"[a-f0-9]{40}", s) for s in (commit, tree)):
        raise ValueError("invalid candidate")
    statuses = {"local review": "reviewed", "output scope limited": "limited",
                "historical continuity pending": "continuity", "open": "open",
                "not reconciled": "unreconciled"}
    groups = defaultdict(list)
    priorities = set()
    for row in rows:
        if not isinstance(row, Mapping) or (row.get("commit"), row.get("tree")) != (commit, tree):
            raise ValueError("candidate mismatch")
        site, decision = row.get("id"), row.get("decision")
        if not isinstance(site, str) or not site.strip() or not isinstance(decision, str):
            raise ValueError("invalid site decision")
        if decision == "priority":
            priorities.add(site)
            decision = "open"
        if decision not in statuses:
            raise ValueError("unknown site decision")
        if statuses[decision] in ("reviewed", "limited", "continuity") and not all(
                isinstance(row.get(k), str) and row[k].strip() for k in ("reference", "reference_id")):
            raise ValueError("missing evidence link")
        groups[statuses[decision]].append(site)

    if not all(isinstance(ids, (list, tuple)) for ids in (direct, embedded)):
        raise ValueError("invalid selection")
    selected = [*direct, *embedded]
    links = site_partition(selected, groups, [])

    def counts(ids: Sequence[str]) -> dict:
        tally = Counter(links[site] for site in ids)
        return {**{name: tally[name] for name in statuses.values()},
                "total": len(ids), "priority": sum(site in priorities for site in ids),
                "remaining_local": None if tally["unreconciled"] else len(ids) - tally["reviewed"]}

    result: dict = {"schema": 1, "commit": commit, "tree": tree, "direct": counts(direct),
                    "embedded": counts(embedded), "all": counts(selected)}
    if sources is not None:
        grouped = _owner_sites(sources, direct, embedded)
        result["owners"] = [
            {"scope": scope, "source": source, "owner": owner, **counts(ids)}
            for (scope, source, owner), ids in grouped.items()
        ]
    return result


def plan_checks(durations_ms: Mapping[str, int], workers: int) -> tuple[list[str], int, int]:
    """Advise on independent local checks. Return order, original and proposed estimates in ms."""
    if type(workers) is not int or not 1 <= workers <= 4 or not durations_ms:
        raise ValueError("invalid worker count or empty plan")
    for name, duration in durations_ms.items():
        if not isinstance(name, str) or not name.strip() or type(duration) is not int or duration <= 0:
            raise ValueError("invalid timing")

    def estimate(order: list[str]) -> int:
        loads = [0] * workers
        for name in order:
            slot = min(range(workers), key=loads.__getitem__)
            loads[slot] += durations_ms[name]
        return max(loads)

    original = list(durations_ms)
    longest_first = sorted(original, key=durations_ms.__getitem__, reverse=True)
    baseline = estimate(original)
    proposed = estimate(longest_first)
    if proposed < baseline:
        return longest_first, baseline, proposed
    return original, baseline, baseline


def _event(line: str, started: dict, expected: Mapping[str, str]) -> None:
    match = _EVENT.fullmatch(line)
    if not match:
        raise ValueError("malformed runner event")
    phase, task, action, stamp, status = match.groups()
    if expected.get(task) != phase:
        raise ValueError("unexpected task or phase")
    if action == "start":
        if task in started or status is not None:
            raise ValueError("invalid task start")
        started[task] = {"phase": phase, "task": task, "start": int(stamp)}
        return
    entry = started.get(task)
    if not entry or "end" in entry or status != "0" or int(stamp) < entry["start"]:
        raise ValueError("invalid task completion")
    entry.update(end=int(stamp), status=0)


def _finish_group(line: str, pending: list[str], observed: dict[str, list[str]]) -> None:
    group = line.removeprefix("Mock integration group passed: ").removesuffix(".")
    if (not line.endswith(".") or not _NAME.fullmatch(group) or group in observed
            or not pending or len(pending) != len(set(pending))):
        raise ValueError("invalid mock group")
    observed[group] = pending


def _outcomes(lines: Iterable[str], tasks: Mapping[str, str],
              groups: Mapping[str, Sequence[str]]) -> tuple[list, list]:
    """The runner interleaves events but replays each completed group's log in order."""
    started: dict[str, dict] = {}
    observed: dict[str, list[str]] = {}
    pending: list[str] = []
    for line in lines:
        if line.startswith("Runner event:"):
            # The runner collects every worker before replaying any mock log.
            if pending or observed:
                raise ValueError("runner event after mock replay")
            _event(line, started, tasks)
        elif line.startswith("Mock scenario:"):
            label = line.removeprefix("Mock scenario: ")
            if not _NAME.fullmatch(label):
                raise ValueError("invalid mock label")
            pending.append(label)
        elif line.startswith("Mock integration group passed:"):
            _finish_group(line, pending, observed)
            pending = []
    if (not started or started.keys() != tasks.keys()
            or any("end" not in e for e in started.values())):
        raise ValueError("incomplete runner tasks")
    expected = {task[5:] for task, phase in tasks.items()
                if phase == "integration" and task.startswith("mock-")}
    if (pending or not observed or observed.keys() != groups.keys() or observed.keys() != expected
            or any(isinstance(groups[g], str) or names != list(groups[g])
                   for g, names in observed.items())):
        raise ValueError("mock selection mismatch")
    rows = [(g, i, name) for g, names in observed.items() for i, name in enumerate(names)]
    return list(started.values()), rows


def _validate_receipts(validate: Callable, actual: tuple,
                       controls: Iterable[tuple[str, str, tuple]]) -> list[str]:
    """Exercise the same validator on the genuine inputs and each explicit mutation."""
    if validate(*actual) is not None:
        raise ValueError("expected a raising validator")
    refused: list[str] = []
    seen = {actual}
    for label, reason, changed in controls:
        if (not label or not reason or label in refused
                or len(changed) != len(actual) or changed in seen):
            raise ValueError("invalid negative control")
        seen.add(changed)
        try:
            validate(*changed)
        except ValueError as exc:
            if exc.args != (reason,):
                raise
            refused.append(label)
        else:
            raise ValueError("negative control accepted")
    if not refused:
        raise ValueError("no negative controls")
    return refused


def full_report(*, commit: str, tree: str, lines: Iterable[str], tasks: Mapping[str, str],
                groups: Mapping[str, Sequence[str]], validate: Callable, actual: tuple,
                controls: Iterable[tuple[str, str, tuple]]) -> dict:
    """Combine the four views in memory. Return nothing usable on any failure."""
    if not all(re.fullmatch("[0-9a-f]{40}", value) for value in (commit, tree)):
        raise ValueError("invalid source identity")
    events, rows = _outcomes(lines, tasks, groups)
    refused = _validate_receipts(validate, actual, controls)
    return {
        "commit": commit, "tree": tree, "events": events, "tasks": len(events),
        "groups": [{"group": g, "index": i, "label": name, "commit": commit}
                   for g, i, name in rows],
        "mock_runs": len(rows), "mock_labels": len({name for _, _, name in rows}),
        "first_to_last_ms": max(e["end"] for e in events) - min(e["start"] for e in events),
        "negative": refused,
    }


def _slice(lines: list[bytes], span: list[int]) -> bytes:
    """Bash spans use LF lines and byte columns, including a literal CR in a word."""
    first, start, last, stop = span
    if not (1 <= first <= last <= len(lines) and 0 <= start <= len(lines[first - 1])
            and 0 <= stop <= len(lines[last - 1]) and (first, start) < (last, stop)):
        raise ValueError("invalid Bash span")
    if first == last:
        return lines[first - 1][start:stop]
    return b"\n".join([lines[first - 1][start:], *lines[first:last - 1], lines[last - 1][:stop]])


def _guard_text(lines: list[bytes], location: list[int] | None,
                guards: dict[tuple[int, ...], bytes]) -> bytes | None:
    if not location:
        return None
    bounds = tuple(location)
    if bounds not in guards:
        guards[bounds] = _slice(lines, location)
    return guards[bounds]


def _named_children(items: list) -> dict:
    """Index a verified parent-first list. Repeated siblings are ambiguous."""
    children = {}
    seen = set()
    for pos, item in enumerate(items):
        parent = item["parent"]
        if item["id"] in seen or (parent is not None and parent not in seen):
            raise ValueError("invalid declaration owner or identity")
        seen.add(item["id"])
        if item["kind"] in _NAMED_KINDS:
            key = parent, item["kind"], item["name"]
            children[key] = None if key in children else pos
    return children


def declaration_pairs(before: dict, after: dict, path: str) -> dict:
    """Locate unique names under paired lexical owners in two verified scans."""
    old, new = before[path], after[path]
    left = old["records"]["declarations"]
    right = new["records"]["declarations"]
    unmatched = set(range(len(right)))
    pending = []
    pairs = []
    if old["language"] != new["language"] or old["collector_sha256"] != new["collector_sha256"]:
        return {"pairs": [], "open_before": list(range(len(left))), "open_after": sorted(unmatched)}
    if old["source_sha256"] == new["source_sha256"] and old["records_sha256"] != new["records_sha256"]:
        raise ValueError("conflicting scans for identical inputs")
    previous = _named_children(left)
    current = _named_children(right)
    owners: dict[str, str] = {}
    for pos, item in enumerate(left):
        parent, kind, name = item["parent"], item["kind"], item["name"]
        if previous.get((parent, kind, name)) != pos or (parent is not None and parent not in owners):
            pending.append(pos)
            continue
        mapped = owners[parent] if parent is not None else None
        successor = current.get((mapped, kind, name))
        if successor is None:
            pending.append(pos)
            continue
        pairs.append([pos, successor])
        owners[item["id"]] = right[successor]["id"]
        unmatched.remove(successor)
    return {"pairs": pairs, "open_before": pending, "open_after": sorted(unmatched)}


def _keys(row: dict, raw: bytes) -> dict:
    """Only unambiguous lexical owners and complete local guards can be paired."""
    if hashlib.sha256(raw).hexdigest() != row["source_sha256"]:
        raise ValueError("Bash source mismatch")
    lines = raw.split(b"\n")
    records = row["records"]
    owners = {item["id"]: item for item in records["declarations"]}
    names = Counter(item["name"] for item in owners.values())
    result = defaultdict(list)
    guards: dict[tuple[int, ...], bytes] = {}
    for ordinal, site in enumerate(records["sites"]):
        owner = owners.get(site["owner"])
        if (site["owner"] is not None
                and (not owner or owner["parent"] or names[owner["name"]] != 1)):
            continue
        if "flow" not in site:
            continue
        guard, location, flags = site["flow"]
        if "operator-only" in flags or "nested" in flags:
            continue
        operands = tuple(_slice(lines, op["span"]) for op in site["operands"])
        condition = _guard_text(lines, location, guards)
        key = (owner["name"] if owner else None, _slice(lines, site["span"]),
               operands, guard, condition, tuple(flags))
        result[key].append(ordinal)
    return result


def _pair_sites(old: dict, new: dict, read: Callable, path: str) -> dict:
    """Release both source buffers and the lookup tables before the next pair."""
    left = set(range(len(old["records"]["sites"])))
    right = set(range(len(new["records"]["sites"])))
    pairs = []
    if old["collector_sha256"] == new["collector_sha256"]:
        before = _keys(old, read("before", path))
        after = _keys(new, read("after", path))
        for key, positions in before.items():
            matches = after.get(key, [])
            if len(positions) == len(matches) == 1:
                a, b = positions[0], matches[0]
                pairs.append([a, b])
                left.remove(a)
                right.remove(b)
    return {"pairs": pairs, "open_before": sorted(left), "open_after": sorted(right)}


def bash_pairs(before: dict, after: dict, read: Callable[[str, str], bytes]) -> dict:
    """Supplement a verified scan delta. No semantic credit, including for paired sites."""
    result = {}
    for path in sorted(before.keys() & after.keys()):
        old, new = before[path], after[path]
        if old["language"] != "bash" or new["language"] != "bash":
            continue
        if (old["source_sha256"] == new["source_sha256"]
                and old["collector_sha256"] == new["collector_sha256"]):
            if old["records_sha256"] != new["records_sha256"]:
                raise ValueError("conflicting scans for identical inputs")
            continue
        result[path] = _pair_sites(old, new, read, path)
    return result


if __name__ == "__main__":
    print("Import this library from the trusted evidence verifier.", file=sys.stderr)
    sys.exit(64)
