# SPDX-License-Identifier: MIT
"""yt-dlp-aria2-downloader-gui: scripts/review-contracts.py.

Read a batch of source files from a frozen, independently identified audit
register. Return recorded declarations and call expressions for further review.
"""

import argparse
import ast
from contextlib import closing
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys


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
        if len(data) > limit:
            raise RegisterError("input file exceeds size limit")
        return data


def span(node):
    """Return one-based lines and zero-based UTF-8 byte columns (end exclusive)."""
    return [node.lineno, node.col_offset, node.end_lineno, node.end_col_offset]


class PythonSites(ast.NodeVisitor):
    """Record lexical owners and source coordinates without importing the module."""

    def __init__(self):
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
    result = json.loads(value, parse_constant=finite_number, parse_float=finite_number)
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


def read_register(database, digest, commit, tree, files, details=False):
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
        for row in declarations:
            entry = dict(row)
            name = entry.pop("fichier")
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
        for row in sites:
            entry = dict(row)
            name = entry.pop("fichier")
            validate_record(entry, identifiers, ("porteur", "cible_textuelle"), ("auxiliaire", "supplement"))
            if entry["usage"] is not None and not isinstance(entry["usage"], str):
                raise RegisterError("invalid recorded use")
            operands = json_field(entry["operandes"], list)
            if not isinstance(operands, list) or not all(isinstance(arg, str) for arg in operands):
                raise RegisterError("invalid source operands in register")
            entry["operandes"] = operands
            entry["flux"] = json_field(entry["flux"], dict)
            result[name]["auxiliary_sites" if entry["auxiliaire"] else "ordinary_sites"] += 1
            if details:
                records[name]["sites"].append(entry)

    counters = ("indexed_declarations", "additional_declarations", "ordinary_sites", "auxiliary_sites")
    if any(not any(entry[key] for key in counters) for entry in result.values()):
        raise RegisterError("no inventory rows for a requested path")
    files_report = {name: {**counts, **records.get(name, {})} for name, counts in result.items()}
    return {"schema": 1, "commit": commit, "tree": tree, "register_sha256": digest,
            "evidence": "recorded-syntax", "files": files_report}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    query = commands.add_parser("query", help="read a frozen Bash, Python or Rust register")
    query.add_argument("--register", type=Path, required=True)
    query.add_argument("--sha256", required=True, help="trusted digest of the closed register")
    query.add_argument("--commit", required=True, help="full commit ID of the reviewed checkout")
    query.add_argument("--tree", required=True, help="full tree ID of the reviewed checkout")
    scan = commands.add_parser("scan-python", help="parse selected Python sources in the current checkout")
    for subcommand in (query, scan):
        subcommand.add_argument("--details", action="store_true", help="include individual source records")
        subcommand.add_argument("files", nargs="+", help="exact repository-relative paths")
    args = parser.parse_args(argv)
    try:
        if args.action == "scan-python":
            result = scan_python(args.files, args.details)
        else:
            result = read_register(args.register, args.sha256, args.commit, args.tree, args.files, args.details)
        # Assemble before writing. A refusal on the last file must not publish
        # an apparently usable partial report for preceding files.
        print(json.dumps(result, ensure_ascii=True, separators=(",", ":"), allow_nan=False))
    except (OSError, sqlite3.Error, ValueError, SyntaxError, RecursionError) as error:
        message = str(error) if isinstance(error, RegisterError) else "cannot read or export contract inventory"
        print(f"Error: {message}.", file=sys.stderr)
        return 65
    return 0


if __name__ == "__main__":
    sys.exit(main())
