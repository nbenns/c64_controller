CC ?= gcc
CFLAGS ?= -O2 -Wall -Wextra -std=c99 -Ihost/c/include

.PHONY: all help host-lib host-test host-dry-run run-vice verify deploy discover c64 clean

help:
	@echo "Targets:"
	@echo "  make host-lib     - Build portable C library host/c/libc64streamer.so"
	@echo "  make host-test    - Run host C and Python serialization unit tests"
	@echo "  make host-dry-run - Run host streamer CLI in dry-run test mode"
	@echo "  make run-vice     - Assemble c64/engine.prg and launch Flatpak VICE emulator"
	@echo "  make verify       - Run non-interactive automated verification suite"
	@echo "  make deploy       - Upload c64/engine.prg to Ultimate II+ via Ethernet FTP"
	@echo "  make discover     - Auto-scan local network for Ultimate II+ IP address"
	@echo "  make c64          - Build c64/engine.prg binary"
	@echo "  make clean        - Remove build artifacts"

all: c64 host-lib host-test

c64:
	python3 tools/assemble_prg.py

run-vice: c64
	python3 scripts/run_vice.py --stream

verify: c64
	python3 scripts/verify_vice.py

deploy: c64
	python3 scripts/deploy_c64.py --host 192.168.2.64

discover:
	python3 tools/discover_c64.py

clean:
	rm -rf host/c/libc64streamer.so host/c/build
