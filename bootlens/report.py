"""Terminal, JSON and standalone-HTML reports (inline SVG, no assets)."""
from __future__ import annotations

import html
import json

from .analyzer import Analysis

RULE_TITLES = {
    "BL000": "unsupported construct not modelled ([+include]/[prefix=...]/external script)",
    "BL001": "waitfor/reopen target has no known provider (verify custom resource managers)",
    "BL002": "service started before its dependency was confirmed ready (race)",
    "BL003": "duplicate target path (mkifs errors unless +dupignore)",
    "BL004": "world-writable entry",
    "BL005": "legacy io-pkt/devnp/lsm/npm (QNX 8.0 uses io-sock)",
    "BL006": "slogger2 started late",
    "BL007": "interactive shell session in production image",
    "BL008": "missing procnto/procnto-smp-instr",
    "BL009": "background service without waitfor/reopen confirmation",
    "BL010": "absolute host path as source (not portable)",
}


def terminal_report(analyses: list[Analysis]) -> str:
    out: list[str] = []
    for a in analyses:
        s = a.summary()
        out.append(f"== BootLens: {a.build.path} ==")
        out.append(
            f"entries={s['entries']} bootstrap={s['bootstrap_commands']} "
            f"script={s['script_commands']} findings={s['findings']} "
            f"(error={s['error']} warning={s['warning']} info={s['info']})")
        out.append("boot order:")
        for cmd in a.build.bootstrap:
            out.append(f"  [bootstrap] {cmd.raw}")
        for cmd in a.build.script:
            suffix = ""
            if cmd.sync_target:
                suffix = f"   -> waits for {cmd.sync_target}"
            out.append(f"  {cmd.index + 1:>2}. {cmd.raw}{suffix}")
        if a.findings:
            out.append("findings:")
            for f in a.findings:
                where = f"line {f.line}" if f.line else "image"
                out.append(f"  [{f.rule} {f.severity}] ({where}) {f.message}")
        else:
            out.append("findings: none")
        total = max((t["ready"] for t in a.timeline), default=0.0)
        out.append(
            f"simulated boot-ready at ~{total:.2f}s "
            f"(durations: {a.durations_source})")
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def json_report(analyses: list[Analysis], version: str) -> str:
    payload = {
        "tool": "bootlens",
        "version": version,
        "schema_version": 1,
        "rules": RULE_TITLES,
        "files": [a.to_dict() for a in analyses],
        "summary": {
            "files": len(analyses),
            "findings": sum(len(a.findings) for a in analyses),
            "errors": sum(a.summary()["error"] for a in analyses),
            "warnings": sum(a.summary()["warning"] for a in analyses),
        },
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _svg_graph(a: Analysis) -> str:
    """Two-column SVG: commands (boot order) left, resources right."""
    commands = [n for n in a.graph["nodes"] if n["kind"] != "resource"]
    resources = [n for n in a.graph["nodes"] if n["kind"] == "resource"]
    row_h, top = 34, 16
    height = top * 2 + row_h * max(len(commands), len(resources), 1)
    width = 860
    pos: dict[str, tuple[int, int]] = {}
    parts = [f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" '
             f'aria-label="dependency graph">']
    for i, n in enumerate(commands):
        x, y = 10, top + i * row_h
        pos[n["id"]] = (x + 300, y + 13)
        fill = "#fff3cd" if n["kind"] == "waitfor" else "#e7f0fe"
        parts.append(
            f'<rect x="{x}" y="{y}" width="300" height="26" rx="5" fill="{fill}" '
            f'stroke="#8a94a6"/><text x="{x + 8}" y="{y + 17}" font-size="12">'
            f'{_esc(n["label"])}</text>')
    for i, n in enumerate(resources):
        x, y = 550, top + i * row_h
        pos[n["id"]] = (x, y + 13)
        parts.append(
            f'<rect x="{x}" y="{y}" width="300" height="26" rx="13" fill="#e6f4ea" '
            f'stroke="#5f8a6a"/><text x="{x + 10}" y="{y + 17}" font-size="12">'
            f'{_esc(n["label"])}</text>')
    colors = {"provides": "#2e7d32", "waitfor": "#b26a00", "depends": "#b3261e"}
    for e in a.graph["edges"]:
        if e["from"] not in pos or e["to"] not in pos:
            continue
        x1, y1 = pos[e["from"]]
        x2, y2 = pos[e["to"]]
        dash = ' stroke-dasharray="5 4"' if e["kind"] == "depends" else ""
        parts.append(
            f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" '
            f'stroke="{colors.get(e["kind"], "#666")}" stroke-width="1.6"{dash}>'
            f'<title>{_esc(e["kind"])}</title></line>')
    parts.append("</svg>")
    legend = ('<p class="legend"><span style="color:#2e7d32">— provides</span> '
              '<span style="color:#b26a00">— waitfor</span> '
              '<span style="color:#b3261e">- - depends</span></p>')
    return "\n".join(parts) + legend


def _svg_timeline(a: Analysis) -> str:
    rows = a.timeline
    total = max((t["ready"] for t in rows), default=1.0) or 1.0
    label_w, bar_w, row_h, top = 230, 560, 26, 10
    width = label_w + bar_w + 90
    height = top * 2 + row_h * len(rows)
    parts = [f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" '
             f'aria-label="boot timeline simulation">']
    for i, t in enumerate(rows):
        y = top + i * row_h
        x = label_w + int(bar_w * t["start"] / total)
        w = max(3, int(bar_w * (t["ready"] - t["start"]) / total))
        fill = "#90caf9" if t["background"] else "#a5d6a7"
        if "TIMED OUT" in t.get("note", ""):
            fill = "#ef9a9a"
        label = t["name"] + (" &" if t["background"] else "")
        parts.append(
            f'<text x="4" y="{y + 15}" font-size="12">{_esc(label)}</text>'
            f'<rect x="{x}" y="{y + 3}" width="{w}" height="16" rx="3" fill="{fill}">'
            f'<title>{_esc(t.get("raw", t["name"]))} start={t["start"]}s '
            f'ready={t["ready"]}s {_esc(t.get("note", ""))}</title></rect>'
            f'<text x="{x + w + 6}" y="{y + 15}" font-size="11">'
            f'{t["ready"]:.2f}s</text>')
    parts.append("</svg>")
    return "\n".join(parts)


def html_report(analyses: list[Analysis], version: str) -> str:
    sections: list[str] = []
    for a in analyses:
        s = a.summary()
        finding_rows = "".join(
            f'<tr class="{_esc(f.severity)}"><td>{_esc(f.rule)}</td>'
            f'<td>{_esc(f.severity)}</td><td>{_esc(f.line or "-")}</td>'
            f'<td>{_esc(f.message)}<br><code>{_esc(f.evidence)}</code></td></tr>'
            for f in a.findings) or '<tr><td colspan="4">No findings.</td></tr>'
        boot_rows = "".join(
            f'<li><code>{_esc(c.raw)}</code></li>' for c in a.build.script)
        sections.append(f"""
<section>
<h2>{_esc(a.build.path)}</h2>
<p>{s['entries']} entries, {s['script_commands']} script commands,
{s['findings']} findings ({s['error']} errors, {s['warning']} warnings, {s['info']} info).
Durations: {_esc(a.durations_source)}.</p>
<h3>Findings</h3>
<table><thead><tr><th>Rule</th><th>Severity</th><th>Line</th><th>Detail</th></tr></thead>
<tbody>{finding_rows}</tbody></table>
<h3>Dependency graph</h3>
{_svg_graph(a)}
<p class="note">{_esc(a.graph.get('mapping_note', ''))}</p>
<h3>Boot timeline (simulation)</h3>
{_svg_timeline(a)}
<p class="note">Blue bars are backgrounded services (bar ends when the service
is simulated ready); green bars block the script. Times are estimates unless
measured durations were supplied with --durations.</p>
<h3>Boot order</h3>
<ol>{boot_rows}</ol>
</section>""")
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>BootLens report</title>
<style>
body{{font-family:system-ui,sans-serif;margin:2rem auto;max-width:960px;padding:0 1rem;color:#1c1e21}}
table{{border-collapse:collapse;width:100%}}th,td{{border:1px solid #c9ced6;padding:.4rem .6rem;text-align:left;vertical-align:top}}
tr.error td{{background:#fdecea}}tr.warning td{{background:#fff8e1}}
code{{font-size:.85em}}.note,.legend{{color:#555;font-size:.9em}}
section{{border-top:2px solid #444;margin-top:2rem;padding-top:1rem}}
</style></head><body>
<h1>BootLens report</h1>
<p>QNX 8.0 boot dependency &amp; race analysis (bootlens {_esc(version)}).
Standalone file: no external assets.</p>
{''.join(sections)}
</body></html>
"""
