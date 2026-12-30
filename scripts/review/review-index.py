# SPDX-License-Identifier: MIT
"""yt-dlp-aria2-downloader-gui: scripts/review/review-index.py.

Compare, index and locate private review records without changing the scan collector.
Only the reviewed sibling driver supplies syntax and receipt validation.
"""

import argparse
from collections.abc import Callable
from contextlib import closing
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import sys
import tokenize
from typing import NamedTuple
import unicodedata


class ContractReader(NamedTuple):
    """Only these interfaces are shared with the separately fingerprinted collector."""

    RegisterError: type[ValueError]
    SECTIONS: tuple[str, ...]
    baseline_records: Callable[[Path, str], dict]
    check_paths: Callable[[list[str]], None]
    digest_bytes: Callable[[bytes], str]
    distinct_keys: Callable[[list[tuple]], dict]
    emit_report: Callable[[dict | bytes], None]
    finite_number: Callable[[str], float]
    impact_summary: Callable[[dict, set, set], dict]
    import_candidates: Callable[[str, list], set]
    read_regular: Callable[[Path, int], bytes]
    report_error: Callable[[Exception], int]
    source_language: Callable[[str], str | None]


def load_sibling(filename):
    """Load the adjacent trusted source bytes, independently of the inspected directory."""
    path = Path(__file__).resolve().with_name(filename)
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("invalid review driver")
        code = stream.read(1024 * 1024 + 1)
    if len(code) > 1024 * 1024:
        raise ValueError("oversized review driver")
    # Execute only the reviewed sibling bytes that contribute to the receipt.
    # Import lookup or a bytecode cache could otherwise select different code.
    namespace: dict = {"__name__": path.stem.replace("-", "_"), "__file__": str(path)}
    exec(compile(code, str(path), "exec"), namespace)
    return namespace, hashlib.sha256(code).hexdigest()


def load_driver():
    """Expose only the reviewed collector interface."""
    namespace, digest = load_sibling("review-contracts.py")
    if not all(name in namespace for name in ContractReader._fields):
        raise ValueError("incomplete review driver")
    api = ContractReader(**{key: namespace[key] for key in ContractReader._fields})
    return api, digest


try:
    contracts, DRIVER_DIGEST = load_driver()
except (OSError, ValueError, SyntaxError):
    sys.exit("Error: cannot load the reviewed contract driver.")


def source_bytes(root, name):
    """Read one bounded input below a stable physical checkout or snapshot root."""
    path = root / name
    if not path.is_relative_to(root) or path.resolve() != path:
        raise contracts.RegisterError("expected a regular source inside the checkout")
    return contracts.read_regular(path, 16 * 1024 * 1024)


def current_source(name, expected):
    """Match the opened source to the reviewed bytes before using its offsets."""
    source = source_bytes(Path.cwd(), name)
    if contracts.digest_bytes(source) != expected:
        raise contracts.RegisterError("stale index source")
    return source


def index_labels(language, lines, site):
    """Use byte offsets. A name match is only a possible incoming call."""
    start, left, end, right = site["callee"]
    if end > len(lines) or left > len(lines[start - 1]) or right > len(lines[end - 1]):
        raise contracts.RegisterError("callee outside indexed source")
    if language == "bash":
        word = site["command"]
        if word["kind"] == "literal" and isinstance(word["literal"], str) and word["literal"]:
            return {word["literal"]}
        return {"@indirect"}
    # Keep method suffixes across physical lines. A computed receiver still
    # needs manual dispatch review. Bound the text extracted from nested calls.
    if end - start > 12:
        return {"@indirect"}
    pieces = lines[start - 1:end]
    pieces[-1] = pieces[-1][:right]
    pieces[0] = pieces[0][left:]
    if sum(map(len, pieces)) > 512:
        return {"@indirect"}
    return qualified_labels(language, b"\n".join(pieces).decode("utf-8"))


def rust_generic_name(spelling):
    """Find the name before the final Rust type arguments, even on a generic receiver."""
    path = spelling.rstrip()
    # A comment can even separate :: from < and hide a second list.
    if not path.endswith(">") or "/" in path:
        return None
    # A single explicit argument list needs no parsing of its contents.
    # With several, literals or const expressions may contain unpaired
    # angles. Do not mistake a nested type for the callable in that case.
    parts = re.split(r"::\s*<", path, maxsplit=2)
    if len(parts) == 2:
        name = parts[0].rsplit("::", 1)[-1].strip()
        return name if name.isidentifier() else None
    if len(parts) != 3 or any(char in path for char in "{}'\""):
        return None
    depth = 0
    for pos in reversed(range(len(path))):
        char = path[pos]
        if char == ">" and not (pos and path[pos - 1] == "-"):
            depth += 1
        elif char == "<":
            depth -= 1
            if depth == 0:
                prefix, separator, gap = path[:pos].rpartition("::")
                name = prefix.rsplit("::", 1)[-1].strip()
                return name if separator and not gap.strip() and name.isidentifier() else None
    return None


def qualified_labels(language, spelling):
    """Keep the original expression and any candidate method name together."""
    separator = "." if language == "python" else "::"
    parts = [part.strip() for part in spelling.split(separator)]
    labels = {spelling}
    if parts[-1].isidentifier():
        labels.add(parts[-1])
        # Python normalizes each identifier, including attributes. Keep
        # source spellings and never normalize a computed receiver as code.
        if language == "python" and not spelling.isascii():
            labels.add(unicodedata.normalize("NFKC", parts[-1]))
            if all(part.isidentifier() for part in parts):
                labels.add(".".join(unicodedata.normalize("NFKC", part) for part in parts))
    elif language == "rust":
        # A terminal turbofish belongs to the function, whereas in
        # Vec::<T>::new the callable is the final path segment.
        name = rust_generic_name(spelling)
        if name:
            labels.add(name)
    if not all(part.isidentifier() for part in parts):
        labels.add("@indirect")
    return labels


def syntax_references(row, lines):
    """Point to every lexical record by section and zero-based ordinal."""
    records = row["records"]
    owners = {item["id"]: item["name"] for item in records["declarations"]}
    # Older Python scans carry ownership on the call but not its dynamic
    # boundary. Only an exact, unique call span can supply that missing link.
    calls = {}
    if row["language"] == "python":
        for site in records["sites"]:
            key = tuple(site["span"])
            calls[key] = site["owner"] if key not in calls else None
    for section in contracts.SECTIONS:
        for ordinal, item in enumerate(records[section]):
            if section == "declarations":
                labels = {"declaration": {item["name"], item["id"]}}
            else:
                owner = item.get("owner")
                if section == "boundaries" and "owner" not in item:
                    owner = calls.get(tuple(item["span"]))
                labels = {"owned": {owner, owners[owner]} if owner else {"@unowned"}}
                if section == "sites":
                    labels["possible_target"] = index_labels(row["language"], lines, item)
            yield section, ordinal, item["span"][0], labels


def index_notes(args):
    """Bind the exact ordered set of private ledgers on both build and lookup."""
    if len(args.notes) > 32:
        raise contracts.RegisterError("too many note files")
    seen = set()
    for path, digest in args.notes:
        if digest in seen or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise contracts.RegisterError("invalid or duplicate note digest")
        seen.add(digest)
        data = contracts.read_regular(Path(path), 32 * 1024 * 1024)
        if not data or contracts.digest_bytes(data) != digest:
            raise contracts.RegisterError("note digest mismatch")
        yield data


def note_labels(item, identifier):
    """Preserve note IDs even when the owner or target is still unknown."""
    labels = {identifier}
    for key in ("name", "owner", "target"):
        label = item.get(key)
        if label is not None:
            if not isinstance(label, str) or not label.strip():
                raise contracts.RegisterError("invalid note label")
            labels.add(label)
    return {"note": labels}


def note_items(data, identity, seen):
    """Admit note identity once for indexing and for comparison of frozen scans."""
    for ordinal, line in enumerate(data.removesuffix(b"\n").split(b"\n")):
        item = json.loads(line.decode("utf-8"), object_pairs_hook=contracts.distinct_keys,
                          parse_constant=contracts.finite_number,
                          parse_float=contracts.finite_number)
        if not isinstance(item, dict):
            raise contracts.RegisterError("invalid note record")
        path, identifier, number = (item.get(key) for key in ("file", "id", "line"))
        if (not isinstance(path, str) or path not in identity["files"]
                or item.get("sha256") != identity["files"][path]
                or any(item.get(key) != identity[key] for key in ("commit", "tree"))):
            raise contracts.RegisterError("note source identity mismatch")
        if not isinstance(number, int) or isinstance(number, bool) or number < 1:
            raise contracts.RegisterError("invalid note source line")
        if not isinstance(identifier, str) or not identifier.strip() or identifier in seen:
            raise contracts.RegisterError("invalid or duplicate note identity")
        seen.add(identifier)
        yield ordinal, item, note_labels(item, identifier)


def note_references(data, identity, seen, lengths):
    """Check line bounds against the same source bytes used for indexing."""
    for ordinal, item, labels in note_items(data, identity, seen):
        path, number = item["file"], item["line"]
        if number > lengths[path]:
            raise contracts.RegisterError("invalid note source line")
        yield path, ordinal, number, labels


def index_identity(args):
    """Keep the supplied Git labels separate from the verified source digests."""
    if not all(re.fullmatch(r"[a-f0-9]{40}", value) for value in (args.commit, args.tree)):
        raise contracts.RegisterError("invalid index Git identity")
    reader = contracts.read_regular(Path(__file__), 1024 * 1024)
    return {"schema": 1, "commit": args.commit, "tree": args.tree,
            "baseline_sha256": args.baseline_sha256,
            "notes": [digest for _, digest in args.notes],
            "driver_sha256": DRIVER_DIGEST,
            "reader_sha256": contracts.digest_bytes(reader)}


def source_lines(source, language):
    """Match the coordinate system of the original parser."""
    if language != "python":
        return source.split(b"\n")
    encoding, _ = tokenize.detect_encoding(io.BytesIO(source).readline)
    try:
        decoded = source.decode(encoding)
    except LookupError as error:
        raise contracts.RegisterError("unsupported Python source encoding") from error
    return re.split(rb"\r\n?|\n", decoded.encode("utf-8"))


def index_records(files, identity, args):
    """Share a single source read across spelling lookup and note bounds checks."""
    lengths = {}
    for name in sorted(files):
        row = files[name]
        source = current_source(name, row["source_sha256"])
        lines = source_lines(source, row["language"])
        lengths[name] = len(lines) - int(not lines[-1])
        for record in syntax_references(row, lines):
            yield name, *record
    seen = set()
    for position, data in enumerate(index_notes(args)):
        for name, ordinal, number, labels in note_references(data, identity, seen, lengths):
            yield name, f"notes:{position}", ordinal, number, labels


def bash_group(row, section, ordinal):
    """Return one lexical worklist key per Bash site, including older receipts."""
    if section != "sites" or row["language"] != "bash":
        return None
    site = row["records"]["sites"][ordinal]
    scope = "module" if site["owner"] is None else "function"
    if "flow" not in site:
        return "bash:" + scope + ":unknown"
    guard, _, flags = site["flow"]
    return ":".join(("bash", scope, guard, *flags))


def build_index(args):
    """Construct a disposable SQLite image in memory before publishing any bytes."""
    identity = index_identity(args)
    files = contracts.baseline_records(args.baseline, args.baseline_sha256)
    identity["files"] = {name: row["source_sha256"] for name, row in files.items()}
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE context(value TEXT NOT NULL)")
        db.execute("INSERT INTO context VALUES (?)", (json.dumps(identity),))
        db.execute("CREATE TABLE refs(file INTEGER, section TEXT, ordinal INTEGER, "
                   "line INTEGER, flow TEXT)")
        db.execute("CREATE TABLE labels(label TEXT, ref INTEGER, role TEXT, "
                   "PRIMARY KEY(label,ref,role)) WITHOUT ROWID")
        targets = {}
        positions = {path: position for position, path in enumerate(sorted(files))}
        for name, section, ordinal, line, labels in index_records(files, identity, args):
            flow = bash_group(files[name], section, ordinal)
            cursor = db.execute("INSERT INTO refs VALUES (?,?,?,?,?)",
                                (positions[name], section, ordinal, line, flow))
            db.executemany("INSERT INTO labels VALUES (?,?,?)", (
                (key, cursor.lastrowid, role)
                for role, keys in labels.items() for key in sorted(keys)
            ))
            if section == "sites":
                targets[cursor.lastrowid] = labels.get("possible_target")
        db.execute("CREATE INDEX refs_by_file ON refs(file)")
        verify_site_lookups(db, files, targets)
        db.commit()
        image = db.serialize()
        if len(image) > 128 * 1024 * 1024:
            raise contracts.RegisterError("index image too large")
        return image


def lookup_groups(db, paths, names, *, bash_groups=False):
    """One reference can have several roles, including in recursive calls."""
    matches = {label: {} for label in names}
    references = {}
    for label, groups in matches.items():
        if label in paths:
            for ref, *record in db.execute(
                    "SELECT rowid,file,section,ordinal,line FROM refs WHERE file=? ORDER BY rowid",
                    (paths.index(label),)):
                references[ref] = record
                groups.setdefault("file", []).append(ref)
        for ref, role, flow, *record in db.execute(
                "SELECT ref,role,flow,file,section,ordinal,line FROM labels "
                "JOIN refs ON refs.rowid=labels.ref WHERE label=? ORDER BY ref", (label,)):
            references[ref] = record
            groups.setdefault(role, []).append(ref)
            if bash_groups and role == "possible_target" and flow is not None:
                groups.setdefault(flow, []).append(ref)
    return matches, references


def file_sites(db, paths, position, row):
    """Check actual file lookups against raw scan ordinals, including same-line calls."""
    name = paths[position]
    matches, refs = lookup_groups(db, paths, [name])
    numbers = [key for key in matches[name].get("file", []) if refs[key][1] == "sites"]
    sites = row["records"]["sites"]
    if len(numbers) != len(sites):
        raise contracts.RegisterError("incomplete file site lookup")
    for ordinal, (key, site) in enumerate(zip(numbers, sites, strict=True)):
        if refs[key] != [position, "sites", ordinal, site["span"][0]]:
            raise contracts.RegisterError("misdirected file site lookup")
        yield key, site, refs[key]


def site_queries(db, paths, files, targets):
    """Derive lexical owners from scan records and retain emitted target hints."""
    queries = {}
    for position, name in enumerate(paths):
        row = files[name]
        owners = {item["id"]: item["name"] for item in row["records"]["declarations"]}
        for key, site, record in file_sites(db, paths, position, row):
            if not targets.get(key):
                raise contracts.RegisterError("site without target hint")
            owner = site["owner"]
            for label in ({owner, owners[owner]} if owner else {"@unowned"}):
                queries.setdefault(label, {}).setdefault("owned", []).append((key, record))
            for label in targets[key]:
                roles = queries.setdefault(label, {})
                roles.setdefault("possible_target", []).append((key, record))
    return queries


def verify_site_lookups(db, files, targets):
    """Round-trip every site by file, owner and emitted target hints before export."""
    paths = sorted(files)
    queries = site_queries(db, paths, files, targets)
    # Bound transient lookup results even for very large selections.
    labels = list(queries)
    for start in range(0, len(labels), 256):
        batch = labels[start:start + 256]
        matches, refs = lookup_groups(db, paths, batch)
        for label in batch:
            for role in ("owned", "possible_target"):
                actual = [(key, refs[key]) for key in matches[label].get(role, [])
                          if refs[key][1] == "sites"]
                if actual != queries[label].get(role, []):
                    raise contracts.RegisterError("inconsistent site label lookup")


def lookup_index(args):
    """Return pointers into one frozen selection, without reading any SQL sidecars."""
    if (not 1 <= len(args.names) <= 256 or len(set(args.names)) != len(args.names)
            or "" in args.names):
        raise contracts.RegisterError("select between one and 256 distinct nonempty labels")
    expected = index_identity(args)
    image = contracts.read_regular(args.index, 128 * 1024 * 1024)
    if contracts.digest_bytes(image) != args.sha256:
        raise contracts.RegisterError("index digest mismatch")
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(image)
        db.execute("PRAGMA trusted_schema = OFF")
        db.execute("PRAGMA query_only = ON")
        (raw,), = db.execute("SELECT value FROM context LIMIT 2")
        identity = json.loads(raw, object_pairs_hook=contracts.distinct_keys)
        if (not isinstance(identity, dict) or not isinstance(identity.get("files"), dict)
                or any(identity.get(key) != value for key, value in expected.items())):
            raise contracts.RegisterError("index context mismatch")
        contracts.check_paths(list(identity["files"]))
        for name, digest in identity["files"].items():
            current_source(name, digest)
        for _ in index_notes(args):
            pass
        paths = sorted(identity["files"])
        matches, references = lookup_groups(db, paths, args.names, bash_groups=args.bash_groups)
        return {"evidence": "lookup-only", "index_sha256": args.sha256,
                "context": identity, "paths": paths, "matches": matches, "references": references}


def ordinal_runs(positions):
    """Compress sorted unique ordinals into zero-based half-open intervals."""
    intervals = []
    for pos in positions:
        if intervals and intervals[-1][1] == pos:
            intervals[-1][1] += 1
        else:
            intervals.append([pos, pos + 1])
    return intervals


def unmatched_ordinals(before, after):
    """Pair equal records from the right, preserving JSON types and duplicate counts."""
    # Keep duplicate occurrences distinct, including identical source spans.
    previous = {}
    for pos, entry in enumerate(before):
        key = json.dumps(entry, sort_keys=True, separators=(",", ":"), allow_nan=False)
        previous.setdefault(key, []).append(pos)
    # Match equal occurrences from the end of both lists. A backward scan
    # must encounter decreasing old ordinals even across insertions.
    previous_pos = len(before)
    reordered = False
    added = []
    for pos in reversed(range(len(after))):
        key = json.dumps(after[pos], sort_keys=True, separators=(",", ":"), allow_nan=False)
        positions = previous.get(key)
        if positions:
            matched = positions.pop()
            if matched > previous_pos:
                reordered = True
            previous_pos = matched
        else:
            added.append(pos)
    removed = sorted(i for positions in previous.values() for i in positions)
    added.reverse()
    return removed, added, reordered


def record_delta(before, after):
    """Encode an empty or one-sided section without serializing individual records."""
    if not before and not after:
        return {}
    if not before or not after:
        return {"before": [[0, len(before)]] if before else [],
                "after": [[0, len(after)]] if after else []}
    removed, added, reordered = unmatched_ordinals(before, after)
    result = {}
    if added or removed:
        result.update(before=ordinal_runs(removed), after=ordinal_runs(added))
    if reordered:
        result["order_changed"] = True
    return result


def changed_sections(before, after):
    """Keep record order changes visible even when the multisets are identical."""
    result = {}
    for section in (*contracts.SECTIONS, "imports"):
        previous = before.get("records", {}).get(section, [])
        current = after.get("records", {}).get(section, [])
        change = record_delta(previous, current)
        if change:
            result[section] = change
    return result


def check_dependency(item, lines, explicit, digests):
    """Refuse ambiguity or stale digests, including references outside the selection."""
    key = (item["file"], item.get("unit"))
    if not isinstance(key[1], str) or lines.get(key) != item["line"] or key in explicit:
        raise contracts.RegisterError("invalid or duplicate dependency unit")
    deps = item.get("dependencies")
    if not isinstance(deps, dict) or any(
            name not in digests or digests[name] != digest for name, digest in deps.items()):
        raise contracts.RegisterError("invalid dependency source identity")
    explicit[key] = set(deps)


def dependency_notes(args, before):
    """Match each explicit dependency map to one declaration in the older receipt."""
    if not args.notes and args.base_commit is None and args.base_tree is None:
        return {}
    if not args.notes or not all(re.fullmatch(r"[a-f0-9]{40}", value or "")
                                 for value in (args.base_commit, args.base_tree)):
        raise contracts.RegisterError("expected dependency notes and both base Git identities")
    digests = {name: row["source_sha256"] for name, row in before.items()}
    identity = {"files": digests, "commit": args.base_commit, "tree": args.base_tree}
    lines = {(name, item["id"]): item["span"][0] for name, row in before.items()
             for item in row["records"]["declarations"]}
    seen = set()
    explicit = {}
    for data in index_notes(args):
        for _, item, _ in note_items(data, identity, seen):
            check_dependency(item, lines, explicit, digests)
    return explicit


def affected_sources(after, changed, explicit):
    """Propagate mixed import and declared edges once, including cycles and removals."""
    static, declared = {}, {}
    candidates = after.keys() | changed.keys()
    for path, row in after.items():
        for dep in contracts.import_candidates(path, row["records"]["imports"]) & candidates:
            static.setdefault(dep, set()).add(path)
    for (path, _), deps in explicit.items():
        for dep in deps:
            declared.setdefault(dep, set()).add(path)
    reached = set(changed)
    pending = list(reached)
    importers = set()
    while pending:
        path = pending.pop()
        callers = static.get(path, set())
        importers.update(callers)
        additional = (callers | declared.get(path, set())) - reached
        pending.extend(additional)
        reached.update(additional)
    return reached, importers - changed.keys()


def declaration_impact(before, after, changed, explicit):
    """Use old ordinals only for identical files. Keep replacements on separate axes."""
    reached, importers = affected_sources(after, changed, explicit) if explicit else (set(), set())
    impact = {}
    for path in sorted(before.keys() | after.keys()):
        if path in changed:
            impact[path] = {
                side: len(files[path]["records"]["declarations"]) if path in files else 0
                for side, files in (("retire_before", before), ("inspect_after", after))
            }
            continue
        groups = {}
        for pos, item in enumerate(before[path]["records"]["declarations"]):
            deps = explicit.get((path, item["id"]))
            if deps is None:
                state = "unmapped"
            elif path in importers or not deps.isdisjoint(reached):
                state = "reopen"
            else:
                state = "same_recorded_inputs"
            groups.setdefault(state, []).append(pos)
        if groups:
            impact[path] = {state: ordinal_runs(values) for state, values in groups.items()}
    return {"by_file": impact, "possible_importers": sorted(importers),
            "semantic_credit": "none"}


def source_counts(files):
    """Partition direct records by top-level directory without reloading either scan."""
    counts = {}
    for path, row in files.items():
        scope = path.split("/", 1)[0] if "/" in path else "."
        if scope not in counts:
            counts[scope] = dict.fromkeys(("files", *contracts.SECTIONS), 0)
        total = counts[scope]
        total["files"] += 1
        for section in contracts.SECTIONS:
            total[section] += len(row["records"][section])
    return counts


def check_partition(mapping, previous, current):
    """Every original ordinal must be paired once or explicitly left open on its own side."""
    for column, (key, records) in enumerate((("open_before", previous), ("open_after", current))):
        ordinals = [*mapping[key], *(pair[column] for pair in mapping["pairs"])]
        if (len(ordinals) != len(records)
                or any(type(i) is not int or not 0 <= i < len(records) for i in ordinals)
                or len(set(ordinals)) != len(records)):
            raise contracts.RegisterError("inconsistent lexical partition")


def lexical_pairs(roots: list[Path], before, after, changed):
    """Reuse the two admitted scans and read only comparable changed Bash sources."""
    old, new = roots
    snapshots = {"before": old.absolute(), "after": new.absolute()}
    for root in snapshots.values():
        if not root.is_dir() or root.resolve() != root:
            raise contracts.RegisterError("expected physical comparison directories")
    helpers, digest = load_sibling("review-evidence.py")
    if not all(callable(helpers.get(key)) for key in ("declaration_pairs", "bash_pairs")):
        raise contracts.RegisterError("incomplete review evidence helper")

    def read(side, name):
        # bash_pairs authenticates each buffer against its scan before slicing it.
        return source_bytes(snapshots[side], name)

    common = sorted(changed.keys() & before.keys() & after.keys())
    try:
        bash_sites = helpers["bash_pairs"](before, after, read)
    except contracts.RegisterError:
        raise
    except (OSError, ValueError) as error:
        raise contracts.RegisterError("cannot verify Bash source pair") from error
    declarations = {}
    for name in common:
        left, right = before[name], after[name]
        declarations[name] = helpers["declaration_pairs"](before, after, name)
        check_partition(declarations[name], left["records"]["declarations"], right["records"]["declarations"])
        if left["language"] == right["language"] == "bash":
            if name not in bash_sites:
                raise contracts.RegisterError("missing Bash source pair")
            check_partition(bash_sites[name], left["records"]["sites"], right["records"]["sites"])
    return {
        "matcher_sha256": digest,
        "counts": {"before": source_counts(before), "after": source_counts(after)},
        "declarations": declarations,
        "bash_sites": bash_sites,
    }


def compare_scans(args):
    """Describe syntax changes only. Source edits can preserve every recorded span."""
    before = contracts.baseline_records(Path(args.before[0]), args.before[1])
    after = contracts.baseline_records(Path(args.after[0]), args.after[1])
    changed = {}
    for name in sorted(before.keys() | after.keys()):
        old, new = before.get(name, {}), after.get(name, {})
        if not old or not new:
            reasons = ["added" if new else "removed"]
        else:
            reasons = [key for key in ("source_sha256", "collector_sha256") if old[key] != new[key]]
            if not reasons:
                if old["records_sha256"] != new["records_sha256"]:
                    raise contracts.RegisterError("conflicting scans for identical inputs")
                continue
        # A new collector still reopens the file even when its verified records match.
        same_records = old.get("records_sha256") == new.get("records_sha256")
        changed[name] = {"reopen": reasons, "sections": {} if same_records else changed_sections(old, new)}
    if args.expect_changed is not None and sorted(args.expect_changed) != sorted(changed):
        raise contracts.RegisterError("changed selection differs from the expected paths")
    removed = before.keys() - after.keys()
    review = contracts.impact_summary(after, changed.keys() - removed, removed)
    explicit = dependency_notes(args, before)
    impact = declaration_impact(before, after, changed, explicit)
    if args.notes:
        impact.update(base_commit=args.base_commit, base_tree=args.base_tree,
                      notes=[digest for _, digest in args.notes])
    else:
        impact["possible_importers"] = review["possible_static_importers"]
    report = {"schema": 1, "evidence": "syntax-delta-only", "before": args.before[1],
              "after": args.after[1], "files_before": len(before), "files_after": len(after),
              "identical_inputs": len(after.keys() - changed.keys()), "changes": changed,
              "review": review, "declaration_impact": impact}
    if args.pair_sources:
        report["lexical"] = lexical_pairs(args.pair_sources, before, after, changed)
    return report


AUDIT_TOOLS = (
    "python3", "ruff", "ty", "pylint", "bandit", "vulture",
    "radon", "pytest", "coverage", "pip-audit",
    "bash", "shfmt", "shellcheck", "actionlint", "jq",
    "cargo", "rustc", "rustfmt", "cargo-fmt", "cargo-clippy", "clippy-driver", "review-rust",
)


def selection_receipt(inventory, inventory_sha256, expected):
    """Build the positional tail of a scan from one complete helper inventory."""
    raw = contracts.read_regular(inventory, 1024 * 1024)
    if contracts.digest_bytes(raw) != inventory_sha256:
        raise contracts.RegisterError("inventory digest mismatch")
    # git ls-files may C-quote names. Never interpret escapes as path bytes
    # or silently omit a quoted source whose last character is a quote.
    if not raw.endswith(b"\n") or re.search(rb'[\x00-\x09\x0b-\x1f"\x7f]', raw):
        raise contracts.RegisterError("incomplete or quoted inventory")
    paths = raw[:-1].decode("utf-8").split("\n")
    if len(set(paths)) != len(paths):
        raise contracts.RegisterError("duplicate inventory path")
    for path in paths:
        contracts.check_paths([path])
    files = sorted(path for path in paths if contracts.source_language(path))
    contracts.check_paths(files)
    tail = ["--", *files]
    encoded = json.dumps(tail, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    digest = contracts.digest_bytes(encoded)
    if expected is not None and digest != expected:
        raise contracts.RegisterError("scan selection changed")
    return {"schema": 1, "evidence": "path-selection-only", "inventory_sha256": inventory_sha256,
            "argv_tail": tail, "sha256": digest}


def tool_inventory(expected):
    """Fingerprint resolved executables without launching them or exporting paths."""
    search = os.environ.get("PATH", "")
    if not all(os.path.isabs(entry) for entry in search.split(os.pathsep)):
        raise contracts.RegisterError("audit tools require an absolute search path")
    if expected is not None and not re.fullmatch("[0-9a-f]{64}", expected):
        raise contracts.RegisterError("invalid tool inventory digest")
    identity = hashlib.sha256()
    unavailable = []
    for name in AUDIT_TOOLS:
        found = shutil.which(name, path=search)
        if found is None:
            unavailable.append(name)
            continue
        try:
            target = Path(found).resolve(strict=True)
            if not target.is_file():
                unavailable.append(name)
                continue
            data = contracts.read_regular(target, 128 * 1024 * 1024)
        except (OSError, contracts.RegisterError):
            unavailable.append(name)
            continue
        # Names and path bytes cannot contain NUL. Keep the selected spelling
        # as well as the resolved target, since argv[0] may select a mode.
        identity.update(os.fsencode(name) + b"\0")
        identity.update(os.fsencode(found) + b"\0" + os.fsencode(target) + b"\0")
        identity.update(hashlib.sha256(data).digest())
    digest = None if unavailable else identity.hexdigest()
    return {"schema": 1, "total": len(AUDIT_TOOLS), "unavailable": unavailable,
            "sha256": digest, "matches": None if expected is None else digest == expected}


def add_index_commands(commands):
    """Compare scans directly or bind both index operations to one context."""
    selection = commands.add_parser("selection", help="bind full scan paths to a helper inventory")
    selection.add_argument("--inventory", type=Path, required=True)
    selection.add_argument("--inventory-sha256", required=True)
    selection.add_argument("--expect", metavar="SHA256",
                           help="require the same positional scan arguments")
    tools = commands.add_parser("tools", help="locate audit executables without running them")
    tools.add_argument("--expect", metavar="SHA256", help="compare executable inventories")
    changes = commands.add_parser("changes", help="compare two complete, digest-bound scans")
    for option in ("--before", "--after"):
        changes.add_argument(option, required=True, nargs=2, metavar=("SCAN", "SHA256"))
    changes.add_argument("--dependencies", dest="notes", nargs=2, action="append", default=[],
                         metavar=("JSONL", "SHA256"), help="declaration notes for --before")
    changes.add_argument("--base-commit", help="commit of dependency notes")
    changes.add_argument("--base-tree", help="tree of dependency notes")
    changes.add_argument("--expect-changed", action="append", metavar="PATH",
                         help="require exactly these changed paths, once each")
    changes.add_argument("--pair-sources", nargs=2, type=Path, metavar=("OLD_ROOT", "NEW_ROOT"),
                         help="pair named declarations and unambiguous Bash calls in the same pass")
    index = commands.add_parser("index", help="write a private SQLite lookup image to stdout")
    index.add_argument("--baseline", type=Path, required=True)
    lookup = commands.add_parser("lookup", help="find lexical records and private notes by label")
    lookup.add_argument("--index", type=Path, required=True)
    lookup.add_argument("--sha256", required=True)
    lookup.add_argument("--bash-groups", action="store_true",
                        help="partition Bash target hints by lexical context")
    lookup.add_argument("names", nargs="+", help="names, IDs or indexed source paths")
    for action in (index, lookup):
        action.add_argument("--commit", required=True)
        action.add_argument("--tree", required=True)
        action.add_argument("--baseline-sha256", required=True)
        action.add_argument("--notes", nargs=2, action="append", default=[],
                            metavar=("JSONL", "SHA256"))


def main(argv=None):
    """Emit a single complete result for a bounded review operation."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    add_index_commands(commands)
    args = parser.parse_args(argv)
    try:
        if args.action == "tools":
            inventory = tool_inventory(args.expect)
            contracts.emit_report(inventory)
            return 65 if inventory["unavailable"] or inventory["matches"] is False else 0
        if args.action == "index":
            if sys.stdout is None or sys.stdout.isatty():
                raise contracts.RegisterError("redirect the private index to a new file")
            contracts.emit_report(build_index(args))
            return 0
        if args.action == "selection":
            result = selection_receipt(args.inventory, args.inventory_sha256, args.expect)
        elif args.action == "changes":
            result = compare_scans(args)
        else:
            result = lookup_index(args)
        # Assemble before writing. A refusal on the last file must not publish
        # an apparently usable partial report for preceding files.
        contracts.emit_report(result)
    except (OSError, sqlite3.Error, ValueError, SyntaxError,
            RecursionError, OverflowError) as error:
        return contracts.report_error(error)
    return 0


if __name__ == "__main__":
    sys.exit(main())
