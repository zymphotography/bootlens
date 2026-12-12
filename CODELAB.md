# BootLens Codelab: Find and Fix QNX Boot Races Before You Boot

**Time:** ~90 minutes · **Level:** beginner-friendly, no prior QNX experience
assumed · **Cost:** free (QNX SDP 8.0 non-commercial license)

In this codelab you will install the QNX SDP, create and boot a QEMU
x86_64 image with `mkqnximage`, study a deliberately racy `mkifs` build
file, use **BootLens** to diagnose the races from its dependency graph and
boot-timeline report, fix the races in a lint exercise copy with correct
`waitfor` synchronization, and finally build and run a native QNX
message-passing IPC probe on the generated image. Note the split: the
bootable image comes from `mkqnximage` (Step 3); the racy/lint-clean
example build files are teaching material for the analyzer, not complete
bootable images.

> **A note on expected output:** BootLens output quoted in Step 5 is
> captured from a real run of the shipped tool. Blocks marked *Expected
> (illustrative)* (SDP/QEMU/target steps) show the shape of what you
> should see; exact wording comes from those tools themselves. If your
> output differs in wording but matches in substance, you are on track.

## What you'll need

- A development host (Linux, macOS, or Windows) with Python 3.10+
- QEMU installed on the host
- A myQNX account (free, created in Step 1)
- ~90 minutes; the SDP download/install is the longest single chunk

## Roadmap

| Step | What | Time |
|---|---|---|
| 1 | Get the free QNX SDP 8.0 non-commercial license | 10 min |
| 2 | Install the SDP and verify the host tools | 15 min |
| 3 | Create a QEMU x86_64 image with `mkqnximage` | 10 min |
| 4 | Write a deliberately racy build file | 10 min |
| 5 | Diagnose it with BootLens | 15 min |
| 6 | Fix the races with `waitfor` (lint exercise) | 10 min |
| 7 | Build and run the IPC probe on target | 15 min |
| 8 | Read the final report like a reviewer | 5 min |

---

## Step 1 — Get the QNX SDP 8.0 license (10 min)

QNX SDP 8.0 is free for non-commercial use, but it is license-gated: you
need a myQNX account and an accepted, deployed license before the tools
will work.

1. Go to <https://www.qnx.com/getqnx> and create a myQNX account (or sign in).
2. Apply for the **non-commercial** QNX SDP 8.0 license.
3. When the license is issued, **accept** it and **deploy** it to your
   account/host as instructed on the portal. Accepting alone is not enough —
   the license must be deployed before installation completes cleanly.

**Checkpoint:** your myQNX account shows an SDP 8.0 non-commercial license in
an accepted/deployed state, and the SDP installer is downloadable.

**Troubleshooting**

- *No download link after applying:* license approval can take a little
  while; check the email on your myQNX account and the portal's license
  section again.
- *Installer later complains about licensing:* you probably accepted but did
  not deploy. Return to the portal and complete the deploy step.

## Step 2 — Install the SDP and verify the host tools (15 min)

1. Run the SDP 8.0 installer for your host OS and accept the defaults.
2. Open a fresh terminal and load the SDP environment (the installer prints
   the exact command for your platform; on POSIX shells it is typically
   sourcing `qnxsdp-env.sh` from the install directory). On Windows, from
   `cmd.exe`:

```bat
call D:\qnx800\qnxsdp-env.bat
```

   (adjust `D:\qnx800` to your actual install path).
3. Verify the tools this codelab uses are on your `PATH`:

```bash
which mkifs mkqnximage qcc
```

   On Windows: `where mkifs mkqnximage qcc`.

*Expected (illustrative):* three paths inside your SDP installation
directory.

**Checkpoint:** `mkifs`, `mkqnximage`, and `qcc` all resolve.

**Troubleshooting**

- *`command not found`:* the SDP environment is not loaded in this terminal.
  Re-source the env script; every new terminal needs it.
- *License errors from any tool:* revisit Step 1 — accept **and** deploy.

## Step 3 — Create a QEMU x86_64 image with `mkqnximage` (10 min)

`mkqnximage` generates a ready-to-boot QNX image for a given target type.
For this codelab the target is QEMU x86_64. Build first, then run:

```bash
mkdir -p ~/bootlens-lab && cd ~/bootlens-lab
mkqnximage --type=qemu --arch=x86_64 --build
```

*Expected (illustrative):* the tool generates the image under `output/`
(generated image and build artifacts) and writes customization snippets
to `local/snippets/*.custom` — those snippet files are where you later
add your own files/services to the generated image. Look at both
directories so you know where things live:

```bash
ls output/ local/snippets/
```

Now boot the generated image under QEMU:

```bash
mkqnximage --type=qemu --arch=x86_64 --run
```

Boot it once now, before changing anything, so you have a baseline
generated image that reaches a shell. This `mkqnximage` image — not the
example `.build` files in the BootLens repo — is the bootable artifact
for the rest of the codelab.

**Checkpoint:** QNX boots under QEMU and reaches a shell prompt. Exit QEMU
(`Ctrl-A x` in the serial console) and continue.

*Recorded run (2026-12-12/13, Windows host):* QNX 8.0.0 x86_64 reached
`Startup complete` and a root shell; `uname -a` and `pidin` output were
captured — screenshots in the repo README under `docs/evidence/`.

**Troubleshooting**

- *Windows QEMU rejects `rng-random`:* if `mkqnximage --run` fails with
  `Parameter 'qom-type' does not accept value 'rng-random'`, the Windows
  QEMU build lacks that object. Boot the generated image with the
  equivalent manual command (random-number device omitted), from the
  directory containing `output/`:

  ```bat
  qemu-system-x86_64 -smp 2 -cpu max -m 1G ^
    -drive file=output/disk-qemu.vmdk,if=ide,id=drv0 ^
    -nographic -kernel output/ifs.bin -serial mon:stdio
  ```

  Note: this command adds no virtio-net device, so `vtnet0` will not
  exist and networking is not exercised. If you need networking, add
  `-netdev user,id=net0 -device virtio-net-pci,netdev=net0` yourself.
- *QEMU not found:* install QEMU for your host OS and retry; the SDP does
  not bundle it.
- *Image does not boot:* regenerate with
  `mkqnximage --type=qemu --arch=x86_64 --build` into a clean directory
  before debugging anything else — do not hand-edit the generated image
  yet.

---

## Step 4 — Write a deliberately racy build file (10 min)

Clone BootLens and look at the two examples:

```bash
git clone https://github.com/zymphotography/bootlens
cd bootlens
ls examples/  # good-qemu.build  racy.build
```

Open `examples/racy.build`. It models a common real-world pattern: a network
stack and a serial driver are launched in the background, and consumers that
need `/dev/socket` and the serial device start immediately, with missing or
misplaced `waitfor` synchronization. Read it and, before running anything,
write down your own guesses:

1. Which consumer can start before its provider is ready?
2. Is any `waitfor` waiting for a path nobody provides?
3. Where can boot stall on a `waitfor` timeout (default 5s — `waitfor`
   never blocks forever) and then continue without the path ready?

Also skim `examples/good-qemu.build` — a lint-clean build file in the same
style, with correct synchronization. It is a lint example, not a complete
bootable image (it omits libraries and driver binaries a real image
needs); the diff between the two files is the whole lesson of this
codelab.

**Checkpoint:** you have a written list of suspected races to compare against
BootLens' findings in the next step.

## Step 5 — Diagnose with BootLens (15 min)

BootLens needs only Python 3 — no installation step:

```bash
python3 -m bootlens analyze examples/racy.build --html report.html --json report.json
```

Open `report.html` in your browser and work through it top to bottom:

1. **Findings.** Each finding names a rule (BL001–BL010), a severity, the
   build-file line, why it is a problem, and the offending line as
   evidence. Match them
   against your guesses from Step 4 — anything BootLens found that you
   missed is the point of the tool.
2. **Dependency graph (SVG).** Script commands → namespace paths, edges
   colour-coded: green = provides, amber = waitfor, red dashed = depends.
   Trace one racy consumer back to its provider with your finger.
3. **Boot-timeline simulation.** The Gantt view shows when each process
   starts and where it blocks. Find the moment an unsynchronized consumer
   slips in before its provider's path exists — that gap is the
   intermittent boot failure, made visible.

Captured terminal output from a real run — the racy example produces 13
findings (3 errors, 10 warnings) covering every rule BL001–BL010:

```
$ python3 -m bootlens analyze examples/racy.build --html report.html --json report.json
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

And the generated `report.html` findings table looks like this
(screenshot of the real report):

![BootLens HTML report for examples/racy.build](assets/report-racy.png)

The lint-clean example reports 0 findings (simulated boot-ready ~1.74s,
estimate):

```bash
python3 -m bootlens analyze examples/good-qemu.build --html good-report.html
```

```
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

**Checkpoint:** you can explain, for each finding in `report.html`, which
provider/consumer pair is involved and what goes wrong at boot. The
lint-clean example reports no findings.

**Troubleshooting**

- *`No module named bootlens`:* run the command from the repository root.
- *Report file not created:* check the `--html` path is writable; the
  analyzer itself never needs the SDP or QEMU.
- *Findings don't match this codelab:* you may be on a different revision of
  the examples — `git pull` and re-run; rule IDs are stable (BL001–BL010).

## Step 6 — Fix the races with `waitfor` (lint exercise, 10 min)

Now fix your copy of the racy build file. The pattern for every fix is the
same: **a consumer must `waitfor` its provider's path, with a timeout,
before it starts** — and the provider must actually be started (and included
in the image) before that point. (`reopen <path>` also blocks until the
path appears, default 5s, so BootLens counts it as synchronization too.)

> **Scope of this step:** `my.build` is a lint exercise. It is **not** a
> bootable image and you should not try to boot it directly — like the
> bundled examples it omits libraries, driver binaries and configuration
> a real image needs. The bootable image is the one `mkqnximage`
> generated in Step 3; to apply these lessons for real, put the corrected
> synchronization into that image's customization snippets
> (`local/snippets/*.custom`) and rebuild with
> `mkqnximage --type=qemu --arch=x86_64 --build`.

```bash
cp examples/racy.build my.build
# edit my.build: add/repair waitfor lines per the report's suggestions
python3 -m bootlens analyze my.build --html my-report.html
```

Iterate until the report is clean. Typical fixes you will make:

- Insert `waitfor /dev/socket <timeout>` between the backgrounded network
  stack and its first consumer (fixes BL002/BL009 races).
- Remove or correct a `waitfor` for a path nothing provides (BL001 — a
  warning, since a custom resource manager might provide it; here nothing
  does), and never place a `waitfor` before its provider is launched
  (BL002): the script stalls for the timeout (default 5s) before the
  provider can even start.
- Replace legacy `io-pkt`/`devnp-*` networking with `io-sock` (BL005),
  restore `procnto-smp-instr` to the bootstrap block (BL008), and start
  `slogger2` first (BL006).
- Clean up the image hygiene findings: duplicate target paths (BL003 —
  mkifs errors and exits unless `+dupignore` is in effect),
  world-writable entries (BL004), the interactive shell session (BL007 —
  or analyze with `--profile development` for a debug image), and
  absolute host source paths (BL010).

**Checkpoint:** BootLens reports no errors for `my.build` (explain any
remaining warnings rather than ignoring them), and the timeline
simulation now shows every consumer blocking until its provider is ready.
Diff `my.build` against `examples/good-qemu.build` — they should now agree
in structure, even if not byte-for-byte. Again: this proves the
synchronization logic, not that `my.build` boots.

**Troubleshooting**

- *One finding refuses to clear:* read its message and evidence line
  literally — the most common cause is a missing `waitfor` between a
  backgrounded provider and its consumer, or waiting on a path nothing
  in the image provides.
- *You fixed it by deleting the consumer:* that clears the finding but not
  the lesson; restore the consumer and synchronize it properly.

---

## Step 7 — Build and run the IPC probe on target (15 min)

A clean boot graph is necessary, not sufficient: the services also have to
talk. `qnx-target/` contains a small native QNX message-passing probe as
a **single binary**: a server thread creates a channel and the main
thread connects and exchanges synchronous send/receive/reply messages
with it. One process, one command — no separate client/server binaries
to start in the right order.

```bash
cd qnx-target
make        # qcc -Vgcc_ntox86_64 (Makefile default) -> ./ipc_probe
```

Then add the single `ipc_probe` binary to your generated image (via the
`local/snippets/*.custom` customization from Step 3), rebuild and boot:

```bash
mkqnximage --type=qemu --arch=x86_64 --build
mkqnximage --type=qemu --arch=x86_64 --run
```

From the target shell, run the probe:

```bash
./ipc_probe 10000
```

*Verification status:* the probe compiles cleanly with the real SDP 8.0
toolchain — `qcc -Vgcc_ntox86_64 -O2 -Wall -o ipc_probe ipc_probe.c`
produced a 13,968-byte binary with no warnings (2026-12-13, Windows host;
screenshot in the repo README under `docs/evidence/`). It has **not yet
been run on the QNX target**, so the output below is illustrative, not
measured.

*Expected (illustrative, not yet measured):* one line of round-trip
statistics, then a clean exit:

```
ipc_probe: 10000 round trips, avg <avg> us, min <min> us, max <max> us
```

If a round trip fails, the probe reports the failure and exits nonzero
without printing statistics over a partial sample.

**Checkpoint:** `./ipc_probe 10000` completes on the QEMU target and
prints its `ipc_probe: 10000 round trips, avg/min/max us` line — native
message passing works on the generated image.

**Troubleshooting**

- *`qcc: command not found`:* SDP environment not loaded (Step 2).
- *Binary missing on target:* confirm `ipc_probe` was added via the
  customization snippet and the image was rebuilt (`--build`) after
  adding it, then rebooted (`--run`).
- *`ChannelCreate`/`ConnectAttach`/`MsgSend` error:* the probe prints the
  failing call and exits nonzero with no statistics line; check you are
  running the freshly built binary on the QNX target, not on the host.

---

## Step 8 — Read the final report like a reviewer (5 min)

Regenerate the report for your lint-exercise build file and read it as if reviewing
someone else's image:

```bash
python3 -m bootlens analyze my.build --html final-report.html --json final-report.json
```

- Does every consumer edge in the graph have a matching `waitfor`?
- Does the timeline show bounded waits everywhere (every `waitfor`/`reopen`
  has a timeout — default 5s — and stalls are accounted for)?
- Would `report.json` let CI fail the build if a future edit reintroduces a
  race? (That is what the JSON output is for.)

**Checkpoint:** you can state, in one sentence each, what BL001–BL010 catch
and which of them your original racy file violated.

## What you learned

- QNX boot synchronization lives in the `mkifs` build file, and `waitfor` is
  the mechanism that turns background launches into a dependable order.
- Boot races are static properties of the build file: a dependency graph
  plus ten rules find them before the first boot, not after the first
  intermittent failure.
- A timeline simulation makes "sometimes it boots" into something you can
  point at.
- Native message passing is the IPC heartbeat of a QNX system, and a tiny
  probe is enough to smoke-test it on a fresh image.

## Next steps

- Run BootLens on a build file from your own project and triage the
  findings.
- Wire `--json` into CI so new races fail the build.
- Extend the rule set: what QNX boot failure mode would BL011 catch?

## Feedback

Issues and rule suggestions: https://github.com/zymphotography/bootlens/issues
