# SPDX-License-Identifier: MIT
"""yt-dlp-aria2-downloader-gui: scripts/review/review-bash.py.

Collect Bash source positions from the repository-pinned shfmt parser. The
caller owns and verifies its executable descriptor. Source words and origins
describe syntax before expansion, function lookup, redirection or execution.
"""

from bisect import bisect_right
import json
import os
import re
import selectors
import stat
import subprocess
import time


MAX_SOURCE_BYTES = 16 * 1024 * 1024
MAX_TREE_BYTES = 64 * 1024 * 1024
PARSER_SECONDS = 30
INTERPRETER_PREFIXES = {
    "bash": ("--noprofile", "--norc"),
    "sh": (),
    "python": ("-I", "-B", "-IB", "-BI"),
    "python3": ("-I", "-B", "-IB", "-BI"),
}


class BashScanError(ValueError):
    """A fixed diagnostic from the parser or the source-coordinate check."""


def parse_image(source, parser_fd):
    """Bound the input, output and elapsed time of the already verified parser."""
    if type(parser_fd) is not int or parser_fd < 3:
        raise BashScanError("invalid verified Bash parser descriptor")
    executable = f"/proc/self/fd/{parser_fd}"
    output = bytearray()
    sent = 0
    deadline = time.monotonic() + PARSER_SECONDS
    try:
        if not stat.S_ISREG(os.fstat(parser_fd).st_mode):
            raise BashScanError("invalid verified Bash parser descriptor")
        child = subprocess.Popen(
            [executable, "-ln", "bash", "--to-json"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, cwd="/", env={"LC_ALL": "C"}, pass_fds=(parser_fd,),
        )
    except OSError:
        raise BashScanError("cannot execute the verified Bash parser") from None

    with child:
        assert child.stdin is not None and child.stdout is not None
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(child.stdout, selectors.EVENT_READ)
                if source:
                    os.set_blocking(child.stdin.fileno(), False)
                    selector.register(child.stdin, selectors.EVENT_WRITE)
                else:
                    child.stdin.close()
                while selector.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not (ready := selector.select(remaining)):
                        raise BashScanError("Bash parser timed out")
                    for key, _events in ready:
                        if key.fileobj is child.stdin:
                            try:
                                sent += os.write(key.fd, memoryview(source)[sent:sent + 65536])
                            except BlockingIOError:
                                continue
                            except BrokenPipeError:
                                pass
                            else:
                                if sent < len(source):
                                    continue
                            selector.unregister(key.fileobj)
                            child.stdin.close()
                        else:
                            chunk = os.read(key.fd, 65536)
                            if chunk:
                                if len(output) + len(chunk) > MAX_TREE_BYTES:
                                    raise BashScanError("Bash parser output exceeds the size limit")
                                output.extend(chunk)
                            else:
                                selector.unregister(key.fileobj)
                status = child.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            raise BashScanError("Bash parser timed out") from None
        except OSError:
            raise BashScanError("cannot communicate with the Bash parser") from None
        finally:
            if child.poll() is None:
                child.kill()
    if status != 0:
        raise BashScanError("shfmt refused the Bash source")
    if sent != len(source):
        raise BashScanError("Bash parser closed the input pipe early")

    def unique_fields(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise BashScanError("duplicate Bash syntax field")
        return fields

    try:
        return json.loads(output.decode("utf-8"), object_pairs_hook=unique_fields)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise BashScanError("invalid Bash parser JSON") from None


class BashSource:
    """Map shfmt byte offsets to the same end-exclusive spans used by Python."""

    def __init__(self, source):
        self.raw = source
        self.starts = [0, *(match.end() for match in re.finditer(b"\n", source))]

    def position(self, data):
        if not isinstance(data, dict):
            raise BashScanError("invalid Bash source position")
        offset = data.get("Offset")
        if type(offset) is not int or not 0 <= offset <= len(self.raw):
            raise BashScanError("invalid Bash source offset")
        if offset < len(self.raw) and self.raw[offset] & 0xC0 == 0x80:
            raise BashScanError("Bash position splits a UTF-8 character")
        line = bisect_right(self.starts, offset)
        column = offset - self.starts[line - 1]
        if (type(data.get("Line")) is not int or type(data.get("Col")) is not int
                or data["Line"] != line or data["Col"] != column + 1):
            raise BashScanError("inconsistent Bash source coordinates")
        return offset, line, column

    def span(self, node):
        if not isinstance(node, dict):
            raise BashScanError("invalid Bash syntax node")
        start, l1, c1 = self.position(node.get("Pos"))
        end, l2, c2 = self.position(node.get("End"))
        if end < start:
            raise BashScanError("reversed Bash source span")
        return [l1, c1, l2, c2]

    def spelling(self, location):
        start = self.starts[location[0] - 1] + location[1]
        end = self.starts[location[2] - 1] + location[3]
        return self.raw[start:end].decode("utf-8")

    def word(self, node):
        """Recognize only words whose literal value follows without expansion."""
        location = self.span(node)
        spelling = self.spelling(location)
        parts = node.get("Parts")
        if not isinstance(parts, list) or not parts:
            raise BashScanError("invalid Bash word parts")
        values = []
        cursor = location[:2]
        for part in parts:
            if not isinstance(part, dict):
                raise BashScanError("invalid Bash word part")
            form = part.get("Type")
            if form not in ("Lit", "SglQuoted", "DblQuoted", "ParamExp", "CmdSubst", "ArithmExp",
                            "ProcSubst", "ExtGlob", "BraceExp"):
                raise BashScanError("unsupported Bash word part")
            part_span = self.span(part)
            start, end = part_span[:2], part_span[2:]
            if start < cursor or start == end or end > location[2:]:
                raise BashScanError("invalid Bash word part order or span")
            # shfmt may omit physical line continuations between lexical parts.
            # Never let a missing expansion turn a computed target into a literal.
            if start != cursor and self.spelling(cursor + start).replace("\\\n", ""):
                raise BashScanError("incomplete Bash word parts")
            cursor = end
            # A dynamic part makes the entire word unresolved. Later parts
            # still require valid parser provenance and physical coordinates.
            if values is None:
                continue
            token = spelling if part_span == location else self.spelling(part_span)
            if form == "Lit" and re.fullmatch(r"[\w./:@%+=,-]+", token):
                values.append(token)
            elif form == "SglQuoted" and token.startswith("'") and token.endswith("'"):
                values.append(token[1:-1])
            elif (form == "DblQuoted" and token.startswith('"') and token.endswith('"')
                  and not any(ch in token[1:-1] for ch in '\\$`')):
                values.append(token[1:-1])
            else:
                values = None
        if cursor != location[2:] and self.spelling(cursor + location[2:]).replace("\\\n", ""):
            raise BashScanError("incomplete Bash word parts")
        return {"span": location, "source": spelling, "kind": "literal" if values is not None else "unresolved",
                "literal": "".join(values) if values is not None else None}


def exit_candidate(command, operands):
    """Keep the possible target of one literal dispatch, excluding lookup options."""
    if command not in ("command", "builtin"):
        return command
    words = (operand["literal"] for operand in operands)
    for word in words:
        if word == "--":
            return next(words, None)
        if command == "command" and word and re.fullmatch("-p+", word):
            continue
        # A query (-v/-V), unknown option or expansion cannot establish an exit.
        return word
    return None


def command_boundary(command, operands):
    """Return possible external or deferred input; never interpret its text."""
    if command in (".", "source", "eval", "trap"):
        return {"kind": command, "scope": "external or deferred syntax, not recursively indexed"}
    if command in ("exec", "command", "builtin", "env"):
        return {"kind": "dispatch", "scope": "callee lookup or execution depends on the wrapper and its options"}
    program = command.rsplit("/", 1)[-1] if command else None
    if program not in INTERPRETER_PREFIXES:
        return None
    boundary = {"kind": "interpreter", "scope": "possible interpreter input; executable identity unresolved"}
    # Other flag grammars may consume the following word. Stop as soon as the
    # preceding simple options no longer establish the identity of -c's value.
    for index, operand in enumerate(operands):
        value = operand["literal"]
        if value == "-c" and index + 1 < len(operands):
            boundary["inline_source"] = operands[index + 1]["span"]
            break
        if value not in INTERPRETER_PREFIXES[program]:
            break
    return boundary


INITIAL_FLOW = ("direct", None, frozenset())


def guard_shape(command):
    """Keep assignment status separate from the status of an invoked command."""
    kind = command.get("Type")
    if kind == "CallExpr":
        return "call" if command.get("Args") else "assignment"
    return {"TestClause": "test", "ArithmCmd": "arithmetic"}.get(kind, "compound")


def nested_flags(guard, flags):
    """Keep operator-only and negation markers local to the nearest guard."""
    if guard == "direct":
        return flags
    return (flags - {"operator-only", "negated-guard"}) | {"nested"}


def binary_flow(view, node, edge, flow):
    """Keep the tested status apart from the command run because of that status."""
    offset, line, column = view.position(node.get("OpPos"))
    op = view.raw[offset:offset + 2]
    guard, origin, flags = flow
    if op in (b"&&", b"||"):
        condition = "and" if op == b"&&" else "or"
        if edge == "X":
            return guard, origin, flags | {"status-" + condition}
        left = node.get("X")
        span = view.span(left)
        flags = nested_flags(guard, flags)
        # A deferred heredoc can end after the right-hand command. Keep
        # the operator as an anchor rather than inventing a contiguous guard.
        if span[2:] > [line, column]:
            span = [line, column, line, column + 2]
            flags = flags | {"operator-only"}
        if left.get("Negated"):
            flags = flags | {"negated-guard"}
        return condition + "-" + guard_shape(left.get("Cmd") or {}), span, flags
    if op.startswith(b"|"):
        return guard, origin, flags | {"pipe-left" if edge == "X" else "pipe-right"}
    raise BashScanError("invalid Bash command operator")


def child_flow(view, node, edge, flow):
    """Track lexical context only. Outer callers and runtime shell options remain open."""
    kind = node.get("Type")
    if kind == "BinaryCmd" and edge in ("X", "Y"):
        return binary_flow(view, node, edge, flow)
    guard, origin, flags = flow
    if kind in ("Subshell", "CmdSubst", "ProcSubst", "CoprocClause", "TimeClause"):
        flags = flags | {kind}
    if "Cmd" in node:
        flags = flags.union(k for k in ("Background", "Negated", "Redirs") if node.get(k))
    if kind in ("WhileClause", "ForClause"):
        flags = flags | {"loop"}
    # shfmt encodes an elif as a concrete Else node without a Type tag.
    conditional = kind == "IfClause" or (kind is None and "ThenPos" in node and "Cond" in node)
    if edge == "Cond" and (conditional or kind == "WhileClause"):
        flags = flags | {"condition"}
    if conditional and edge in ("Then", "Else") and node.get("Cond"):
        parts = node["Cond"]
        label = edge
    elif edge == "Stmts" and node.get("Patterns"):
        parts = node["Patterns"]
        label = "case"
    else:
        return guard, origin, flags
    if not isinstance(parts, list):
        raise BashScanError("invalid Bash condition list")
    return label, [*view.span(parts[0])[:2], *view.span(parts[-1])[2:]], nested_flags(guard, flags)


def scan_bash(source: bytes, parser_fd: int) -> dict:
    """Index a UTF-8 Bash source; the caller retains ownership of parser_fd."""
    if not isinstance(source, bytes):
        raise BashScanError("Bash source must be bytes")
    if len(source) > MAX_SOURCE_BYTES:
        raise BashScanError("Bash source exceeds the size limit")
    if b"\x00" in source:
        raise BashScanError("Bash source contains a NUL byte")
    try:
        source.decode("utf-8")
    except UnicodeDecodeError:
        raise BashScanError("Bash source is not UTF-8") from None
    tree = parse_image(source, parser_fd)
    if not isinstance(tree, dict) or tree.get("Type") != "File":
        raise BashScanError("invalid Bash parser root")
    statements = tree.get("Stmts", [])
    if not isinstance(statements, list) or not all(isinstance(item, dict) for item in statements):
        raise BashScanError("invalid Bash statement list")
    if not statements:
        without_comments = re.sub(rb"(?m)^[ \t]*#[^\n]*", b"", source)
        if without_comments.replace(b"\\\n", b"").strip(b" \t\r\n"):
            raise BashScanError("Bash parser returned no statements for source code")

    view = BashSource(source)
    declarations, sites, exits, boundaries = [], [], [], []
    work = [(tree, None, INITIAL_FLOW)]
    while work:
        node, owner, flow = work.pop()
        if isinstance(node, list):
            work.extend((item, owner, flow) for item in reversed(node))
            continue
        if not isinstance(node, dict):
            continue
        if "Stmts" in node:
            if not isinstance(node["Stmts"], list) or not all(
                isinstance(stmt, dict) and ("Cmd" in stmt or stmt.get("Redirs")) for stmt in node["Stmts"]
            ):
                raise BashScanError("invalid Bash statement structure")
        if "Cmd" in node and (not isinstance(node["Cmd"], dict) or node["Cmd"].get("Type") not in
                              ("CallExpr", "IfClause", "WhileClause", "ForClause", "CaseClause", "Block", "Subshell",
                               "BinaryCmd", "FuncDecl", "ArithmCmd", "TestClause", "DeclClause", "LetClause",
                               "TimeClause", "CoprocClause", "TestDecl")):
            raise BashScanError("unsupported Bash command structure")
        form = node.get("Type")
        if form == "FuncDecl":
            name_node = node.get("Name")
            body = node.get("Body")
            if (not isinstance(name_node, dict) or not isinstance(name_node.get("Value"), str)
                    or not isinstance(body, dict) or "Cmd" not in body):
                raise BashScanError("invalid Bash function declaration")
            name = name_node["Value"]
            loc = view.span(node)
            if not name or name != view.spelling(view.span(name_node)):
                raise BashScanError("invalid Bash function name")
            ident = f"{name}@{loc[0]}:{loc[1]}"
            declarations.append({"id": ident, "parent": owner, "kind": form, "name": name, "span": loc})
            # A condition on a definition does not guard subsequent invocations.
            work.append((body, ident, INITIAL_FLOW))
            continue
        if form == "CallExpr":
            args = node.get("Args", [])
            if not isinstance(args, list) or (not args and not node.get("Assigns")):
                raise BashScanError("invalid Bash command words")
            if args:
                words = [view.word(w) for w in args]
                target, *operands = words
                loc = view.span(node)
                sites.append({"owner": owner, "kind": form,
                              "flow": [flow[0], flow[1], sorted(flow[2])],
                              "span": loc, "callee": target["span"],
                              "command": target, "operands": operands})
                command = target["literal"]
                exit_word = exit_candidate(command, operands)
                if exit_word in ("return", "exit"):
                    exits.append({"owner": owner, "kind": exit_word, "span": loc})
                boundary = command_boundary(command, operands)
                if boundary:
                    boundaries.append({"owner": owner, "span": loc, **boundary})
        if form == "DeclClause":
            # Declaration builtins have assignment operands with their own
            # shell grammar. Their strings are not a post-expansion argv.
            loc = view.span(node)
            head = view.span(node.get("Variant"))
            command = view.spelling(head)
            args = node.get("Args", [])
            if command not in ("declare", "local", "export", "readonly", "typeset", "nameref") or not isinstance(args, list):
                raise BashScanError("invalid Bash declaration command")
            operands = []
            for arg in args:
                pos = view.span(arg)
                operands.append({"kind": "declaration-operand", "span": pos, "source": view.spelling(pos), "literal": None})
            sites.append({"owner": owner, "kind": form, "flow": [flow[0], flow[1], sorted(flow[2])],
                          "span": loc, "callee": head,
                          "command": {"kind": "literal", "literal": command, "source": command, "span": head},
                          "operands": operands})
        if form in ("LetClause", "ArithmCmd", "TestClause", "TimeClause", "CoprocClause"):
            boundaries.append({"owner": owner, "kind": form, "span": view.span(node),
                               "scope": "compound shell syntax; nested command expressions are indexed separately"})
        if "Word" in node and "OpPos" in node:
            offset, _, _ = view.position(node["OpPos"])
            operator = view.raw[offset:offset + 3]
            if operator.startswith(b"<<") and not operator.startswith(b"<<<"):
                redirection = {"owner": owner, "kind": "heredoc", "span": view.span(node),
                               "delimiter": view.span(node["Word"]), "body": None,
                               "scope": "input text; shell expansions parsed by shfmt remain in their lexical scope"}
                if node.get("Hdoc") is not None:
                    redirection["body"] = view.span(node["Hdoc"])
                boundaries.append(redirection)
            elif operator.startswith(b"<<<"):
                boundaries.append({"owner": owner, "kind": "here-string", "span": view.span(node),
                                   "input": view.span(node["Word"]), "scope": "expanded input word"})
            elif operator.startswith((b">", b"&>")):
                boundaries.append({"owner": owner, "kind": "output-redirection", "span": view.span(node),
                                   "destination": view.span(node["Word"]),
                                   "scope": "output destination; generated content not established"})
        work.extend((value, owner, child_flow(view, node, key, flow))
                    for key, value in reversed(node.items())
                    if key not in ("Pos", "End") and isinstance(value, (dict, list)))
    return {"declarations": declarations, "sites": sites, "exits": exits, "boundaries": boundaries}
