CC ?= gcc
CFLAGS ?= -O2 -Wall -Wextra -std=c99 -Ihost/c/include

.PHONY: all help host-lib host-test host-dry-run rust rust-test run-vice verify deploy discover c64 clean

help:
	@echo "Targets:"
	@echo "  make host-lib     - Build portable C library host/c/libc64streamer.so"
	@echo "  make host-test    - Run host C and Python serialization unit tests"
	@echo "  make rust         - Build Rust host binaries in host/rust/ (links libc64streamer.so)"
	@echo "  make rust-test    - Run Rust unit tests (requires rustc + cargo)"
	@echo "  make host-dry-run - Run host streamer CLI in dry-run test mode"
	@echo "  make run-vice     - Assemble c64/engine.prg and launch Flatpak VICE emulator"
	@echo "  make verify       - Run non-interactive automated verification suite"
	@echo "  make deploy       - Upload c64/engine.prg to Ultimate II+ via Ethernet FTP"
	@echo "  make discover     - Auto-scan local network for Ultimate II+ IP address"
	@echo "  make c64          - Build c64/engine.prg binary"
	@echo "  make clean        - Remove build artifacts"

all: c64 host-lib host-test

host-lib: host/c/libc64streamer.so

host/c/libc64streamer.so: host/c/src/c64_streamer.c host/c/include/c64_streamer.h
	$(CC) $(CFLAGS) -fPIC -shared -o $@ host/c/src/c64_streamer.c

host-test: host-lib
	mkdir -p host/c/build
	$(CC) $(CFLAGS) -o host/c/build/test_streamer host/c/tests/test_streamer.c host/c/src/c64_streamer.c
	./host/c/build/test_streamer
	python3 host/python/streamer.py --test
	python3 host/python/demo.py --test
	python3 host/python/bitmap.py --test
	python3 host/python/av_stream.py --test
	python3 host/python/movie.py --test
	python3 -m host.python.client --test
	python3 -m host.python.canvas --test
	python3 -m host.python.mcp_server --test
	python3 -m host.python.lcars --test
	python3 -m host.python.horror --test
	python3 -m host.python.haunted_basic --test
	python3 -m host.python.cyberpunk --test
	python3 -m host.python.game --test
	python3 -m host.python.dungeon --test
	python3 -m host.python.dashboard --test
	python3 -m host.python.science --test
	python3 -m host.python.news_feed --test
	python3 -m host.python.fire --test

host-dry-run: host-lib
	python3 host/python/streamer.py --dry-run --ping

rust: host-lib
	cargo build --release --manifest-path host/rust/Cargo.toml

rust-test: host-lib
	cargo test --manifest-path host/rust/Cargo.toml

c64: c64/src/engine.s c64/c64-asm.cfg $(wildcard c64/src/*.inc)
	ca65 -g -t none -o c64/src/engine.o c64/src/engine.s
	ld65 -C c64/c64-asm.cfg --dbgfile c64/engine.dbg -o c64/engine.prg c64/src/engine.o

run-vice: c64 host-lib
	python3 scripts/run_vice.py --stream

verify: c64 host-lib
	python3 scripts/verify_vice.py

deploy: c64
	python3 scripts/deploy_c64.py --host 192.168.2.64

discover:
	python3 tools/discover_c64.py

clean:
	rm -rf host/c/libc64streamer.so host/c/build host/rust/target c64/src/engine.o c64/engine.prg c64/engine.dbg c64/engine.map c64/engine.lst
