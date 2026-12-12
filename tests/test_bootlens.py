import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from bootlens import analyze, parse_build_text  # noqa: E402
from bootlens.cli import main  # noqa: E402
from bootlens.report import html_report, json_report, terminal_report  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")

BASE = """
[virtual=x86_64,elf +compress] .bootstrap = {
    startup-x86_64
    PATH=/proc/boot procnto-smp-instr
}
[+script] .script = {
    slogger2 &
    waitfor /dev/slog2 4
}
[perms=0755 uid=0 gid=0] /proc/boot/slogger2 = slogger2
"""


def rules(text, **kwargs):
    return [f.rule for f in analyze(parse_build_text(text), **kwargs).findings]


def with_script(script):
    return BASE.replace(
        "    slogger2 &\n    waitfor /dev/slog2 4\n", script)


class ParserTests(unittest.TestCase):
    def test_bootstrap_env_and_procnto(self):
        build = parse_build_text(BASE)
        self.assertEqual([c.name for c in build.bootstrap],
                         ["startup-x86_64", "procnto-smp-instr"])
        self.assertEqual(build.bootstrap[1].env["PATH"], "/proc/boot")

    def test_entry_attrs_link_and_inline(self):
        build = parse_build_text(BASE + """
[type=link] /bin/sh=/proc/boot/sh
[data=c] /etc/hostname = {
    qnx-box
}
[type=dir perms=0755] /data
""")
        by_target = {e.target: e for e in build.entries}
        self.assertEqual(by_target["/bin/sh"].kind, "link")
        self.assertEqual(by_target["/bin/sh"].source, "/proc/boot/sh")
        self.assertEqual(by_target["/etc/hostname"].kind, "inline")
        self.assertEqual(by_target["/data"].attrs["perms"], "0755")
        entry = build.entries[0]
        self.assertEqual((entry.attrs["uid"], entry.attrs["gid"]), ("0", "0"))

    def test_background_session_and_waitfor(self):
        build = parse_build_text(with_script(
            "    pipe &\n    waitfor /dev/pipe 3\n    [+session] sh\n"))
        pipe, wait, sh = build.script
        self.assertTrue(pipe.background)
        self.assertEqual(wait.waitfor_target, "/dev/pipe")
        self.assertEqual(wait.waitfor_timeout, 3.0)
        self.assertTrue(sh.session)

    def test_comments_and_continuation(self):
        build = parse_build_text(with_script(
            "    # a comment\n    io-sock -m pci \\\n        -d em &\n"
            "    waitfor /dev/socket 5\n"))
        self.assertEqual(build.script[0].name, "io-sock")
        self.assertEqual(build.script[0].args, ["-m", "pci", "-d", "em"])


class RuleTests(unittest.TestCase):
    def test_clean_base_has_no_findings(self):
        self.assertEqual(rules(BASE), [])

    def test_bl001_waitfor_without_provider(self):
        text = with_script("    waitfor /dev/ghost0 2\n")
        self.assertIn("BL001", rules(text))

    def test_bl002_consumer_before_waitfor(self):
        text = with_script(
            "    io-sock &\n    sshd &\n    waitfor /dev/socket 5\n")
        self.assertIn("BL002", rules(text))

    def test_bl002_waitfor_before_provider_starts(self):
        text = with_script("    waitfor /dev/pipe 2\n    pipe &\n")
        self.assertIn("BL002", rules(text))

    def test_bl002_missing_dependency_provider(self):
        text = with_script("    sshd &\n")
        self.assertIn("BL002", rules(text))

    def test_no_race_when_waitfor_between(self):
        text = with_script(
            "    io-sock &\n    waitfor /dev/socket 5\n    sshd &\n")
        self.assertNotIn("BL002", rules(text))

    def test_bl003_duplicate_target_normalized(self):
        text = BASE + "[perms=0644] /etc/passwd = a\n[perms=0644] etc/passwd = b\n"
        self.assertIn("BL003", rules(text))

    def test_bl004_world_writable_octal_and_symbolic(self):
        self.assertIn("BL004", rules(BASE + "[perms=0777] /etc/x = x\n"))
        self.assertIn("BL004", rules(BASE + "[perms=o+w] /etc/x = x\n"))
        self.assertNotIn("BL004", rules(BASE + "[perms=0755] /etc/x = x\n"))

    def test_bl004_sticky_tmp_exempt(self):
        self.assertNotIn("BL004", rules(
            BASE + "[type=dir perms=1777] /tmp\n"))

    def test_bl005_legacy_networking(self):
        for legacy in ("io-pkt-v6-hc", "devnp-e1000", "lsm-qnet.so", "npm-tcpip.so"):
            text = with_script(f"    {legacy} &\n")
            self.assertIn("BL005", rules(text), legacy)

    def test_bl006_slogger2_late(self):
        text = with_script(
            "    pipe &\n    waitfor /dev/pipe 2\n"
            "    slogger2 &\n    waitfor /dev/slog2 2\n")
        self.assertIn("BL006", rules(text))

    def test_bl007_shell_session_and_profile(self):
        text = with_script("    [+session] sh\n")
        self.assertIn("BL007", rules(text))
        self.assertNotIn("BL007", rules(text, profile="development"))

    def test_bl008_missing_procnto(self):
        text = BASE.replace("    PATH=/proc/boot procnto-smp-instr\n", "")
        self.assertIn("BL008", rules(text))

    def test_bl009_background_without_waitfor(self):
        text = with_script("    pipe &\n")
        self.assertIn("BL009", rules(text))
        text = with_script("    pipe &\n    waitfor /dev/pipe 2\n")
        self.assertNotIn("BL009", rules(text))

    def test_bl010_absolute_source_but_not_link(self):
        self.assertIn("BL010", rules(
            BASE + "[perms=0755] /proc/boot/app = /home/dev/app\n"))
        self.assertNotIn("BL010", rules(
            BASE + "[type=link] /bin/sh=/proc/boot/sh\n"))



class OfficialSyntaxTests(unittest.TestCase):
    """Regression tests for mkifs syntax from the QNX 8.0 docs:
    arbitrary script/bootstrap names, global attribute lines,
    [+dupignore], [+include], [prefix=...], reopen, esh."""

    def test_arbitrary_script_names_concatenate(self):
        build = parse_build_text(BASE + """
[+script] .altinit = {
    pipe &
    waitfor /dev/pipe 2
}
[+script] second-stage = {
    devb-ram ram capacity=1024 &
    waitfor /dev/ram0 2
}
""")
        names = [c.name for c in build.script]
        self.assertEqual(names, ["slogger2", "waitfor", "pipe", "waitfor",
                                 "devb-ram", "waitfor"])
        self.assertEqual([c.index for c in build.script], list(range(6)))

    def test_bootstrap_any_name_with_virtual(self):
        text = BASE.replace(
            "[virtual=x86_64,elf +compress] .bootstrap = {",
            "[virtual=x86_64,elf +compress] boot = {")
        build = parse_build_text(text)
        self.assertEqual([c.name for c in build.bootstrap],
                         ["startup-x86_64", "procnto-smp-instr"])
        self.assertNotIn("BL008", rules(text))

    def test_global_attribute_line_applies_to_subsequent(self):
        build = parse_build_text(BASE + """
[uid=7 gid=7 perms=0777]
/etc/a = a
[uid=0] /etc/b = b
[perms=0755]
/etc/c = c
""")
        by_target = {e.target: e for e in build.entries}
        self.assertEqual(by_target["/etc/a"].attrs["uid"], "7")
        self.assertEqual(by_target["/etc/b"].attrs["uid"], "0")
        self.assertEqual(by_target["/etc/b"].attrs["perms"], "0777")
        self.assertEqual(by_target["/etc/c"].attrs["perms"], "0755")
        self.assertEqual(by_target["/etc/c"].attrs["uid"], "7")
        # Global perms=0777 makes /etc/a and /etc/b world-writable.
        found = [f for f in analyze(build).findings if f.rule == "BL004"]
        self.assertEqual(len(found), 2)

    def test_global_dupignore_downgrades_bl003_to_info(self):
        text = BASE + """
[+dupignore]
/etc/passwd = a
etc/passwd = b
"""
        findings = [f for f in analyze(parse_build_text(text)).findings
                    if f.rule == "BL003"]
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].severity, "info")
        self.assertIn("keeps the line", findings[0].message)

    def test_bl003_default_message_mkifs_errors(self):
        text = BASE + "/etc/passwd = a\netc/passwd = b\n"
        findings = [f for f in analyze(parse_build_text(text)).findings
                    if f.rule == "BL003"]
        self.assertEqual(findings[0].severity, "warning")
        self.assertIn("mkifs reports an error and exits",
                      findings[0].message)

    def test_bl003_one_sided_dupignore_keeps_other(self):
        text = BASE + "[+dupignore] /etc/passwd = a\n/etc/passwd = b\n"
        findings = [f for f in analyze(parse_build_text(text)).findings
                    if f.rule == "BL003"]
        self.assertEqual(findings[0].severity, "info")
        # The +dupignore (first) entry is ignored; the second is kept.
        self.assertIn("ignores the line", findings[0].message)

    def test_include_is_explicit_warning_not_clean(self):
        for text in (BASE + "[+include] other.build\n",
                     BASE + "[+include]\nother.build\n[-include]\n"):
            analysis = analyze(parse_build_text(text))
            self.assertTrue(analysis.findings)
            bl000 = [f for f in analysis.findings if f.rule == "BL000"]
            self.assertEqual(len(bl000), 1)
            self.assertIn("not followed", bl000[0].message)
            # The included file is not mistaken for an image entry.
            self.assertNotIn("other.build",
                             [e.target for e in analysis.build.entries])

    def test_prefix_is_explicit_warning_not_clean(self):
        analysis = analyze(parse_build_text(BASE + "[prefix=lib]\nfoo\n"))
        bl000 = [f for f in analysis.findings if f.rule == "BL000"]
        self.assertEqual(len(bl000), 1)
        self.assertIn("prefix=lib", bl000[0].message)
        self.assertIn("not modelled", bl000[0].message)

    def test_external_script_is_explicit_warning(self):
        analysis = analyze(parse_build_text(BASE + "[+script] init.sh\n"))
        self.assertIn("BL000", [f.rule for f in analysis.findings])

    def test_official_sample_fragment(self):
        # Adapted from the QNX docs sample buildfile: slogger2 first,
        # pci-server + waitfor /dev/pci, console reopen, esh session.
        text = """
[virtual=x86_64,elf +compress] boot = {
    startup-x86_64
    PATH=/proc/boot procnto-smp-instr
}
[+script] .script = {
    slogger2 &
    waitfor /dev/slog 4
    pci-server &
    waitfor /dev/pci
    devc-con -n4 &
    reopen /dev/con1
    [+session] esh &
}
"""
        found = rules(text)
        self.assertNotIn("BL001", found)   # /dev/slog and /dev/pci known
        self.assertNotIn("BL009", found)   # reopen confirms devc-con
        self.assertIn("BL007", found)      # esh is a shell
        self.assertNotIn("BL007", rules(text, profile="development"))


class SyncAndMappingTests(unittest.TestCase):
    def test_bl001_unknown_provider_is_warning(self):
        text = with_script("    waitfor /dev/ghost0\n")
        findings = [f for f in analyze(parse_build_text(text)).findings
                    if f.rule == "BL001"]
        self.assertEqual(findings[0].severity, "warning")
        self.assertIn("custom resource manager", findings[0].message)
        self.assertIn("default 5s", findings[0].message)

    def test_pci_server_and_slogger2_slog_mapping(self):
        text = with_script(
            "    slogger2 &\n    waitfor /dev/slog 4\n"
            "    pci-server &\n    waitfor /dev/pci 4\n")
        self.assertEqual(rules(text), [])

    def test_reopen_counts_as_sync_confirmation(self):
        text = with_script(
            "    io-sock -m pci -d em &\n    reopen /dev/socket\n"
            "    sshd &\n")
        self.assertNotIn("BL002", rules(text))
        self.assertNotIn("BL009", rules(text))

    def test_reopen_timeout_first_form(self):
        build = parse_build_text(with_script("    reopen 5.0 /dev/con1\n"))
        cmd = build.script[0]
        self.assertEqual(cmd.sync_target, "/dev/con1")
        self.assertEqual(cmd.sync_timeout, 5.0)

    def test_waitfor_timeout_first_form(self):
        build = parse_build_text(with_script("    waitfor 4 /dev/socket\n"))
        cmd = build.script[0]
        self.assertEqual(cmd.waitfor_target, "/dev/socket")
        self.assertEqual(cmd.waitfor_timeout, 4.0)

    def test_prefix_matching_path_boundary(self):
        # /dev/socket provider must not cover /dev/socket2.
        text = with_script(
            "    io-sock -m pci -d em &\n    waitfor /dev/socket2 2\n")
        self.assertIn("BL001", rules(text))
        # Directory entry /etc must not cover /etcfoo, but covers /etc/x.
        self.assertIn("BL001", rules(
            with_script("    waitfor /etcfoo 2\n")
            + "[type=dir] /etc\n"))
        self.assertNotIn("BL001", rules(
            with_script("    waitfor /etc/hostname 2\n")
            + "[type=dir] /etc\n"))
        # Stem provider /dev/ram covers ram0, not ramdisk.
        self.assertNotIn("BL001", rules(with_script(
            "    devb-ram ram capacity=1024 &\n    waitfor /dev/ram0 2\n")))
        self.assertIn("BL001", rules(with_script(
            "    devb-ram ram capacity=1024 &\n"
            "    waitfor /dev/ramdisk 2\n")))

    def test_esh_shell_session(self):
        self.assertIn("BL007", rules(with_script("    [+session] esh &\n")))

    def test_waitfor_default_timeout_caps_timeline(self):
        text = with_script("    io-sock &\n    waitfor /dev/socket\n")
        analysis = analyze(parse_build_text(text),
                           durations={"io-sock": 10.0, "bootstrap": 0.0})
        wait = analysis.timeline[2]
        self.assertIn("TIMED OUT after 5s", wait["note"])
        self.assertLess(wait["ready"], 6.0)

    def test_nonfinite_durations_rejected(self):
        for bad in (float("inf"), float("-inf"), float("nan")):
            with self.assertRaises(ValueError):
                analyze(parse_build_text(BASE), durations={"slogger2": bad})


class ExampleAndReportTests(unittest.TestCase):
    def _example(self, name):
        with open(os.path.join(ROOT, "examples", name), encoding="utf-8") as fh:
            return analyze(parse_build_text(fh.read(), path=name))

    def test_good_example_is_clean(self):
        self.assertEqual(self._example("good-qemu.build").findings, [])

    def test_racy_example_covers_all_rules(self):
        found = {f.rule for f in self._example("racy.build").findings}
        self.assertEqual(found, {f"BL{ i:03d}" for i in range(1, 11)})

    def test_json_structure_and_mapping_label(self):
        payload = json.loads(json_report([self._example("racy.build")], "0.1.0"))
        self.assertEqual(payload["tool"], "bootlens")
        self.assertIn("known-service mapping",
                      payload["files"][0]["mapping_note"])
        self.assertTrue(payload["files"][0]["graph"]["edges"])
        self.assertTrue(payload["files"][0]["timeline"])

    def test_html_has_svg_graph_timeline_and_escapes(self):
        analysis = analyze(parse_build_text(
            with_script("    echo '<script>alert(1)</script>'\n")))
        page = html_report([analysis], "0.1.0")
        self.assertIn("<svg", page)
        self.assertIn("Dependency graph", page)
        self.assertIn("Boot timeline", page)
        self.assertNotIn("<script>alert(1)</script>", page)

    def test_terminal_report_lists_boot_order(self):
        text = terminal_report([self._example("good-qemu.build")])
        self.assertIn("slogger2 &", text)
        self.assertIn("findings: none", text)


class TimelineTests(unittest.TestCase):
    def test_waitfor_blocks_until_provider_ready(self):
        text = with_script(
            "    io-sock &\n    waitfor /dev/socket 10\n    sshd &\n")
        analysis = analyze(parse_build_text(text),
                           durations={"io-sock": 2.0, "bootstrap": 0.0})
        wait = analysis.timeline[2]
        self.assertGreaterEqual(wait["ready"], 2.0)
        self.assertIn("user-supplied", analysis.durations_source)

    def test_waitfor_timeout_is_reported(self):
        text = with_script("    io-sock &\n    waitfor /dev/socket 1\n")
        analysis = analyze(parse_build_text(text),
                           durations={"io-sock": 5.0, "bootstrap": 0.0})
        self.assertIn("TIMED OUT", analysis.timeline[2]["note"])

    def test_negative_duration_rejected(self):
        with self.assertRaises(ValueError):
            analyze(parse_build_text(BASE), durations={"slogger2": -1})


class CliTests(unittest.TestCase):
    def test_cli_json_stdout_and_html_file(self):
        good = os.path.join(ROOT, "examples", "good-qemu.build")
        racy = os.path.join(ROOT, "examples", "racy.build")
        with tempfile.TemporaryDirectory() as tmp:
            html_path = os.path.join(tmp, "report.html")
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = main(["analyze", good, racy,
                             "--html", html_path, "--json"])
            self.assertEqual(code, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["summary"]["files"], 2)
            with open(html_path, encoding="utf-8") as fh:
                self.assertIn("<svg", fh.read())

    def test_cli_strict_exit_code(self):
        racy = os.path.join(ROOT, "examples", "racy.build")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["analyze", racy, "--strict"]), 1)
            self.assertEqual(main(["analyze", racy]), 0)

    def test_cli_missing_file_exit_2(self):
        self.assertEqual(main(["analyze", "/nonexistent/nope.build"]), 2)


if __name__ == "__main__":
    unittest.main()
