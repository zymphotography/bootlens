"""Parser for the subset of the mkifs build-file format BootLens needs.

This is deliberately a tolerant, line-oriented parser, not a reimplementation
of mkifs.  It understands:

* attribute blocks: ``[perms=0755 uid=0 gid=0 type=link +session]``
* bootstrap blocks (``[virtual=...] <any-name> = { ... }``) and script
  blocks (``[+script] <any-name> = { ... }``; multiple script blocks are
  concatenated in order, as mkifs does)
* global attribute lines: an attribute block alone on a line
  (``[uid=0 perms=0755]``, ``[+dupignore]``) applies to all subsequent
  entries until changed, per mkifs semantics
* file / link / directory entries: ``[attrs] target = source``,
  ``[attrs] target=source`` and bare ``[attrs] target``
* inline-data entries ``target = { ... }`` (contents skipped, braces counted)
* script commands, including environment assignments, a trailing ``&``
  for background commands, ``waitfor <path> [timeout]`` /
  ``waitfor [timeout] <path>`` and ``reopen [[timeout] <path>]``

Constructs BootLens cannot model faithfully -- ``[+include]`` of another
build file, an explicit ``[prefix=...]``, an external (non-inline)
``[+script]`` file -- are recorded in ``BuildFile.parse_warnings`` so the
analyzer can report them explicitly instead of silently claiming the
file is clean.  Anything else unrecognised is preserved as a raw
entry/command rather than raising, so analysis of a real BSP build file
degrades gracefully.
"""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field


@dataclass
class Entry:
    """One image entry (file, link, directory, inline data, ...)."""

    target: str
    source: str | None
    attrs: dict[str, str]
    flags: list[str]  # e.g. ["+session", "+compress"]
    line: int
    raw: str

    @property
    def kind(self) -> str:
        return self.attrs.get("type", "file")

    def to_dict(self) -> dict:
        return {
            "target": self.target,
            "source": self.source,
            "attrs": dict(self.attrs),
            "flags": list(self.flags),
            "type": self.kind,
            "line": self.line,
        }


@dataclass
class Command:
    """One command from the .bootstrap or .script block, in order."""

    index: int  # position within its block (script order matters)
    raw: str
    name: str  # basename of argv[0] after env assignments
    args: list[str]
    env: dict[str, str]
    background: bool
    session: bool
    attrs: dict[str, str]
    flags: list[str]
    line: int
    block: str  # "bootstrap" or "script"

    @property
    def sync_target(self) -> str | None:
        """Path this command synchronously waits for, if any.

        Both ``waitfor`` and ``reopen`` block the script until the path
        appears (default timeout 5.0s), so both count as synchronization
        confirmation.  Accepted forms: ``waitfor <path> [timeout]``,
        ``waitfor [timeout] <path>`` (the script-file internal-command
        order), ``reopen <path>`` and ``reopen <timeout> <path>``.
        A bare ``reopen`` waits for nothing.
        """
        if self.name not in ("waitfor", "reopen") or not self.args:
            return None
        for arg in self.args:
            if arg.startswith("/"):
                return arg
        return self.args[0] if self.name == "waitfor" else None

    @property
    def sync_timeout(self) -> float | None:
        """Explicit timeout in seconds, or None (meaning the 5.0s default)."""
        if self.name not in ("waitfor", "reopen"):
            return None
        for arg in self.args:
            if arg.startswith("/"):
                continue
            try:
                return float(arg)
            except ValueError:
                continue
        return None

    @property
    def waitfor_target(self) -> str | None:
        return self.sync_target if self.name == "waitfor" else None

    @property
    def waitfor_timeout(self) -> float | None:
        return self.sync_timeout if self.name == "waitfor" else None

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "raw": self.raw,
            "name": self.name,
            "args": list(self.args),
            "env": dict(self.env),
            "background": self.background,
            "session": self.session,
            "attrs": dict(self.attrs),
            "flags": list(self.flags),
            "line": self.line,
            "block": self.block,
            "waitfor_target": self.waitfor_target,
            "waitfor_timeout": self.waitfor_timeout,
            "sync_target": self.sync_target,
            "sync_timeout": self.sync_timeout,
        }


@dataclass
class BuildFile:
    path: str
    entries: list[Entry] = field(default_factory=list)
    bootstrap: list[Command] = field(default_factory=list)
    script: list[Command] = field(default_factory=list)
    unparsed: list[dict] = field(default_factory=list)
    # Constructs mkifs understands but BootLens does not model (e.g.
    # [+include], [prefix=...]).  The analyzer turns each into a finding
    # so such a file is never reported clean by omission.
    parse_warnings: list[dict] = field(default_factory=list)

    @property
    def all_commands(self) -> list[Command]:
        return self.bootstrap + self.script


_ATTR_RE = re.compile(r"^\[([^\]]*)\]\s*(.*)$")
_ENV_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$")
# Inline block header: any filename (mkifs script/bootstrap names are
# arbitrary), e.g. `.bootstrap = {`, `boot = {`, `.altinit = {`.
_BLOCK_RE = re.compile(r"^([^\s=]+)\s*=\s*\{\s*$")


def _parse_attrs_full(
        text: str) -> tuple[dict[str, str], list[str], set[str]]:
    """Parse ``[...]`` contents; also return conditional (``?``) keys.

    A ``?`` prefix (``?+bigendian``, ``?uid=0``) makes the setting
    conditional: mkifs applies it only if it has not already been set.
    The returned conditional set holds attribute keys and flag bases.
    """
    attrs: dict[str, str] = {}
    flags: list[str] = []
    conditional: set[str] = set()
    for tok in text.split():
        if tok.startswith("?") and len(tok) > 1:
            conditional.add(tok[1:].lstrip("+-").partition("=")[0])
            tok = tok[1:]
        if tok.startswith(("+", "-")) and "=" not in tok:
            flags.append(tok)
        elif "=" in tok:
            key, _, value = tok.partition("=")
            attrs[key.strip()] = value.strip()
        else:
            flags.append(tok)
    return attrs, flags, conditional


def parse_attrs(text: str) -> tuple[dict[str, str], list[str]]:
    """Parse the inside of an ``[...]`` attribute block."""
    attrs, flags, _ = _parse_attrs_full(text)
    return attrs, flags


def _merge_flags(base: list[str], extra: list[str],
                 conditional: set[str] | None = None) -> list[str]:
    """Merge boolean flags; ``+x``/``-x`` cancel each other, last wins."""
    merged: dict[str, str] = {}
    order: list[str] = []
    for flag in list(base) + list(extra):
        key = flag.lstrip("+-")
        if (conditional and flag in extra and key in conditional
                and key in merged):
            continue
        if key not in merged:
            order.append(key)
        merged[key] = flag
    return [merged[key] for key in order]


def _flag_on(flags: list[str], name: str) -> bool:
    return f"+{name}" in flags and f"-{name}" not in flags


def _split_attrs(line: str) -> tuple[dict[str, str], list[str], str]:
    attrs, flags, _cond, rest = _split_attrs_full(line)
    return attrs, flags, rest


def _split_attrs_full(
        line: str) -> tuple[dict[str, str], list[str], set[str], str]:
    m = _ATTR_RE.match(line)
    if not m:
        return {}, [], set(), line
    attrs, flags, conditional = _parse_attrs_full(m.group(1))
    return attrs, flags, conditional, m.group(2).strip()


def _strip_comment(line: str) -> str:
    """Drop a ``#`` comment that is outside quotes and starts a word."""
    in_single = in_double = False
    for i, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if i == 0 or line[i - 1] in " \t":
                return line[:i].rstrip()
    return line


def _tokens(text: str) -> list[str]:
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def parse_command(raw: str, index: int, line: int, block: str) -> Command:
    attrs, flags, rest = _split_attrs(raw.strip())
    background = False
    # A trailing '&' (but not '&&') backgrounds the command in a script.
    if rest.endswith("&") and not rest.endswith("&&"):
        background = True
        rest = rest[:-1].rstrip()
    tokens = _tokens(rest)
    env: dict[str, str] = {}
    while tokens and _ENV_RE.match(tokens[0]) and "/" not in tokens[0].split("=")[0]:
        m = _ENV_RE.match(tokens.pop(0))
        assert m is not None
        env[m.group(1)] = m.group(2)
    if tokens and tokens[0] == "exec":
        tokens = tokens[1:]
    name = tokens[0].rsplit("/", 1)[-1] if tokens else ""
    args = tokens[1:] if tokens else []
    session = "+session" in flags or attrs.get("session") in ("1", "true", "yes")
    return Command(
        index=index, raw=raw.strip(), name=name, args=args, env=env,
        background=background, session=session, attrs=attrs, flags=flags,
        line=line, block=block,
    )


def _logical_lines(text: str) -> list[tuple[int, str]]:
    """Join backslash continuations, keeping the first line number."""
    out: list[tuple[int, str]] = []
    buf: str | None = None
    start = 0
    for lineno, physical in enumerate(text.splitlines(), start=1):
        if buf is None:
            buf, start = physical, lineno
        else:
            buf += physical
        if buf.rstrip().endswith("\\") and not buf.rstrip().endswith("\\\\"):
            buf = buf.rstrip()[:-1] + " "
            continue
        out.append((start, buf))
        buf = None
    if buf is not None:
        out.append((start, buf))
    return out


def parse_build_text(text: str, path: str = "<memory>") -> BuildFile:
    build = BuildFile(path=path)
    lines = _logical_lines(text)
    # mkifs global attributes: a [...] block alone on a line modifies all
    # subsequent entries until changed (e.g. [uid=0 perms=0755],
    # [+dupignore], [+include] ... [-include]).
    global_attrs: dict[str, str] = {}
    global_flags: list[str] = []
    i = 0
    while i < len(lines):
        lineno, physical = lines[i]
        i += 1
        line = _strip_comment(physical).strip()
        if not line:
            continue
        attrs, flags, conditional, rest = _split_attrs_full(line)
        has_attr_block = line.startswith("[")

        def warn(message: str) -> None:
            build.parse_warnings.append(
                {"line": lineno, "raw": line, "message": message})

        if "prefix" in attrs:
            warn(f"[prefix={attrs['prefix']}] is not modelled by "
                 f"BootLens: target paths of bare entries under this "
                 f"prefix may differ from those analyzed; verify "
                 f"duplicate/provider results against mkifs output")

        # Global attribute line: attributes with no file specification.
        if has_attr_block and not rest:
            for key, value in attrs.items():
                if key in conditional and key in global_attrs:
                    continue
                global_attrs[key] = value
            global_flags = _merge_flags(global_flags, flags, conditional)
            continue

        effective_attrs = {**global_attrs, **attrs}
        effective_flags = _merge_flags(global_flags, flags, conditional)

        # [+include] <buildfile>: mkifs splices another build file in
        # here.  BootLens does not follow includes, so say so loudly
        # instead of analyzing only part of the image as if it were all.
        if _flag_on(effective_flags, "include"):
            warn(f"[+include] {rest} is not followed by BootLens: "
                 f"entries and script commands from the included build "
                 f"file are NOT analyzed; analyze the fully expanded "
                 f"build file or check the include manually")
            continue

        block_match = _BLOCK_RE.match(rest)
        if block_match:
            name = block_match.group(1)
            bare = name.lstrip(".")
            body, i = _read_block(lines, i)
            if "virtual" in attrs or bare == "bootstrap":
                block = "bootstrap"
            elif _flag_on(effective_flags, "script") or bare == "script":
                # Script filenames are arbitrary in mkifs; multiple
                # [+script] blocks concatenate in file order.
                block = "script"
            else:
                block = None
            if block is not None:
                commands = [
                    parse_command(raw, idx, ln, block)
                    for idx, (ln, raw) in enumerate(body)
                ]
                getattr(build, block).extend(commands)
            else:
                # Inline-data entry: contents are data, not commands.
                build.entries.append(Entry(
                    target=name, source=None,
                    attrs={**effective_attrs,
                           "type": effective_attrs.get("type", "inline")},
                    flags=effective_flags, line=lineno, raw=line))
            continue

        if _flag_on(effective_flags, "script"):
            warn(f"[+script] {rest} is an external script file: its "
                 f"commands are NOT analyzed by BootLens; inline the "
                 f"script or check it manually")
            continue

        entry = _parse_entry(rest, effective_attrs, effective_flags,
                             lineno, line)
        if entry is not None:
            build.entries.append(entry)
        else:
            build.unparsed.append({"line": lineno, "raw": line})
    # Re-index commands so index is the true order within each block even
    # if a build file contains more than one such block.
    for block in (build.bootstrap, build.script):
        for idx, cmd in enumerate(block):
            cmd.index = idx
    return build


def _read_block(lines: list[tuple[int, str]], i: int) -> tuple[list[tuple[int, str]], int]:
    """Read until the matching ``}``; returns (body lines, next index)."""
    body: list[tuple[int, str]] = []
    depth = 1
    while i < len(lines):
        lineno, physical = lines[i]
        i += 1
        stripped = _strip_comment(physical).strip()
        depth += stripped.count("{") - stripped.count("}")
        if depth <= 0:
            break
        if stripped:
            body.append((lineno, stripped))
    return body, i


def _parse_entry(rest: str, attrs: dict, flags: list, lineno: int, raw: str) -> Entry | None:
    if not rest:
        return None
    if "=" in rest:
        target, _, source = rest.partition("=")
        target, source = target.strip(), source.strip()
        # A source may carry trailing arguments in some build files; the
        # first token is the file, the rest is preserved in raw only.
        source = source.split()[0] if source else None
        if not target or " " in target:
            return None
        return Entry(target=target, source=source, attrs=attrs, flags=flags,
                     line=lineno, raw=raw)
    tokens = rest.split()
    if len(tokens) == 1:
        return Entry(target=tokens[0], source=None, attrs=attrs, flags=flags,
                     line=lineno, raw=raw)
    return None


def parse_build_file(path: str) -> BuildFile:
    with open(path, encoding="utf-8", errors="replace") as fh:
        return parse_build_text(fh.read(), path=path)


def normalize_target(target: str) -> str:
    """``etc/passwd`` and ``/etc/passwd`` are the same image path."""
    t = target.strip()
    if not t.startswith("/"):
        t = "/" + t
    while "//" in t:
        t = t.replace("//", "/")
    return t.rstrip("/") or "/"
