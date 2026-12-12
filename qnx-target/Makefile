# BootLens QNX target probe.
#
# Requires a licensed QNX SDP 8.0 install (qcc on PATH, typically after
# sourcing qnxsdp-env.sh).  NOT YET TESTED ON A REAL SDP - written on a
# host without a licence; first build after licensing may need flag
# tweaks.  Default target is x86_64 (QEMU); for ARM64 boards use:
#   make QCC_TARGET=gcc_ntoaarch64le
QCC ?= qcc
QCC_TARGET ?= gcc_ntox86_64
CFLAGS ?= -O2 -Wall -Wextra

ipc_probe: ipc_probe.c
	$(QCC) -V$(QCC_TARGET) $(CFLAGS) -o $@ ipc_probe.c

clean:
	rm -f ipc_probe

.PHONY: clean
