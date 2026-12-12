"""Dependency graph, race rules (BL001-BL010) and boot-timeline simulation.

The service knowledge below is a *known-service mapping*: a conservative,
hand-maintained table of which namespace paths well-known QNX services
publish and which paths they need.  It is labelled as such in every report
because the exact device names a driver creates depend on its options and
on the BSP; BootLens never claims the mapping is exhaustive.
"""
from __future__ import annotations

import fnmatch
import math
import re
from dataclasses import dataclass, field

from .parser import BuildFile, Command, normalize_target

MAPPING_NOTE = (
    "known-service mapping (conservative, hand-maintained): paths a service "
    "is known to publish/need; exact names depend on driver options and BSP, "
    "verify against your SDP/BSP documentation"
)

# provides: (path, match) where match is "exact" or "prefix"
# depends:  namespace paths that must be ready before the service starts
@dataclass(frozen=True)
class ServiceInfo:
    provides: tuple[tuple[str, str], ...] = ()
    depends: tuple[str, ...] = ()
    category: str = "service"


KNOWN_SERVICES: dict[str, ServiceInfo] = {
    "slogger2": ServiceInfo(
        (("/dev/slog2", "exact"), ("/dev/slog", "exact")), category="logging"),
    "pci-server": ServiceInfo((("/dev/pci", "prefix"),), category="pci"),
    "pipe": ServiceInfo((("/dev/pipe", "prefix"),), category="ipc"),
    "io-sock": ServiceInfo((("/dev/socket", "prefix"),), category="network"),
    "io-pkt": ServiceInfo((("/dev/socket", "prefix"),), category="network (legacy)"),
    "io-pkt-v4": ServiceInfo((("/dev/socket", "prefix"),), category="network (legacy)"),
    "io-pkt-v6-hc": ServiceInfo((("/dev/socket", "prefix"),), category="network (legacy)"),
    "qnet": ServiceInfo((("/net", "prefix"),), ("/dev/socket",), "network"),
    "sshd": ServiceInfo((), ("/dev/socket",), "network"),
    "dhcpcd": ServiceInfo((), ("/dev/socket",), "network"),
    "inetd": ServiceInfo((), ("/dev/socket",), "network"),
    "ftpd": ServiceInfo((), ("/dev/socket",), "network"),
    "telnetd": ServiceInfo((), ("/dev/socket",), "network"),
    "nfsd": ServiceInfo((), ("/dev/socket",), "network"),
    "rpcbind": ServiceInfo((), ("/dev/socket",), "network"),
    "mqueue": ServiceInfo((("/dev/mqueue", "prefix"),), category="ipc"),
    "random": ServiceInfo(
        (("/dev/random", "exact"), ("/dev/urandom", "exact")), category="entropy"),
    "io-usb-otg": ServiceInfo((("/dev/usb", "prefix"),), category="usb"),
    "io-usb": ServiceInfo((("/dev/usb", "prefix"),), category="usb"),
    "io-audio": ServiceInfo((("/dev/snd", "prefix"),), category="audio"),
    "screen": ServiceInfo((("/dev/screen", "prefix"),), category="graphics"),
    "procnto": ServiceInfo((("/proc", "prefix"),), category="kernel"),
    "procnto-smp-instr": ServiceInfo((("/proc", "prefix"),), category="kernel"),
}

# Pattern families, checked in order; first match wins.
SERVICE_PATTERNS: list[tuple[str, ServiceInfo]] = [
    # "stem" providers publish numbered nodes (/dev/ram0, /dev/con1):
    # they cover the stem itself, stem/<...>, and stem<digit>..., but
    # not stem<letter>... (/dev/ramdisk is not /dev/ram's node).
    ("devb-ram", ServiceInfo((("/dev/ram", "stem"),), category="block")),
    ("devb-sdmmc*", ServiceInfo((("/dev/sd", "stem"),), category="block")),
    ("devb-*", ServiceInfo((("/dev/hd", "stem"),), category="block")),
    ("devc-ser*", ServiceInfo((("/dev/ser", "stem"),), category="char")),
    ("devc-pty", ServiceInfo(
        (("/dev/ptyp", "stem"), ("/dev/ttyp", "stem")), category="char")),
    ("devc-con*", ServiceInfo((("/dev/con", "stem"),), category="char")),
    ("devc-*", ServiceInfo(category="char")),
    ("devf-*", ServiceInfo((("/dev/fs", "stem"),), category="flash")),
    ("devnp-*", ServiceInfo((), ("/dev/socket",), "network driver (legacy)")),
    ("procnto*", ServiceInfo((("/proc", "prefix"),), category="kernel")),
]

LEGACY_PATTERNS = ("io-pkt", "io-pkt-*", "devnp-*", "lsm-*", "npm-*")
SHELLS = {"sh", "ksh", "bash", "ash", "csh", "tcsh", "zsh", "esh"}
# Commands that are not "services" for ordering purposes.
TRIVIAL = {"waitfor", "echo", "display_msg", "procmgr_symlink", "ln", "mkdir",
           "chmod", "chown", "reopen", "on", "true", ":", "export", "cd"}
# Paths that exist without any script service publishing them.
IMPLICIT_PATHS = {"/dev/null", "/dev/zero", "/dev/full"}

# Default timeline estimates in seconds.  These are guesses for relative
# ordering only; every report labels them "estimate" and --durations
# overrides them with measured values.
DEFAULT_DURATIONS: dict[str, float] = {
    "bootstrap": 0.20, "slogger2": 0.05, "pipe": 0.03, "io-sock": 0.40,
    "io-pkt": 0.40, "dhcpcd": 0.30, "sshd": 0.15, "qnet": 0.20,
    "waitfor": 0.01, "mount": 0.10, "default": 0.10, "spawn": 0.01,
}
PATTERN_DURATIONS = (("devb-*", 0.50), ("devc-*", 0.05), ("devf-*", 0.30))


def service_info(name: str) -> ServiceInfo | None:
    if name in KNOWN_SERVICES:
        return KNOWN_SERVICES[name]
    for pattern, info in SERVICE_PATTERNS:
        if fnmatch.fnmatch(name, pattern):
            return info
    return None


def is_legacy(name: str) -> bool:
    return any(fnmatch.fnmatch(name, p) for p in LEGACY_PATTERNS)


def _path_covers(path: str, match: str, target: str) -> bool:
    """Does provider ``path`` cover ``target``?

    ``exact``: only itself.  ``prefix``: itself or anything under it at a
    path boundary (/dev/socket covers /dev/socket/2, not /dev/socket2).
    ``stem``: numbered device nodes (/dev/ram covers /dev/ram0 and
    /dev/ram/0, not /dev/ramdisk).
    """
    if target == path:
        return True
    if match == "exact":
        return False
    if target.startswith(path.rstrip("/") + "/"):
        return True
    if match == "stem" and target.startswith(path):
        rest = target[len(path):]
        return bool(rest) and rest[0].isdigit()
    return False


def _sync_covers(sync_target: str, provided_path: str, match: str) -> bool:
    """Does a waitfor/reopen on ``sync_target`` confirm ``provided_path``?

    True when the sync target is the provided path, a node under/at it
    (waitfor /dev/ram0 confirms devb-ram's /dev/ram stem), or a parent
    directory of it at a path boundary (waitfor /dev/usb confirms a
    provider of /dev/usb/io-usb-otg).
    """
    return (_path_covers(provided_path, match, sync_target)
            or _path_covers(sync_target, "prefix", provided_path))


@dataclass
class Finding:
    rule: str
    severity: str  # error | warning | info
    message: str
    line: int | None = None
    evidence: str = ""

    def to_dict(self) -> dict:
        return {"rule": self.rule, "severity": self.severity,
                "message": self.message, "line": self.line,
                "evidence": self.evidence}


@dataclass
class Provider:
    """Something that makes a namespace path appear."""

    path: str
    match: str  # exact | prefix
    source: str  # human-readable origin
    command_index: int | None  # script index, None for image entries
    background: bool = False

    def covers(self, target: str) -> bool:
        return _path_covers(self.path, self.match, target)


@dataclass
class Analysis:
    build: BuildFile
    findings: list[Finding] = field(default_factory=list)
    providers: list[Provider] = field(default_factory=list)
    graph: dict = field(default_factory=dict)
    timeline: list[dict] = field(default_factory=list)
    durations_source: str = "estimate"

    def summary(self) -> dict:
        counts = {"error": 0, "warning": 0, "info": 0}
        for f in self.findings:
            counts[f.severity] = counts.get(f.severity, 0) + 1
        return {"findings": len(self.findings), **counts,
                "entries": len(self.build.entries),
                "bootstrap_commands": len(self.build.bootstrap),
                "script_commands": len(self.build.script)}

    def to_dict(self) -> dict:
        return {
            "file": self.build.path,
            "summary": self.summary(),
            "mapping_note": MAPPING_NOTE,
            "durations_source": self.durations_source,
            "bootstrap": [c.to_dict() for c in self.build.bootstrap],
            "script": [c.to_dict() for c in self.build.script],
            "entries": [e.to_dict() for e in self.build.entries],
            "providers": [
                {"path": p.path, "match": p.match, "source": p.source,
                 "command_index": p.command_index, "background": p.background}
                for p in self.providers
            ],
            "graph": self.graph,
            "timeline": self.timeline,
            "findings": [f.to_dict() for f in self.findings],
            "unparsed": self.build.unparsed,
            "parse_warnings": self.build.parse_warnings,
        }


def _command_provides(cmd: Command) -> list[tuple[str, str]]:
    """Paths a script command publishes (known mapping + symlink/mount)."""
    info = service_info(cmd.name)
    provides = list(info.provides) if info else []
    if cmd.name == "procmgr_symlink" and len(cmd.args) >= 2:
        provides.append((cmd.args[1], "exact"))
    if cmd.name == "ln" and len(cmd.args) >= 2:
        provides.append((cmd.args[-1], "exact"))
    if cmd.name == "mount" and cmd.args:
        provides.append((cmd.args[-1], "prefix"))
    return provides


def _command_depends(cmd: Command) -> list[str]:
    """Paths a command needs ready: known mapping + /dev,/net arguments."""
    info = service_info(cmd.name)
    deps = list(info.depends) if info else []
    own = {p for p, _ in _command_provides(cmd)}
    for arg in cmd.args:
        path = arg.split("=", 1)[-1] if "=" in arg else arg
        if (path.startswith(("/dev/", "/net/")) and path not in IMPLICIT_PATHS
                and path not in own and path not in deps):
            # symlink/mount *destinations* are provided, not consumed.
            if cmd.name in ("procmgr_symlink", "ln") and arg == cmd.args[-1]:
                continue
            if cmd.name == "mount" and arg == cmd.args[-1]:
                continue
            deps.append(path)
    return deps


def collect_providers(build: BuildFile) -> list[Provider]:
    providers: list[Provider] = []
    for entry in build.entries:
        target = normalize_target(entry.target)
        # Only real directories cover paths beneath them; a file entry
        # covers exactly itself, and /, /dev, /proc cover nothing extra
        # (otherwise every waitfor would look satisfied).
        match = ("prefix" if entry.kind == "dir"
                 and target not in ("/", "/dev", "/proc") else "exact")
        providers.append(Provider(
            path=target, match=match,
            source=f"image entry (line {entry.line})", command_index=None))
    for cmd in build.script:
        for path, match in _command_provides(cmd):
            providers.append(Provider(
                path=path, match=match,
                source=f"{cmd.name} ({MAPPING_NOTE.split(':')[0]})",
                command_index=cmd.index, background=cmd.background))
    return providers


def _providers_for(providers: list[Provider], target: str) -> list[Provider]:
    if target in IMPLICIT_PATHS:
        return [Provider(target, "exact", "implicit (procnto)", None)]
    return [p for p in providers if p.covers(target)]


def _waitfor_between(script: list[Command], lo: int, hi: int, target: str) -> bool:
    """True if a waitfor/reopen confirming target sits between lo and hi.

    ``reopen <path>`` blocks until the path appears (default 5.0s), so it
    is synchronization confirmation just like ``waitfor``.
    """
    for cmd in script:
        if lo < cmd.index < hi and cmd.sync_target:
            if _sync_covers(cmd.sync_target, target, "stem"):
                return True
    return False


def analyze(build: BuildFile, durations: dict[str, float] | None = None,
            profile: str = "production") -> Analysis:
    result = Analysis(build=build)
    result.providers = collect_providers(build)
    script = build.script
    findings: list[Finding] = []
    add = findings.append

    # BL008: no procnto in the bootstrap block.
    procnto = [c for c in build.bootstrap if c.name.startswith("procnto")]
    if not procnto:
        add(Finding("BL008", "error",
                    "no procnto/procnto-smp-instr in the bootstrap block; the image "
                    "has no kernel/process manager entry point",
                    line=build.bootstrap[0].line if build.bootstrap else None,
                    evidence="; ".join(c.raw for c in build.bootstrap) or "(no bootstrap block)"))

    # BL000: constructs the parser could not model ([+include],
    # [prefix=...], external [+script]).  Reported, never silently clean.
    for warning in build.parse_warnings:
        add(Finding("BL000", "warning",
                    f"unsupported construct: {warning['message']}",
                    warning.get("line"), warning.get("raw", "")))

    # BL001 / BL002 (sync side): waitfor/reopen target with no known
    # provider, or provider only started after the sync point.
    for cmd in script:
        target = cmd.sync_target
        if not target:
            continue
        timeout = cmd.sync_timeout
        timeout_text = (f"{timeout:g}s" if timeout is not None
                        else "the default 5s")
        provs = _providers_for(result.providers, target)
        if not provs:
            # Warning, not error: the known-service mapping is
            # conservative, and a custom resource manager may well
            # publish this path.  Only if nothing does will the
            # waitfor/reopen stall for its timeout and boot continue
            # without the path.
            add(Finding("BL001", "warning",
                        f"{cmd.name} target {target} has no known "
                        f"provider: no image entry and no service in the "
                        f"known-service mapping publishes it; a custom "
                        f"resource manager may still provide it -- verify. "
                        f"If nothing publishes it, {cmd.name} stalls for "
                        f"{timeout_text} and boot continues without it",
                        cmd.line, cmd.raw))
        elif all(p.command_index is not None and p.command_index > cmd.index
                 for p in provs):
            later = min(provs, key=lambda p: p.command_index or 0)
            add(Finding("BL002", "error",
                        f"{cmd.name} {target} runs before its provider "
                        f"({later.source}) is started; the script stalls "
                        f"for {timeout_text} before the provider can even "
                        f"launch, then continues without {target} ready",
                        cmd.line, cmd.raw))

    # BL002 (consumer side): service started before a waitfor confirmed
    # its dependency was ready.
    for cmd in script:
        if cmd.name in TRIVIAL or cmd.name in ("waitfor", "reopen"):
            continue
        for dep in _command_depends(cmd):
            provs = _providers_for(result.providers, dep)
            if not provs:
                add(Finding("BL002", "error",
                            f"{cmd.name} depends on {dep} but nothing in "
                            f"the image provides it",
                            cmd.line, cmd.raw))
                continue
            started = [p for p in provs
                       if p.command_index is None or p.command_index < cmd.index]
            if not started:
                add(Finding("BL002", "error",
                            f"{cmd.name} starts before the provider of "
                            f"{dep} is even launched (race)",
                            cmd.line, cmd.raw))
                continue
            bg = [p for p in started if p.command_index is not None and p.background]
            if bg and not _waitfor_between(
                    script, min(p.command_index for p in bg), cmd.index, dep):
                add(Finding("BL002", "warning",
                            f"{cmd.name} starts after {bg[0].source} was "
                            f"backgrounded but before any waitfor {dep} "
                            f"confirmed readiness (race)",
                            cmd.line, cmd.raw))

    # BL003: duplicate target paths.  mkifs semantics: with no
    # +dupignore on either entry it reports an error and exits; if one
    # entry has +dupignore that entry is ignored and the other kept; if
    # both have it (e.g. a global [+dupignore] line, as mkqnximage
    # emits) the earlier entry is kept and the later ignored.
    seen: dict[str, object] = {}
    for entry in build.entries:
        key = normalize_target(entry.target)
        if key not in seen:
            seen[key] = entry
            continue
        first = seen[key]
        first_dup = "+dupignore" in first.flags
        this_dup = "+dupignore" in entry.flags
        if first_dup or this_dup:
            kept, ignored = ((first, entry) if this_dup else (entry, first))
            add(Finding("BL003", "info",
                        f"duplicate target path {key} (first defined on "
                        f"line {first.line}); +dupignore is in effect, so "
                        f"mkifs keeps the line {kept.line} entry and "
                        f"ignores the line {ignored.line} entry -- check "
                        f"the kept entry is the one you intended",
                        entry.line, entry.raw))
        else:
            add(Finding("BL003", "warning",
                        f"duplicate target path {key} (first defined on "
                        f"line {first.line}); with no +dupignore on "
                        f"either entry mkifs reports an error and exits "
                        f"-- remove one entry or set +dupignore on the "
                        f"entry that should be ignored",
                        entry.line, entry.raw))

    # BL004: world-writable entries (sticky-bit dirs like /tmp exempt).
    for entry in build.entries:
        perms = entry.attrs.get("perms") or entry.attrs.get("mode") or ""
        if _world_writable(perms):
            add(Finding("BL004", "warning",
                        f"{normalize_target(entry.target)} is world-writable "
                        f"(perms={perms}); any process can modify it",
                        entry.line, entry.raw))

    # BL005: pre-QNX8 networking stack.
    legacy_seen: set[str] = set()
    for cmd in build.all_commands:
        names = [cmd.name] + [a.rsplit("/", 1)[-1] for a in cmd.args]
        for name in names:
            if is_legacy(name) and name not in legacy_seen:
                legacy_seen.add(name)
                add(Finding("BL005", "error",
                            f"legacy networking component {name}: io-pkt/"
                            f"devnp/lsm/npm are pre-QNX 8.0; QNX 8.0 uses "
                            f"io-sock",
                            cmd.line, cmd.raw))
    for entry in build.entries:
        base = (entry.source or entry.target).rsplit("/", 1)[-1]
        if is_legacy(base) and base not in legacy_seen:
            legacy_seen.add(base)
            add(Finding("BL005", "error",
                        f"legacy networking component {base} in image; "
                        f"QNX 8.0 uses io-sock",
                        entry.line, entry.raw))

    # BL006: slogger2 started after other services (early logs lost).
    services = [c for c in script if c.name not in TRIVIAL and c.name != "waitfor"]
    for pos, cmd in enumerate(services):
        if cmd.name == "slogger2" and pos > 0:
            earlier = ", ".join(c.name for c in services[:pos])
            add(Finding("BL006", "warning",
                        f"slogger2 starts after {earlier}; log output from "
                        f"those services before slogger2 is up is lost. "
                        f"Start slogger2 first and waitfor /dev/slog2",
                        cmd.line, cmd.raw))

    # BL007: interactive shell session in a production image.
    if profile == "production":
        for cmd in script:
            if cmd.name in SHELLS and (cmd.session or not cmd.args):
                add(Finding("BL007", "warning",
                            f"interactive shell session ({cmd.raw}) in a "
                            f"production image; use --profile development "
                            f"if this is a debug image",
                            cmd.line, cmd.raw))

    # BL009: backgrounded service with a known path but no waitfor after it.
    for cmd in script:
        if not cmd.background:
            continue
        provides = _command_provides(cmd)
        if not provides:
            continue  # nothing waitfor could confirm; not flagged
        confirmed = any(
            other.sync_target and any(
                _sync_covers(other.sync_target, p, match)
                for p, match in provides)
            for other in script if other.index > cmd.index)
        if not confirmed:
            paths = ", ".join(p for p, _ in provides)
            add(Finding("BL009", "warning",
                        f"{cmd.name} is backgrounded with no later "
                        f"waitfor/reopen confirming readiness ({paths}); "
                        f"consumers may race it",
                        cmd.line, cmd.raw))

    # BL010: absolute (host-specific) source paths; links are exempt
    # because their "source" is an in-image target, as is /proc/boot.
    for entry in build.entries:
        src = entry.source
        if not src or entry.kind == "link":
            continue
        if re.match(r"^[A-Za-z]:[\\/]", src) or (
                src.startswith("/") and not src.startswith("/proc/boot/")):
            add(Finding("BL010", "warning",
                        f"source {src} for {normalize_target(entry.target)} "
                        f"is an absolute host path; the build is not "
                        f"portable to another machine/SDP install",
                        entry.line, entry.raw))

    findings.sort(key=lambda f: (f.rule, f.line or 0))
    result.findings = findings
    result.graph = build_graph(build, result.providers)
    merged, source = merge_durations(durations)
    result.durations_source = source
    result.timeline = simulate_timeline(build, merged, source)
    return result


def _world_writable(perms: str) -> bool:
    perms = perms.strip()
    if not perms:
        return False
    if re.fullmatch(r"[0-7]{3,4}", perms):
        mode = int(perms, 8)
        if mode & 0o1000:  # sticky bit: /tmp-style, deliberate
            return False
        return bool(mode & 0o002)
    # Symbolic forms: o+w, a+w, ugo+w, ow, aw ...
    return bool(re.search(r"(^|,)(o|a|ugo)\+?w", perms)) or perms in ("ow", "aw")


def build_graph(build: BuildFile, providers: list[Provider]) -> dict:
    """Nodes/edges for the SVG report and JSON consumers."""
    nodes: dict[str, dict] = {}
    edges: list[dict] = []

    def node(node_id: str, label: str, kind: str, order: int) -> None:
        nodes.setdefault(node_id, {"id": node_id, "label": label,
                                   "kind": kind, "order": order})

    for cmd in build.script:
        cid = f"cmd:{cmd.index}:{cmd.name}"
        node(cid, f"{cmd.index + 1}. {cmd.name}" + (" &" if cmd.background else ""),
             "waitfor" if cmd.sync_target else "command", cmd.index)
        for path, _match in _command_provides(cmd):
            node(f"res:{path}", path, "resource", cmd.index)
            edges.append({"from": cid, "to": f"res:{path}", "kind": "provides"})
        if cmd.sync_target:
            node(f"res:{cmd.sync_target}", cmd.sync_target, "resource", cmd.index)
            edges.append({"from": cid, "to": f"res:{cmd.sync_target}",
                          "kind": "waitfor"})
        elif cmd.name not in TRIVIAL:
            for dep in _command_depends(cmd):
                node(f"res:{dep}", dep, "resource", cmd.index)
                edges.append({"from": cid, "to": f"res:{dep}", "kind": "depends"})
    # De-duplicate identical edges, keep first-seen order.
    unique, seen = [], set()
    for e in edges:
        key = (e["from"], e["to"], e["kind"])
        if key not in seen:
            seen.add(key)
            unique.append(e)
    return {"nodes": sorted(nodes.values(), key=lambda n: (n["kind"] == "resource", n["order"])),
            "edges": unique, "mapping_note": MAPPING_NOTE}


def merge_durations(user: dict[str, float] | None) -> tuple[dict[str, float], str]:
    merged = dict(DEFAULT_DURATIONS)
    if not user:
        return merged, "estimate"
    for key, value in user.items():
        if (not isinstance(value, (int, float)) or isinstance(value, bool)
                or not math.isfinite(value) or value < 0):
            raise ValueError(
                f"duration for {key!r} must be a finite, non-negative "
                f"number (Infinity/NaN are not valid durations)")
        merged[str(key)] = float(value)
    return merged, "user-supplied (missing keys fall back to estimate)"


def _duration_for(cmd: Command, durations: dict[str, float]) -> float:
    if cmd.name in durations:
        return durations[cmd.name]
    for pattern, value in PATTERN_DURATIONS:
        if fnmatch.fnmatch(cmd.name, pattern):
            return value
    return durations.get("default", 0.10)


def simulate_timeline(build: BuildFile, durations: dict[str, float],
                      source: str) -> list[dict]:
    """Simulate script execution; background services become ready later,
    waitfor/reopen block the script until their provider is ready or
    their timeout expires (default 5.0s -- they never block forever).
    All times are seconds from script start and are estimates unless the
    user supplied measured durations."""
    clock = durations.get("bootstrap", 0.20)
    ready: dict[str, tuple[float, str]] = {}  # path -> (ready time, match)
    timeline: list[dict] = [{
        "index": -1, "name": "bootstrap (startup + procnto)", "block": "bootstrap",
        "start": 0.0, "ready": round(clock, 3), "background": False,
        "duration": round(clock, 3), "duration_source": source, "note": "",
    }]
    for cmd in build.script:
        start = clock
        note = ""
        if cmd.sync_target:
            target = cmd.sync_target
            provider_ready = _ready_time(ready, target)
            # waitfor/reopen default timeout is 5.0s: bounded, never
            # an indefinite hang.
            timeout = cmd.sync_timeout if cmd.sync_timeout is not None else 5.0
            if provider_ready is None:
                note = (f"no provider in simulation; {cmd.name} stalls "
                        f"for its {timeout:g}s timeout"
                        + ("" if cmd.sync_timeout is not None
                           else " (default)"))
                clock = start + timeout
            elif provider_ready > start:
                if provider_ready > start + timeout:
                    clock = start + timeout
                    note = f"TIMED OUT after {timeout:g}s (provider ready at {provider_ready:.2f}s)"
                else:
                    clock = provider_ready
                    note = f"blocked until {target} ready"
            else:
                clock = start + durations.get("waitfor", 0.01)
            ready_at = clock
        elif cmd.background:
            dur = _duration_for(cmd, durations)
            ready_at = start + dur
            clock = start + durations.get("spawn", 0.01)
        else:
            dur = _duration_for(cmd, durations)
            ready_at = start + dur
            clock = ready_at
        for path, match in _command_provides(cmd):
            if path not in ready or ready_at < ready[path][0]:
                ready[path] = (ready_at, match)
        timeline.append({
            "index": cmd.index, "name": cmd.name, "raw": cmd.raw,
            "block": "script", "line": cmd.line,
            "start": round(start, 3), "ready": round(ready_at, 3),
            "background": cmd.background,
            "duration": round(ready_at - start, 3),
            "duration_source": source, "note": note,
        })
    return timeline


def _ready_time(ready: dict[str, tuple[float, str]],
                target: str) -> float | None:
    hits = [t for path, (t, match) in ready.items()
            if _path_covers(path, match, target)]
    return min(hits) if hits else None
