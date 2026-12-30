# SPDX-License-Identifier: MIT
"""yt-dlp-aria2-downloader-gui: scripts/review/review-contracts.py.

Query a frozen audit register or index the syntax of a bounded source selection.
Incremental reuse requires matching source and collector identities.
"""

import argparse
import ast
from contextlib import ExitStack, closing
import fcntl
from functools import partial
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import resource
import selectors
import sqlite3
import stat
import subprocess
import sys
import time


class RegisterError(ValueError):
    """A fixed diagnostic about the requested register or its records."""


def read_regular(path, limit):
    """Read one bounded regular file from the opened descriptor."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise RegisterError("invalid input file type or size")
        data = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
        if (len(data) != info.st_size or after.st_mtime_ns != info.st_mtime_ns
                or after.st_ctime_ns != info.st_ctime_ns):
            raise RegisterError("input file changed during collection")
        return data


def span(node):
    """Return one-based lines and zero-based UTF-8 byte columns (end exclusive)."""
    return [node.lineno, node.col_offset, node.end_lineno, node.end_col_offset]


class PythonSites(ast.NodeVisitor):
    """Record lexical owners and source coordinates without importing the module."""

    def __init__(self, measure=None):
        self.measure = measure
        self.owner = None
        self.declarations = []
        self.sites = []
        self.exits = []

    def declaration(self, node):
        location = span(node)
        name = getattr(node, "name", "<lambda>")
        identifier = f"{name}@{location[0]}:{location[1]}"
        row = {"id": identifier, "parent": self.owner, "kind": type(node).__name__,
               "name": name, "span": location}
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            row["parameters"] = ast.unparse(node.args)
        if self.measure is not None and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # A whole-module report can omit methods of classes local to a test.
            row["cyclomatic"] = self.measure(node)
        self.declarations.append(row)
        previous = self.owner
        self.owner = identifier
        self.generic_visit(node)
        self.owner = previous

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = visit_Lambda = declaration

    def visit_Call(self, node):
        operands = [{"kind": "star" if isinstance(arg, ast.Starred) else "positional",
                     "span": span(arg)} for arg in node.args]
        operands.extend({"kind": "keyword" if kw.arg is not None else "double-star",
                         "name": kw.arg, "span": span(kw)} for kw in node.keywords)
        self.sites.append({"owner": self.owner, "span": span(node), "callee": span(node.func),
                           "operands": sorted(operands, key=lambda arg: arg["span"][:2])})
        self.generic_visit(node)

    def exit_site(self, node):
        self.exits.append({"owner": self.owner, "kind": type(node).__name__, "span": span(node)})
        self.generic_visit(node)

    visit_Return = visit_Raise = visit_Yield = visit_YieldFrom = exit_site


def python_records(source, *, measure=None):
    """Keep lexical syntax apart from possible inter-file import dependencies."""
    module = ast.parse(source)
    visitor = PythonSites(measure)
    visitor.visit(module)
    imports = []
    boundaries = []
    for node in ast.walk(module):
        if isinstance(node, ast.Import):
            imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            prefix = "." * node.level + (node.module or "")
            imports.append(prefix)
            for alias in node.names:
                separator = "." if node.module else ""
                imports.append(prefix + separator + alias.name)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in ("exec", "eval", "compile", "__import__", "getattr"):
                boundaries.append({"kind": "possible-dynamic-lookup-or-code", "span": span(node)})
    return {"declarations": visitor.declarations, "sites": visitor.sites, "exits": visitor.exits,
            "boundaries": boundaries, "imports": sorted(set(imports))}


def scan_python(files, details):
    """Index explicit Python source files in a stable checkout using one parse per file."""
    check_paths(files)
    result = {}
    for name in files:
        path = Path(name)
        if path.suffix != ".py" or path.resolve() != Path.cwd() / path or not path.is_file():
            raise RegisterError("expected a regular Python source inside the checkout")
        source = read_regular(path, 16 * 1024 * 1024)
        visitor = PythonSites()
        visitor.visit(ast.parse(source, filename=name))
        record = {"sha256": hashlib.sha256(source).hexdigest(),
                  "declaration_count": len(visitor.declarations), "site_count": len(visitor.sites),
                  "explicit_exit_count": len(visitor.exits)}
        if details:
            record.update(declarations=visitor.declarations, sites=visitor.sites, exits=visitor.exits)
        result[name] = record
    return {"schema": 1, "evidence": "python-source-syntax",
            "python": list(sys.version_info[:3]), "files": result}


def check_paths(files):
    if not files or len(files) > 256 or len(files) != len(set(files)):
        raise RegisterError("select between one and 256 distinct repository paths")
    for name in files:
        if not name or any(part in ("", ".", "..") for part in name.split("/")):
            raise RegisterError("expected repository-relative paths")


LANGUAGES = {".py": "python", ".sh": "bash", ".bash": "bash", ".rs": "rust"}
SECTIONS = ("declarations", "sites", "exits", "boundaries")
RECORD_FIELDS = {
    "declarations": {"id", "parent", "name", "kind", "span", "parameters", "parameter_span", "cyclomatic"},
    "sites": {"kind", "owner", "span", "callee", "operands", "command", "receiver", "flow"},
    "exits": {"owner", "kind", "span"},
    "boundaries": {"owner", "kind", "span", "scope", "inline_source", "body", "delimiter", "destination", "input"},
}
SCRIPTS = Path(__file__).resolve().parent


def source_language(name):
    """Include the extensionless Bash hook listed in the canonical shell inventory."""
    if name == ".githooks/pre-push":
        return "bash"
    return LANGUAGES.get(Path(name).suffix)


def digest_bytes(data):
    return hashlib.sha256(data).hexdigest()


def distinct_keys(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise RegisterError("duplicate key in syntax snapshot")
        result[name] = value
    return result


def valid_span(location):
    """Source locations are end-exclusive byte columns in one-based lines."""
    return (isinstance(location, list) and len(location) == 4
            and all(type(value) is int for value in location)
            and location[0] >= 1 and location[1] >= 0 and location[3] >= 0
            and location[:2] < location[2:])


def syntax_digest(name, row):
    """Bind a producer's complete lexical record set to one path and source image."""
    payload = (name, row["language"], row["source_sha256"], row["records"])
    return digest_bytes(json.dumps(payload, sort_keys=True, ensure_ascii=True,
                                  separators=(",", ":"), allow_nan=False).encode("ascii"))


def validate_rust_receiver(site):
    """Keep cached calls consistent with the three admitted Rust protocol forms."""
    kind = site.get("kind")
    if (kind not in ("Call", "MethodCall", "Macro") or "receiver" not in site
            or kind == "Macro" and site["operands"]):
        raise RegisterError("invalid Rust syntax call form")
    receiver = site["receiver"]
    if kind == "MethodCall":
        if (not valid_span(receiver) or receiver[:2] < site["span"][:2]
                or receiver[2:] > site["callee"][:2]):
            raise RegisterError("invalid syntax method receiver")
    elif receiver is not None:
        raise RegisterError("unexpected syntax receiver")


def validate_call_ranges(language, site):
    """Keep lexical parts inside the call and any guard before it, even on reuse."""
    outer = site["span"]
    callee = site["callee"]
    if not (outer[:2] <= callee[:2] and callee[2:] <= outer[2:]):
        raise RegisterError("callee outside syntax call")
    if language == "rust":
        validate_rust_receiver(site)
    elif "receiver" in site:
        raise RegisterError("unexpected syntax receiver")
    previous = callee[2:]
    for operand in site["operands"]:
        bounds = operand["span"]
        if bounds[:2] < previous or bounds[2:] > outer[2:]:
            raise RegisterError("invalid syntax operand order or range")
        previous = bounds[2:]
    if "flow" in site:
        validate_bash_flow(language, site)


BASH_GUARDS = frozenset({"direct", "Then", "Else", "case"} | {
    f"{op}-{shape}" for op in ("or", "and")
    for shape in ("test", "call", "assignment", "arithmetic", "compound")
})
BASH_FLAGS = frozenset({
    "Subshell", "CmdSubst", "ProcSubst", "CoprocClause", "TimeClause", "Background",
    "Negated", "Redirs", "loop", "condition", "status-and", "status-or", "pipe-left",
    "pipe-right", "negated-guard", "operator-only", "nested",
})


def validate_bash_flow(language, site):
    """Validate a recorded flow without inferring one for older receipts."""
    flow = site["flow"]
    if language != "bash" or not isinstance(flow, list) or len(flow) != 3:
        raise RegisterError("invalid Bash flow")
    guard, location, flags = flow
    if not isinstance(guard, str) or guard not in BASH_GUARDS:
        raise RegisterError("invalid Bash flow")
    if (not isinstance(flags, list) or len(flags) > len(BASH_FLAGS)
            or not all(isinstance(s, str) and s in BASH_FLAGS for s in flags)
            or flags != sorted(set(flags))):
        raise RegisterError("invalid Bash flow")
    validate_guard(guard, location, flags, site["span"])


def validate_guard(guard, location, flags, bounds):
    """A binary guard anchor can be the operator alone for a deferred heredoc."""
    if guard == "direct":
        if location is not None or "nested" in flags:
            raise RegisterError("unexpected Bash guard")
    elif not valid_span(location) or location[2:] > bounds[:2]:
        raise RegisterError("invalid Bash guard")
    if (("negated-guard" in flags or "operator-only" in flags)
            and not guard.startswith(("or-", "and-"))):
        raise RegisterError("invalid Bash operator context")
    if "operator-only" in flags and location[2:] != [location[0], location[1] + 2]:
        raise RegisterError("invalid Bash operator span")


def validate_rust_parameters(declaration):
    """Keep the text and byte geometry of each Rust parameter list together."""
    kind = declaration["kind"]
    if kind not in ("Function", "Method", "TraitMethod", "ForeignFunction", "Closure"):
        if "parameters" in declaration or "parameter_span" in declaration:
            raise RegisterError("invalid Rust parameter span")
        return
    bounds = declaration["span"]
    loc = declaration.get("parameter_span")
    text = declaration.get("parameters")
    if (not valid_span(loc) or loc[:2] < bounds[:2] or loc[2:] > bounds[2:]
            or not isinstance(text, str) or len(text) < 2
            or text[0] + text[-1] != ("||" if kind == "Closure" else "()")):
        raise RegisterError("invalid Rust parameter span")
    parts = text.encode("utf-8").split(b"\n")
    end = [loc[0] + len(parts) - 1, len(parts[-1]) + (loc[1] if len(parts) == 1 else 0)]
    if loc[2:] != end:
        raise RegisterError("invalid Rust parameter span")


def validate_syntax_row(name, row):
    language = source_language(name)
    if language is None or not isinstance(row, dict) or row.get("language") != language:
        raise RegisterError("invalid snapshot language")
    if set(row) != {"language", "source_sha256", "collector_sha256", "counts", "records", "records_sha256"}:
        raise RegisterError("unexpected syntax snapshot fields")
    for key in ("source_sha256", "collector_sha256", "records_sha256"):
        if not isinstance(row.get(key), str) or not re.fullmatch(r"[a-f0-9]{64}", row[key]):
            raise RegisterError("invalid snapshot identity")
    records = row.get("records")
    if not isinstance(records, dict) or not isinstance(row.get("counts"), dict):
        raise RegisterError("missing syntax records")
    if records.keys() - {*SECTIONS, "imports"} or row["counts"].keys() - set(SECTIONS):
        raise RegisterError("unexpected syntax snapshot fields")
    for key in SECTIONS:
        entries = records.get(key)
        count = row["counts"].get(key)
        if not isinstance(entries, list) or type(count) is not int or len(entries) != count:
            raise RegisterError("invalid syntax record count")
        for record in entries:
            if not isinstance(record, dict) or not valid_span(record.get("span")):
                raise RegisterError("invalid syntax record span")
            if record.keys() - RECORD_FIELDS[key]:
                raise RegisterError("unexpected syntax snapshot fields")
    owners = set()
    for declaration in records["declarations"]:
        identifier = declaration.get("id")
        parent = declaration.get("parent")
        if (not {"parent", "name", "kind"} <= declaration.keys()
                or not all(isinstance(declaration[key], str) and declaration[key] for key in ("kind", "name"))
                or not isinstance(identifier, str) or not identifier or identifier in owners
                or parent is not None and (not isinstance(parent, str) or parent not in owners)):
            raise RegisterError("invalid syntax declaration owner or identity")
        if language == "rust":
            validate_rust_parameters(declaration)
        if "cyclomatic" in declaration:
            score = declaration["cyclomatic"]
            if (language != "python" or declaration["kind"] not in ("FunctionDef", "AsyncFunctionDef")
                    or type(score) is not int or score < 1):
                raise RegisterError("invalid Python complexity score")
        owners.add(identifier)
    # A chained call can share its start with the receiver. Its complete
    # extent must still name a distinct site in the source register.
    seen_calls = set()
    for site in records["sites"]:
        coordinate = tuple(site["span"])
        if coordinate in seen_calls:
            raise RegisterError("duplicate syntax call span")
        seen_calls.add(coordinate)
        owner = site.get("owner")
        if "owner" not in site or owner is not None and (not isinstance(owner, str) or owner not in owners):
            raise RegisterError("unknown syntax call owner")
        operands = site.get("operands")
        if not valid_span(site.get("callee")) or not isinstance(operands, list) or not all(
                isinstance(arg, dict) and isinstance(arg.get("kind"), str) and valid_span(arg.get("span"))
                for arg in operands):
            raise RegisterError("invalid syntax callee or operand span")
        validate_call_ranges(language, site)
        for arg in operands:
            if arg.keys() - {"kind", "span", "name", "source", "literal"}:
                raise RegisterError("unexpected syntax snapshot fields")
        if language == "bash":
            word = site.get("command")
            if (not isinstance(word, dict) or set(word) != {"kind", "span", "source", "literal"}
                    or word["span"] != site["callee"] or not isinstance(word["source"], str)):
                raise RegisterError("invalid Bash command record")
    for record in records["exits"] + records["boundaries"]:
        owner = record.get("owner")
        if not isinstance(record.get("kind"), str) or (
                owner is not None and (not isinstance(owner, str) or owner not in owners)):
            raise RegisterError("invalid syntax exit or boundary")
    imports = records.get("imports")
    if not isinstance(imports, list) or not all(isinstance(i, str) for i in imports):
        raise RegisterError("invalid syntax import list")


def baseline_records(path, expected):
    """Admit only a complete detailed receipt whose digest came from its producer."""
    if path is None and expected is None:
        return {}
    if path is None or not re.fullmatch(r"[a-f0-9]{64}", expected or ""):
        raise RegisterError("baseline requires its independent SHA-256")
    image = read_regular(path, 128 * 1024 * 1024)
    if digest_bytes(image) != expected:
        raise RegisterError("baseline digest mismatch")
    data = json.loads(image, object_pairs_hook=distinct_keys, parse_constant=finite_number,
                      parse_float=finite_number)
    if not isinstance(data, dict) or type(data.get("schema")) is not int or data["schema"] != 2 or (
            data.get("evidence") != "selected-source-syntax" or data.get("detailed") is not True):
        raise RegisterError("incompatible or incomplete syntax snapshot")
    files = data.get("files")
    if not isinstance(files, dict) or not all(isinstance(name, str) for name in files):
        raise RegisterError("invalid snapshot file inventory")
    check_paths(list(files))
    for name, row in files.items():
        validate_syntax_row(name, row)
        if syntax_digest(name, row) != row["records_sha256"]:
            raise RegisterError("syntax records differ from the producer receipt")
    return files


def open_parser(stack, path, expected):
    """Keep the same admitted executable open across the batch (stable local build)."""
    if path is None or not re.fullmatch(r"[a-f0-9]{64}", expected or ""):
        raise RegisterError("missing parser path or trusted build digest")
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    if fd < 3:
        # A caller may have closed a standard stream. Keep the executable
        # separate from the child's stdin, stdout and stderr remapping.
        original_fd = fd
        try:
            fd = fcntl.fcntl(original_fd, fcntl.F_DUPFD_CLOEXEC, 3)
        finally:
            os.close(original_fd)
    stream = stack.enter_context(os.fdopen(fd, "rb"))
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_size > 128 * 1024 * 1024 or not info.st_mode & 0o111:
        raise RegisterError("invalid parser executable")
    if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
        raise RegisterError("parser executable digest mismatch")
    return fd


def verify_rust_build(fd, inputs):
    """Compare the exact build-input frames embedded by the admitted Rust executable."""
    expected = b"".join(len(data).to_bytes(8, "big") + data for data in inputs)
    with subprocess.Popen([f"/proc/self/fd/{fd}", "--build-inputs"], pass_fds=(fd,),
                          cwd="/", env={}, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as child:
        assert child.stdout is not None
        deadline = time.monotonic() + 5
        pos = 0
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(child.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not selector.select(remaining):
                        raise RegisterError("Rust build inspection timed out")
                    chunk = os.read(child.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    if chunk != expected[pos:pos + len(chunk)]:
                        raise RegisterError("Rust parser build inputs differ")
                    pos += len(chunk)
            if child.wait(timeout=max(0, deadline - time.monotonic())) != 0 or pos != len(expected):
                raise RegisterError("incomplete Rust parser build receipt")
        except subprocess.TimeoutExpired:
            raise RegisterError("Rust build inspection timed out") from None
        finally:
            if child.poll() is None:
                child.kill()


def radon_backend():
    """Load the optional development tool only from an isolated interpreter."""
    if not sys.flags.isolated:
        raise RegisterError("Python complexity requires isolated Python (-I)")
    try:
        radon = importlib.import_module("radon")
        visitors = importlib.import_module("radon.visitors")
        visit = visitors.ComplexityVisitor.from_ast
        identity = [radon.__version__, digest_bytes(read_regular(visitors.__file__, 1024 * 1024))]
    except (ImportError, AttributeError, TypeError) as error:
        raise RegisterError("Python complexity requires a compatible Radon environment") from error

    def measure(node):
        try:
            block, = visit(node).functions
            if (block.name, block.lineno, block.col_offset) != (node.name, node.lineno, node.col_offset):
                raise RegisterError("Radon returned another declaration")
            return block.complexity
        except (AttributeError, TypeError, IndexError) as error:
            raise RegisterError("incompatible Radon result") from error

    return identity, measure


def collectors(args, languages, stack):
    """Fingerprint the reviewed collectors and the parser used for each language."""
    driver = digest_bytes(read_regular(__file__, 1024 * 1024))
    result = {}
    for language in sorted(languages):
        identity = [driver, sys.implementation.name, sys.version]
        if language == "python":
            collect = python_records
            if args.python_complexity:
                tool, measure = radon_backend()
                identity.extend(["radon", *tool])
                collect = partial(python_records, measure=measure)
        else:
            backend = SCRIPTS / f"review-{language}.py"
            code = read_regular(backend, 1024 * 1024)
            build_inputs = []
            if language == "bash":
                pin = read_regular(SCRIPTS.parent / "dev-tools/shfmt-pin.env", 4096)
                # Count malformed assignments too, including a bare key.
                pins = re.findall(rb"^SHFMT_LINUX_AMD64_SHA256(?:=(.*))?$", pin, re.M)
                if len(pins) != 1 or not re.fullmatch(rb"[a-f0-9]{64}", pins[0]):
                    raise RegisterError("invalid repository shfmt pin")
                digest = pins[0].decode("ascii")
                executable = args.shfmt
            else:
                digest = args.rust_parser_sha256
                executable = args.rust_parser
                crate = SCRIPTS.parent / "dev-tools/review-rust"
                for filename in ("Cargo.toml", "Cargo.lock", "src/main.rs"):
                    data = read_regular(crate / filename, 1024 * 1024)
                    build_inputs.append(data)
                    identity.append(digest_bytes(data))
            fd = open_parser(stack, executable, digest)
            if build_inputs:
                verify_rust_build(fd, build_inputs)
            identity.extend((digest_bytes(code), digest))
            spec = importlib.util.spec_from_file_location(f"review_{language}", backend)
            if spec is None or spec.loader is None:
                raise RegisterError("cannot load reviewed syntax collector")
            module = importlib.util.module_from_spec(spec)
            # Execute only sibling development-tool code from the reviewed checkout.
            exec(compile(code, str(backend), "exec"), module.__dict__)
            collect = partial(getattr(module, f"scan_{language}"), parser_fd=fd)
        result[language] = (digest_bytes(json.dumps(identity).encode("ascii")), collect)
    return result


def import_candidates(path, imports):
    """Translate static import spellings into possible checkout-relative module paths."""
    candidates = set()
    package = Path(path).parts[:-1]
    for entry in imports:
        name = entry.lstrip(".")
        level = len(entry) - len(name)
        if level > len(package):
            continue
        # A reviewed module might also run directly as a script. Both the
        # project root and its parent directory are possible import roots.
        roots = (package[:len(package) + 1 - level],) if level else ((), package)
        for root in roots:
            parts = (*root, *name.split(".")) if name else root
            for i in range(1, len(parts) + 1):
                prefix = "/".join(parts[:i])
                candidates.update((prefix + ".py", prefix + "/__init__.py"))
    return candidates


def impact_summary(files, changed, removed):
    """Compute reverse static import reachability within this exact selection."""
    reverse = {}
    for name, row in files.items():
        for target in import_candidates(name, row["records"]["imports"]):
            reverse.setdefault(target, set()).add(name)
    reached = set(changed) | set(removed)
    pending = list(reached)
    while pending:
        for caller in reverse.get(pending.pop(), ()):
            if caller not in reached:
                reached.add(caller)
                pending.append(caller)
    return {"changed_or_reparsed": sorted(changed), "removed_from_selection": sorted(removed),
            "possible_static_importers": sorted(reached - set(changed) - set(removed)),
            "other_dependency_effects": "open", "semantic_credit": "none"}


def complexity_summary(files, enabled):
    """Report the highest score per Python file and check every cached score is present."""
    result = {}
    for path, row in files.items():
        if row["language"] != "python":
            continue
        scores = {}
        for item in row["records"]["declarations"]:
            if item["kind"] not in ("FunctionDef", "AsyncFunctionDef"):
                continue
            if ("cyclomatic" in item) != enabled:
                raise RegisterError("inconsistent Python complexity coverage")
            if enabled:
                scores[item["id"]] = item["cyclomatic"]
        if enabled:
            peak = max(scores, key=scores.__getitem__, default=None)
            result[path] = {"measured": len(scores), "peak": peak, "maximum": scores.get(peak)}
    return result


def scan_selection(args):
    """Reuse complete lexical indexes only for the same path, source and collector."""
    check_paths(args.files)
    languages = {source_language(name) for name in args.files}
    if None in languages:
        raise RegisterError("unsupported source suffix")
    if args.python_complexity and "python" not in languages:
        raise RegisterError("Python complexity requires Python source")
    baseline = baseline_records(args.baseline, args.baseline_sha256)
    files = {}
    reparsed = []
    with ExitStack() as stack:
        backends = collectors(args, languages, stack)
        for name in sorted(args.files):
            path = Path(name)
            if path.resolve() != Path.cwd() / path:
                raise RegisterError("expected a regular source inside the checkout")
            source = read_regular(path, 16 * 1024 * 1024)
            digest = digest_bytes(source)
            language = source_language(name)
            fingerprint, collect = backends[language]
            old = baseline.get(name)
            if old and (old["source_sha256"], old["collector_sha256"]) == (digest, fingerprint):
                files[name] = old
                continue
            records = collect(source)
            records.setdefault("imports", [])
            files[name] = {"language": language, "source_sha256": digest, "collector_sha256": fingerprint,
                           "counts": {key: len(records[key]) for key in SECTIONS}, "records": records}
            files[name]["records_sha256"] = syntax_digest(name, files[name])
            validate_syntax_row(name, files[name])
            reparsed.append(name)
    impact = impact_summary(files, reparsed, set(baseline) - files.keys())
    complexity = complexity_summary(files, args.python_complexity)
    if not args.details:
        for row in files.values():
            del row["records"]
    report = {"schema": 2, "evidence": "selected-source-syntax", "detailed": args.details,
              "files": files, "parsed": len(reparsed), "reused": len(files) - len(reparsed),
              "review": impact}
    if args.python_complexity:
        report["python_complexity"] = complexity
    return report


def finite_number(token):
    value = float(token)
    if not math.isfinite(value):
        raise RegisterError("invalid numeric value in register")
    return value


def json_field(value, expected):
    """Decode recorded syntax while preserving an absent optional field."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise RegisterError("invalid structured syntax in register")
    result = json.loads(value, object_pairs_hook=distinct_keys,
                        parse_constant=finite_number, parse_float=finite_number)
    if result is not None and not isinstance(result, expected):
        raise RegisterError("invalid structured syntax in register")
    return result


def validate_record(entry, identifiers, text_fields, flags):
    """Reject ambiguous IDs, locations and counting flags before counting any row."""
    for key in ("id", "langue", "nature", *text_fields):
        if not isinstance(entry[key], str) or not entry[key]:
            raise RegisterError("invalid source record")
    if entry["id"] in identifiers:
        raise RegisterError("duplicate source record ID")
    identifiers.add(entry["id"])
    if any(type(entry[key]) is not int or entry[key] < 1 for key in ("ligne", "colonne")):
        raise RegisterError("invalid source coordinates")
    if any(type(entry[key]) is not int or entry[key] not in (0, 1) for key in flags):
        raise RegisterError("invalid counting flag")


def review_decisions(path, expected, identity):
    """Accept an independently reviewed ledger only for this exact register."""
    if path is None and expected is None:
        return {}
    if path is None or not re.fullmatch(r"[0-9a-f]{64}", expected or ""):
        raise RegisterError("supply decisions and their SHA-256 together")
    data = read_regular(path, 32 * 1024 * 1024)
    if digest_bytes(data) != expected:
        raise RegisterError("decision digest mismatch")
    ledger = json.loads(data.decode("utf-8"), object_pairs_hook=distinct_keys)
    if (not isinstance(ledger, dict) or set(ledger) != {*identity, "sites"}
            or type(ledger["schema"]) is not int or not isinstance(ledger["sites"], dict)
            or any(ledger[key] != value for key, value in identity.items())):
        raise RegisterError("decision identity mismatch")
    axes = ("target", "binding", "behavior")
    decisions = {}
    for site, row in ledger["sites"].items():
        if not site or not isinstance(row, dict) or set(row) != {*axes, "evidence"}:
            raise RegisterError("invalid site decision")
        if (not isinstance(row["evidence"], str) or not row["evidence"].strip()
                or any(not isinstance(row[key], bool) for key in axes)):
            raise RegisterError("invalid site decision")
        decisions[site] = all(row[key] for key in axes)
    return decisions


class ReviewQueue:
    """Rank ordinary sites by language and spelling during the validated read."""

    def __init__(self, limit, details, decisions):
        if not 1 <= limit <= 256:
            raise RegisterError("queue size must be between 1 and 256")
        self.limit = limit
        self.details = details
        self.unmatched = decisions
        self.reviewed = sum(decisions.values())
        self.ordinary = 0
        self.groups = {}

    def check_identity(self, db):
        """A decision names a site in the entire register, even for a one-file query."""
        if self.unmatched:
            duplicates = db.execute(
                "SELECT id FROM sites WHERE id IS NOT NULL GROUP BY id COLLATE BINARY HAVING count(*) > 1"
            )
            if any(row[0] in self.unmatched for row in duplicates):
                raise RegisterError("ambiguous decision ID in register")

    def add(self, path, entry):
        """Consume each decision once, after checking site identity and operands."""
        if entry["auxiliaire"]:
            return
        self.ordinary += 1
        site = entry["id"]
        if self.unmatched.pop(site, False):
            return
        key = (entry["langue"], entry["cible_textuelle"])
        if key not in self.groups:
            self.groups[key] = {
                "language": key[0], "spelling": key[1], "remaining": 0,
                "first": {"id": site, "file": path, "line": entry["ligne"], "column": entry["colonne"]},
            }
        group = self.groups[key]
        group["remaining"] += 1
        if self.details:
            group.setdefault("ids", []).append(site)

    def report(self):
        """Require complete decision coverage even for a truncated ranking."""
        if self.unmatched:
            raise RegisterError("decision outside selected ordinary sites")
        order = sorted(self.groups, key=lambda key: (-self.groups[key]["remaining"], key))
        return {"ordinary_sites": self.ordinary, "reported_reviewed": self.reviewed,
                "remaining": self.ordinary - self.reviewed, "group_count": len(self.groups),
                "groups": [self.groups[key] for key in order[:self.limit]]}


def register_entries(rows, selection):
    """SQLite can match field names and file paths without matching their spelling."""
    if any(name != name.lower() for name, *_ in rows.description):
        raise RegisterError("incompatible register column names")
    for row in rows:
        entry = dict(row)
        name = entry.pop("fichier")
        if name not in selection:
            raise RegisterError("unexpected register path")
        yield name, entry


def read_register(database, digest, commit, tree, files, details=False, *, queue=None):
    """Return records from the exact standalone SQLite image identified by the caller."""
    if not (re.fullmatch(r"[0-9a-f]{64}", digest)
            and all(re.fullmatch(r"[0-9a-f]{40}", value) for value in (commit, tree))):
        raise RegisterError("invalid expected register or Git identity")
    check_paths(files)

    image = read_regular(database, 128 * 1024 * 1024)
    if hashlib.sha256(image).hexdigest() != digest:
        raise RegisterError("register digest mismatch")
    # Query the same bytes we hashed, independently of subsequent path changes
    # and of sidecar files in the original database's directory.
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(image)
        db.execute("PRAGMA trusted_schema = OFF")
        db.execute("PRAGMA query_only = ON")
        metadata = db.execute(
            "SELECT cle, valeur FROM meta WHERE cle IN ('commit', 'arbre') ORDER BY cle"
        ).fetchall()
        if metadata != [("arbre", tree), ("commit", commit)]:
            raise RegisterError("register commit or tree mismatch")
        if queue is not None:
            queue.check_identity(db)

        result = {name: {"indexed_declarations": 0, "additional_declarations": 0,
                         "ordinary_sites": 0, "auxiliary_sites": 0} for name in files}
        records = {name: {"declarations": [], "sites": []} for name in files} if details else {}
        markers = ",".join("?" for _ in files)
        db.row_factory = sqlite3.Row
        # A file filter spans the batch. A textual target is deliberately kept
        # distinct from an identified callee, even when its spelling is unique.
        declarations = db.execute(
            "SELECT fichier, id, langue, nature, qualifie, ligne, colonne, fin, signature, parametres, compte "
            f"FROM declarations WHERE id IS NOT NULL AND fichier IN ({markers}) "
            "ORDER BY fichier, ligne, colonne, id", files
        )
        identifiers = set()
        for name, entry in register_entries(declarations, result):
            validate_record(entry, identifiers, ("qualifie",), ("compte",))
            if type(entry["fin"]) is not int or entry["fin"] < entry["ligne"]:
                raise RegisterError("invalid declaration end")
            if entry["signature"] is not None and not isinstance(entry["signature"], str):
                raise RegisterError("invalid recorded signature")
            entry["parametres"] = json_field(entry["parametres"], list)
            result[name]["indexed_declarations" if entry["compte"] else "additional_declarations"] += 1
            if details:
                records[name]["declarations"].append(entry)
        sites = db.execute(
            "SELECT fichier, id, porteur, langue, nature, ligne, colonne, cible_textuelle, "
            "operandes, usage, flux, auxiliaire, supplement "
            f"FROM sites WHERE id IS NOT NULL AND fichier IN ({markers}) "
            "ORDER BY fichier, ligne, colonne, id", files
        )
        identifiers.clear()
        for name, entry in register_entries(sites, result):
            validate_record(entry, identifiers, ("porteur", "cible_textuelle"), ("auxiliaire", "supplement"))
            if entry["usage"] is not None and not isinstance(entry["usage"], str):
                raise RegisterError("invalid recorded use")
            operands = json_field(entry["operandes"], list)
            if not isinstance(operands, list) or not all(isinstance(arg, str) for arg in operands):
                raise RegisterError("invalid source operands in register")
            entry["operandes"] = operands
            entry["flux"] = json_field(entry["flux"], dict)
            result[name]["auxiliary_sites" if entry["auxiliaire"] else "ordinary_sites"] += 1
            if queue is not None:
                queue.add(name, entry)
            if details:
                records[name]["sites"].append(entry)

    counters = ("indexed_declarations", "additional_declarations", "ordinary_sites", "auxiliary_sites")
    if any(not any(entry[key] for key in counters) for entry in result.values()):
        raise RegisterError("no inventory rows for a requested path")
    files_report = {name: {**counts, **records.get(name, {})} for name, counts in result.items()}
    return {"schema": 1, "commit": commit, "tree": tree, "register_sha256": digest,
            "evidence": "recorded-syntax", "files": files_report}


def query_register(args):
    """Keep full syntax export and compact scheduling on the same validated rows."""
    queue = None
    if args.queue is not None:
        identity = {"schema": 1, "commit": args.commit, "tree": args.tree, "register_sha256": args.sha256}
        decisions = review_decisions(args.decisions, args.decisions_sha256, identity)
        queue = ReviewQueue(args.queue, args.details, decisions)
    elif args.decisions is not None or args.decisions_sha256 is not None:
        raise RegisterError("decisions require a queue")
    report = read_register(args.register, args.sha256, args.commit, args.tree, args.files,
                           args.details and queue is None, queue=queue)
    if queue is not None:
        report["queue"] = queue.report()
        report["decisions_sha256"] = args.decisions_sha256
    return report


def emit_report(report: dict | bytes) -> None:
    """Success requires a complete write and flush on the caller's output stream."""
    out = sys.stdout
    if out is None:
        raise RegisterError("missing report output")
    if isinstance(report, bytes):
        binary = getattr(out, "buffer", None)
        if binary is None or binary.write(report) != len(report):
            raise RegisterError("incomplete index output")
        binary.flush()
    else:
        payload = json.dumps(report, ensure_ascii=True, separators=(",", ":"), allow_nan=False) + "\n"
        if out.write(payload) != len(payload):
            raise RegisterError("incomplete report output")
        out.flush()


def report_error(error: Exception) -> int:
    """Never redirect a diagnostic into the private result or mask a refusal."""
    message = str(error) if isinstance(error, RegisterError) else "cannot read or export contract inventory"
    if sys.stderr is not None:
        try:
            print(f"Error: {message}.", file=sys.stderr, flush=True)
        except (OSError, ValueError):
            pass
    return 65


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    query = commands.add_parser("query", help="read a frozen Bash, Python or Rust register")
    query.add_argument("--register", type=Path, required=True)
    query.add_argument("--sha256", required=True, help="trusted digest of the closed register")
    query.add_argument("--commit", required=True, help="full commit ID of the reviewed checkout")
    query.add_argument("--tree", required=True, help="full tree ID of the reviewed checkout")
    query.add_argument("--queue", type=int, metavar="N", help="show the N most frequent pending call spellings")
    query.add_argument("--decisions", type=Path, help="reviewed site decisions for this batch")
    query.add_argument("--decisions-sha256", help="trusted digest of the decision file")
    scan = commands.add_parser("scan-python", help="parse selected Python sources in the current checkout")
    selection = commands.add_parser("scan", help="collect or reuse selected Bash, Python and Rust syntax")
    selection.add_argument("--baseline", type=Path, help="previous detailed scan for this selection")
    selection.add_argument("--baseline-sha256", help="trusted digest of the complete previous scan")
    selection.add_argument("--shfmt", type=Path, help="executable matching the repository shfmt pin")
    selection.add_argument("--rust-parser", type=Path, help="reviewed frozen build of review-rust")
    selection.add_argument("--rust-parser-sha256", help="trusted executable digest from that build")
    selection.add_argument("--metrics", action="store_true", help="measure the scan before JSON serialization")
    selection.add_argument("--python-complexity", action="store_true",
                           help="measure each named Python function using optional Radon under -I")
    for subcommand in (query, scan, selection):
        subcommand.add_argument("--details", action="store_true",
                                help="include source records or, with --queue, pending IDs in displayed groups")
        subcommand.add_argument("files", nargs="+", help="exact repository-relative paths")
    args = parser.parse_args(argv)
    try:
        if args.action == "scan":
            wall = time.monotonic_ns()
            cpu = time.process_time_ns()
            result = scan_selection(args)
            if args.metrics:
                children = resource.getrusage(resource.RUSAGE_CHILDREN)
                result["metrics"] = {
                    "wall_ns": time.monotonic_ns() - wall,
                    "driver_cpu_ns": time.process_time_ns() - cpu,
                    "child_cpu_seconds": children.ru_utime + children.ru_stime,
                    "driver_peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                    "largest_child_peak_rss_kib": children.ru_maxrss,
                }
        elif args.action == "scan-python":
            result = scan_python(args.files, args.details)
        else:
            result = query_register(args)
        # Assemble before writing. A refusal on the last file must not publish
        # an apparently usable partial report for preceding files.
        emit_report(result)
    except (OSError, sqlite3.Error, ValueError, SyntaxError, RecursionError) as error:
        return report_error(error)
    return 0


if __name__ == "__main__":
    sys.exit(main())
