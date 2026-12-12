# BootLens

**See the boot races in your QNX image before you boot it.**

BootLens is a zero-dependency Python host tool that statically analyzes a QNX
`mkifs` image build file (`.build`), reconstructs the `waitfor` dependency
graph between the services started at boot, flags boot races and image
problems with ten lint-style rules (BL001–BL010), and renders a
self-contained HTML report with an SVG dependency graph and a boot-timeline
simulation. A companion native QNX message-passing IPC probe (C source +
Makefile) ships in `qnx-target/` so you can sanity-check native message
passing on the target: it is a single binary whose server thread and client
thread exchange synchronous messages (`./ipc_probe 10000`).

Built for the **Devpost QNX Global Hackathon** — Developer Tooling & Host
Tools track, with the accompanying [CODELAB.md](CODELAB.md) tutorial entered
for Best Codelab/Tutorial.

## Why

A QNX boot image is a small concurrent program disguised as a text file. The
startup script launches drivers and services in the background (`&`), and the
only thing standing between a reliable boot and an intermittent one is
`waitfor`: a consumer that starts before its provider has registered its
device path (`/dev/socket`, `/dev/ser1`, a filesystem mount point, …) fails
*occasionally* — on cold hardware, under load, in the field. These bugs are
invisible to a C compiler, painful to reproduce under QEMU, and usually found
by staring at the build file.

BootLens reads the build file the way the boot process will execute it and
answers, before you ever build the IFS:

- Who provides each waited-for path, and who consumes it?
- Is every consumer actually synchronized with its provider?
- Where can the boot stall on a `waitfor`/`reopen` timeout (default 5s),
  start out of order, or race? (`waitfor` never blocks forever: it times
  out and boot continues without the path — which is its own failure mode.)
- What does the boot timeline look like if every service takes its time?

## Features

- **mkifs `.build` parser** — parses image build files: file entries,
  attributes (`[pri=…]`, `[uid=…]`, links, …), global attribute lines
  (`[uid=0 perms=0755]`, `[+dupignore]` applying to subsequent entries),
  arbitrarily named `[+script]` blocks (concatenated in order), and the
  startup script (commands, background launches, `waitfor`/`reopen` lines,
  `display_msg`, comments). Constructs it cannot model — `[+include]` of
  another build file, `[prefix=…]`, external `[+script]` files — are
  reported as BL000 warnings, never silently treated as clean.
- **waitfor dependency graph** — providers (processes that create a device
  path) and consumers (processes/`waitfor` lines that depend on it) as a
  directed graph.
- **Race & synchronization rules BL001–BL010** — see the rule table below.
- **HTML report** — one self-contained file (no external assets): findings
  with severities and line numbers, an inline SVG dependency graph, and a
  boot-timeline simulation showing when each service starts, waits, and
  becomes ready.
- **JSON output** — machine-readable findings for CI gating.
- **Zero dependencies** — Python 3 standard library only; runs anywhere the
  QNX SDP host tools run, and anywhere they don't.
- **QNX target IPC probe** — `qnx-target/` contains a native message-passing
  probe (one binary; server thread + client thread, channel/connection
  based, synchronous send/receive/reply) with a Makefile for the SDP
  toolchain. Run `./ipc_probe 10000` on the booted target; it prints
  `ipc_probe: 10000 round trips, avg <avg> us, min <min> us, max <max> us`.

## Evidence of QNX use

BootLens is built around QNX-specific formats, semantics, and APIs — not a
generic linter with a QNX label:

| Where | QNX-specific element |
|---|---|
| `bootlens/` (parser) | Parses the `mkifs` image build file format: `[attribute]` prefixes, file/link entries, `+script` startup sections, `display_msg`, background `&` launches |
| `bootlens/` (analyzer) | Models QNX boot synchronization semantics: `waitfor <path> [timeout]`, device-path providers (resource managers registering `/dev/…` names), provider/consumer ordering in the startup script |
| `bootlens/` (rules BL001–BL010) | Rules encode QNX boot failure modes: dangling `waitfor` (BL001), consumers racing their providers (BL002/BL009), legacy pre-8.0 networking (BL005), missing `procnto` (BL008), late `slogger2` (BL006), plus image hygiene (BL003/BL004/BL007/BL010) |
| `examples/good-qemu.build` | A lint-clean QEMU x86_64-style build file with correct `waitfor` synchronization (a lint example, **not** a complete bootable image) |
| `examples/racy.build` | The same style of image with deliberate boot races for BootLens to find |
| `qnx-target/` | Native QNX message-passing IPC probe in C (channel/connection, synchronous send/receive/reply) plus a Makefile targeting the QNX SDP 8.0 toolchain (`qcc`) |
| [CODELAB.md](CODELAB.md) | End-to-end tutorial: myQNX non-commercial license → QNX SDP 8.0 → `mkqnximage --type=qemu` QEMU x86_64 image → diagnose and fix a racy build file → build and run the IPC probe on target |

## Quick start (host tool)

Requirements: Python 3.10+ (standard library only — nothing to install).

```bash
git clone https://github.com/zymphotography/bootlens
cd bootlens

# Analyze the deliberately racy example and open the report
python3 -m bootlens analyze examples/racy.build --html report.html
# open report.html in a browser

# Analyze the lint-clean example; JSON for CI
python3 -m bootlens analyze examples/good-qemu.build --json report.json
```

CLI reference (one or more `.build` files per run):

```
python3 -m bootlens analyze FILE.build [FILE.build ...]
    [--html PATH]                       standalone HTML report (SVG graph + timeline)
    [--json [PATH]]                     JSON to PATH, or to stdout if PATH omitted
                                        (stdout JSON replaces the terminal report)
    [--durations PATH]                  JSON of measured durations in seconds,
                                        e.g. {"io-sock": 1.2}; missing keys fall
                                        back to labelled estimates; values must
                                        be finite and non-negative (Infinity/NaN
                                        are rejected)
    [--profile production|development]  development suppresses BL007
    [--strict]                          exit 1 if any error-severity finding exists
```

Example output — captured from real runs of the shipped tool
(`python3 -m bootlens analyze examples/racy.build --html report.html`, then
the same for `examples/good-qemu.build`):

```
$ python3 -m bootlens analyze examples/racy.build --html report.html
== BootLens: examples/racy.build ==
entries=7 bootstrap=1 script=8 findings=13 (error=3 warning=10 info=0)
boot order:
  [bootstrap] startup-x86_64
   1. io-pkt-v6-hc -d e1000 -p tcpip &
   2. sshd &
   3. waitfor /dev/socket 4   -> waits for /dev/socket
   4. waitfor /dev/nonexistent0 2   -> waits for /dev/nonexistent0
   5. pipe &
   6. devnp-e1000 &
   7. slogger2 &
   8. [+session] sh
findings:
  [BL001 warning] (line 12) waitfor target /dev/nonexistent0 has no known provider: no image entry and no service in the known-service mapping publishes it; a custom resource manager may still provide it -- verify. If nothing publishes it, waitfor stalls for 2s and boot continues without it
  [BL002 warning] (line 10) sshd starts after io-pkt-v6-hc (known-service mapping (conservative, hand-maintained)) was backgrounded but before any waitfor /dev/socket confirmed readiness (race)
  [BL003 warning] (line 25) duplicate target path /etc/passwd (first defined on line 24); with no +dupignore on either entry mkifs reports an error and exits -- remove one entry or set +dupignore on the entry that should be ignored
  [BL004 warning] (line 20) /var/tmp is world-writable (perms=0777); any process can modify it
  [BL004 warning] (line 23) /etc/shadow is world-writable (perms=0777); any process can modify it
  [BL005 error] (line 9) legacy networking component io-pkt-v6-hc: io-pkt/devnp/lsm/npm are pre-QNX 8.0; QNX 8.0 uses io-sock
  [BL005 error] (line 14) legacy networking component devnp-e1000: io-pkt/devnp/lsm/npm are pre-QNX 8.0; QNX 8.0 uses io-sock
  [BL006 warning] (line 15) slogger2 starts after io-pkt-v6-hc, sshd, pipe, devnp-e1000; log output from those services before slogger2 is up is lost. Start slogger2 first and waitfor /dev/slog2
  [BL007 warning] (line 16) interactive shell session ([+session] sh) in a production image; use --profile development if this is a debug image
  [BL008 error] (line 5) no procnto/procnto-smp-instr in the bootstrap block; the image has no kernel/process manager entry point
  [BL009 warning] (line 13) pipe is backgrounded with no later waitfor/reopen confirming readiness (/dev/pipe); consumers may race it
  [BL009 warning] (line 15) slogger2 is backgrounded with no later waitfor/reopen confirming readiness (/dev/slog2, /dev/slog); consumers may race it
  [BL010 warning] (line 26) source /home/dev/myapp/build/myapp for /proc/boot/myapp is an absolute host path; the build is not portable to another machine/SDP install
simulated boot-ready at ~2.43s (durations: estimate)
```

```
$ python3 -m bootlens analyze examples/good-qemu.build
== BootLens: examples/good-qemu.build ==
entries=14 bootstrap=2 script=14 findings=0 (error=0 warning=0 info=0)
boot order:
  [bootstrap] startup-x86_64
  [bootstrap] PATH=/proc/boot procnto-smp-instr
   1. procmgr_symlink /proc/boot/libc.so.6 /usr/lib/ldqnx-64.so.2
   2. slogger2 &
   3. waitfor /dev/slog2 4   -> waits for /dev/slog2
   4. pipe &
   5. waitfor /dev/pipe 4   -> waits for /dev/pipe
   6. devc-con -n4 &
   7. waitfor /dev/con1 4   -> waits for /dev/con1
   8. io-sock -m pci -d em &
   9. waitfor /dev/socket 10   -> waits for /dev/socket
  10. dhcpcd -b
  11. sshd &
  12. devb-ram ram capacity=65536 &
  13. waitfor /dev/ram0 4   -> waits for /dev/ram0
  14. display_msg BootLens lint-clean example ready
findings: none
simulated boot-ready at ~1.74s (durations: estimate)
```

Exit-code behavior for CI gating (verified by running the tool):

| Situation | Exit code |
|---|---|
| Analysis ran, no `--strict` (findings or not — findings are the product) | 0 |
| `--strict` and at least one error-severity finding (e.g. `racy.build`) | 1 |
| `--strict` and no error-severity findings (e.g. `good-qemu.build`) | 0 |
| Usage / IO error (e.g. input file not found, bad `--durations` JSON) | 2 |

So a CI gate is `python3 -m bootlens analyze image.build --strict --json
report.json`. Two more verified behaviours: `--profile development` drops
the racy example from 13 findings to 12 (BL007 suppressed), and
`--durations` with measured values relabels the timeline
(`durations: user-supplied (missing keys fall back to estimate)`).

## Rules BL001–BL010

The table below is reconciled 1:1 with `bootlens/analyzer.py` (rule IDs,
severities, and trigger conditions as implemented; titles match
`bootlens/report.py`). The racy example triggers every rule at least once
(13 findings: 3 errors, 10 warnings).

| ID | Severity | Rule | What it catches (as implemented) |
|---|---|---|---|
| BL000 | warning | Unsupported construct not modelled | `[+include]` of another build file, an explicit `[prefix=…]`, or an external `[+script]` file: BootLens says what it did not analyze instead of reporting the file clean by omission |
| BL001 | warning | waitfor/reopen target has no known provider | A `waitfor`/`reopen <path>` where no image entry and no service in the known-service mapping publishes `<path>`. Warning, not error: a custom resource manager may provide it — verify. If nothing does, the wait stalls for its timeout (default 5s) and boot continues without the path |
| BL002 | error / warning | Service started before its dependency was confirmed ready (race) | Error: a consumer's dependency has no provider at all, or the consumer (or a `waitfor`) runs before the provider is even launched. Warning: the provider was backgrounded (`&`) but no `waitfor`/`reopen` for the path sits between provider and consumer |
| BL003 | warning / info | Duplicate target path | Two image entries normalize to the same target path (e.g. `/etc/passwd` and `etc/passwd`). With no `+dupignore` on either entry mkifs reports an error and exits (warning); with `+dupignore` in effect (per-entry or a global `[+dupignore]` line) mkifs keeps one entry and ignores the other (info, naming which) |
| BL004 | warning | World-writable entry | An entry with world-writable `perms`/`mode` (octal `…2/3/6/7` other-write, or symbolic `o+w`/`a+w`); sticky-bit dirs such as `/tmp` (`1777`) are exempt |
| BL005 | error | Legacy networking component | `io-pkt*`, `devnp-*`, `lsm-*`, or `npm-*` in the script or image — pre-QNX 8.0 networking; QNX 8.0 uses `io-sock` |
| BL006 | warning | slogger2 started late | `slogger2` is not the first service in the script; earlier services' log output is lost |
| BL007 | warning | Interactive shell session in production image | A shell (`sh`, `ksh`, `esh`, …) with `[+session]` or no arguments, under the default `--profile production` (suppressed by `--profile development`) |
| BL008 | error | Missing procnto | No `procnto`/`procnto-smp-instr` in the bootstrap block — no kernel/process-manager entry point |
| BL009 | warning | Background service without waitfor/reopen confirmation | A backgrounded service that publishes a known path (e.g. `pipe` → `/dev/pipe`) with no later `waitfor` or `reopen` confirming readiness (`reopen <path>` blocks until the path appears, default 5s, so it counts as synchronization) |
| BL010 | warning | Absolute host path as source | A file entry whose source is an absolute host path (e.g. `/home/dev/…` or `C:\…`), so the build is not portable; links and `/proc/boot/…` sources are exempt |

Provider/dependency knowledge comes from a conservative, hand-maintained
known-service mapping in `analyzer.py` (e.g. `io-sock` → `/dev/socket`,
`pci-server` → `/dev/pci`, `slogger2` → `/dev/slog2` and `/dev/slog`,
`sshd`/`dhcpcd` depend on `/dev/socket`), plus `procmgr_symlink`/`ln`/
`mount` destinations and `/dev/…`/`/net/…` command arguments. Prefix
matching respects path boundaries (`/dev/socket` does not cover
`/dev/socket2`); numbered device stems cover their nodes (`/dev/ram`
covers `/dev/ram0`, not `/dev/ramdisk`). Exact device names depend on
driver options and the BSP; every report labels the mapping as such, and
unknown-provider findings (BL001) are warnings for exactly that reason.

## The HTML report

`--html` writes a single self-contained file containing:

1. **Findings** — rule ID, severity, build-file line number, explanation,
   and the offending line as evidence. (Some messages include the fix
   inline, e.g. BL006 "Start slogger2 first and waitfor /dev/slog2" and
   BL007's `--profile development` hint.)
2. **Dependency graph (SVG)** — script commands (left) → namespace paths
   (right); edges are colour-coded by kind: green = provides,
   amber = waitfor, red dashed = depends.
3. **Boot-timeline simulation** — a Gantt-style view of the startup
   sequence: when each process starts, where it blocks on `waitfor`, and
   when each backgrounded service is simulated ready. Times are labelled
   estimates unless measured durations are supplied with `--durations`.
4. **Boot order** — the startup script as parsed.

Screenshot of a real generated report (`examples/racy.build`, captured from
the generated `report.html`):

![BootLens HTML report for examples/racy.build](assets/report-racy.png)

## Building and running on QNX (target side)

The host analyzer needs no QNX installation. To build a bootable image and
run the IPC probe you need the QNX SDP:

- **QNX version:** QNX SDP 8.0
- **Target:** QEMU x86_64
- **Toolchain:** SDP host tools (`mkifs`, `mkqnximage`, `qcc`) on your
  development host; QEMU for execution
- **License:** SDP 8.0 is free for non-commercial use. Create a myQNX
  account, apply for the non-commercial license at
  <https://www.qnx.com/getqnx>, then accept and deploy the license before
  installing/using the SDP.

Typical flow (full walkthrough in [CODELAB.md](CODELAB.md)):

```bash
# 1. Create and build a QEMU x86_64 image with the SDP tool
#    (customization snippets land in local/snippets/*.custom,
#     generated image/build artifacts in output/)
mkqnximage --type=qemu --arch=x86_64 --build
mkqnximage --type=qemu --arch=x86_64 --run   # boot it under QEMU

# 2. Analyze a build file with BootLens (host-only, no SDP needed)
python3 -m bootlens analyze path/to/your.build --html report.html

# 3. Build the IPC probe for the target, add the single binary to the
#    image, reboot, and run it from the target shell
cd qnx-target && make        # qcc -Vgcc_ntox86_64 (Makefile default) -> ./ipc_probe
./ipc_probe 10000            # on target: ipc_probe: 10000 round trips, avg … us, min … us, max … us
```

### Verification status

- The **host analyzer** is plain Python 3 (standard library only) and is
  exercised against `examples/good-qemu.build` and `examples/racy.build`.
  Verified results: `good-qemu.build` (lint-clean example, not a bootable
  image) -> 0 findings, simulated boot-ready ~1.74s (estimate);
  `racy.build` -> 13 findings (3 errors, 10 warnings) covering
  BL001-BL010, simulated boot-ready ~2.43s (estimate). The unit test
  suite passes: `python3 -m unittest discover -s tests` -> 49 tests, OK.
- **QNX SDP 8.0 + QEMU boot verified on a Windows host (2026-12-12/13).**
  QNX SDP 8.0 was installed (QNX Software Center, `D:\qnx800`) and
  `mkqnximage --type=qemu --arch=x86_64 --build` generated the image
  successfully. The Windows build of QEMU does not support the
  `rng-random` object that `mkqnximage --run` passes, so the image was
  booted with the equivalent manual command (random-number device
  omitted):

  ```
  qemu-system-x86_64 -smp 2 -cpu max -m 1G ^
    -drive file=output/disk-qemu.vmdk,if=ide,id=drv0 ^
    -nographic -kernel output/ifs.bin -serial mon:stdio
  ```

  QNX 8.0.0 (x86_64) reached `Startup complete` and a root shell;
  `uname -a` printed
  `QNX noname 8.0.0 2026/10/30-09:10:05EDT x86pc x86_64`, and `pidin`
  showed the expected services (`io-sock`, `sshd`, `qconn`, `mqueue`,
  `io-usb-otg`, ...). Networking was not exercised in this run: the
  manual command added no virtio-net device, so `vtnet0` did not exist
  and DHCP/sshd had no interface — a limitation of this boot command,
  recorded here rather than hidden.

  ![QNX 8.0 booting under QEMU to Startup complete](docs/evidence/qnx-qemu-boot.png)
  ![uname -a on the QNX 8.0 QEMU target](docs/evidence/qnx-uname.png)
  ![pidin on the QNX 8.0 QEMU target](docs/evidence/qnx-pidin.png)

- The **QNX target IPC probe** in `qnx-target/` compiles cleanly with
  the real SDP 8.0 toolchain:
  `qcc -Vgcc_ntox86_64 -O2 -Wall -o ipc_probe ipc_probe.c` produced a
  13,968-byte binary with no warnings. It has **not yet been run on
  the QNX target** — no round-trip numbers are claimed until that run
  is recorded.

  ![ipc_probe compiled with the SDP 8.0 qcc toolchain](docs/evidence/qnx-probe-build.png)

## Repository layout

```
bootlens/            Python package: .build parser, dependency graph,
                     BL001–BL010 rules, HTML/SVG report, timeline simulation
examples/
  good-qemu.build    lint-clean QEMU x86_64-style build file (not bootable)
  racy.build         deliberately racy build file for demonstration
qnx-target/          native message-passing IPC probe (C) + Makefile
docs/evidence/       QEMU boot / uname / pidin / probe-build screenshots
README.md            this file
CODELAB.md           90-minute hands-on tutorial
DEMO_SCRIPT.md       <3-minute demo video script
SUBMISSION.md        Devpost submission draft
LICENSE              MIT license
assets/report-racy.png  screenshot of a real generated report
demo.mp4             demo video (< 3 min; see DEMO_SCRIPT.md)
```

## License

MIT — see [LICENSE](LICENSE). Copyright (c) 2026 BootLens contributors.
