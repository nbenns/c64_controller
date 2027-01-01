#!/usr/bin/env python3
"""Automated verification runner for C64 Remote Demo Engine using Flatpak VICE."""

import os
import shutil
import subprocess
import sys

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PRG_PATH = os.path.join(PROJECT_ROOT, "c64", "engine.prg")
ASM_SRC = os.path.join(PROJECT_ROOT, "c64", "src", "engine.s")
ASM_OBJ = os.path.join(PROJECT_ROOT, "c64", "src", "engine.o")
ASM_DBG = os.path.join(PROJECT_ROOT, "c64", "engine.dbg")
ASM_CFG = os.path.join(PROJECT_ROOT, "c64", "c64-asm.cfg")
PRG_MAX_END = 0x3000  # Must stay strictly below Demo Screen Buffer A ($3000)


HOST_C_SRC = os.path.join(PROJECT_ROOT, "host", "c", "src", "c64_streamer.c")
HOST_C_INC = os.path.join(PROJECT_ROOT, "host", "c", "include")
HOST_C_LIB = os.path.join(PROJECT_ROOT, "host", "c", "libc64streamer.so")
HOST_C_TEST_SRC = os.path.join(PROJECT_ROOT, "host", "c", "tests", "test_streamer.c")
HOST_C_BUILD_DIR = os.path.join(PROJECT_ROOT, "host", "c", "build")
HOST_C_TEST_BIN = os.path.join(HOST_C_BUILD_DIR, "test_streamer")


def build_and_test_host_lib() -> bool:
    print("[verify] Building and testing host/c/libc64streamer.so...")
    cc = shutil.which("gcc") or shutil.which("cc")
    if not cc:
        print("[verify] ERROR: gcc not found in PATH. Install gcc (Fedora: sudo dnf install gcc).",
              file=sys.stderr)
        return False
    cflags = ["-O2", "-Wall", "-Wextra", "-std=c99", f"-I{HOST_C_INC}"]
    res = subprocess.run([cc, *cflags, "-fPIC", "-shared", "-o", HOST_C_LIB, HOST_C_SRC])
    if res.returncode != 0:
        return False
    os.makedirs(HOST_C_BUILD_DIR, exist_ok=True)
    res = subprocess.run([cc, *cflags, "-o", HOST_C_TEST_BIN, HOST_C_TEST_SRC, HOST_C_SRC])
    if res.returncode != 0:
        return False
    res = subprocess.run([HOST_C_TEST_BIN])
    if res.returncode != 0:
        return False
    res = subprocess.run([sys.executable, os.path.join(PROJECT_ROOT, "host", "python", "streamer.py"), "--test"])
    if res.returncode != 0:
        return False
    res = subprocess.run([sys.executable, os.path.join(PROJECT_ROOT, "host", "python", "demo.py"), "--test"])
    if res.returncode != 0:
        return False
    res = subprocess.run([sys.executable, os.path.join(PROJECT_ROOT, "host", "python", "bitmap.py"), "--test"])
    if res.returncode != 0:
        return False
    res = subprocess.run([sys.executable, os.path.join(PROJECT_ROOT, "host", "python", "av_stream.py"), "--test"])
    if res.returncode != 0:
        return False
    res = subprocess.run([sys.executable, os.path.join(PROJECT_ROOT, "host", "python", "movie.py"), "--test"])
    if res.returncode != 0:
        return False
    res = subprocess.run([sys.executable, "-m", "host.python.client", "--test"])
    if res.returncode != 0:
        return False
    res = subprocess.run([sys.executable, "-m", "host.python.canvas", "--test"])
    if res.returncode != 0:
        return False
    res = subprocess.run([sys.executable, "-m", "host.python.mcp_server", "--test"])
    if res.returncode != 0:
        return False
    res = subprocess.run([sys.executable, "-m", "host.python.lcars", "--test"])
    if res.returncode != 0:
        return False
    res = subprocess.run([sys.executable, "-m", "host.python.horror", "--test"])
    if res.returncode != 0:
        return False
    res = subprocess.run([sys.executable, "-m", "host.python.haunted_basic", "--test"])
    if res.returncode != 0:
        return False
    res = subprocess.run([sys.executable, "-m", "host.python.cyberpunk", "--test"])
    if res.returncode != 0:
        return False
    res = subprocess.run([sys.executable, "-m", "host.python.cyberpunk", "--test"])
    if res.returncode != 0:
        return False
    res = subprocess.run([sys.executable, "-m", "host.python.game", "--test"])
    if res.returncode != 0:
        return False
    res = subprocess.run([sys.executable, "-m", "host.python.dungeon", "--test"])
    if res.returncode != 0:
        return False
    res = subprocess.run([sys.executable, "-m", "host.python.dashboard", "--test"])
    if res.returncode != 0:
        return False
    res = subprocess.run([sys.executable, "-m", "host.python.science", "--test"])
    if res.returncode != 0:
        return False
    res = subprocess.run([sys.executable, "-m", "host.python.news_feed", "--test"])
    if res.returncode != 0:
        return False
    res = subprocess.run([sys.executable, "-m", "host.python.fire", "--test"])
    if res.returncode != 0:
        return False
    res = subprocess.run([sys.executable, "-m", "host.python.ai_chat", "--test"])
    if res.returncode != 0:
        return False
    res = subprocess.run([sys.executable, "-m", "host.python.youtube", "--test"])
    return res.returncode == 0


def assemble_c64_prg() -> bool:
    print("[verify] Assembling c64/engine.prg with ca65 + ld65...")
    ca65 = shutil.which("ca65")
    ld65 = shutil.which("ld65")
    if not ca65 or not ld65:
        print("[verify] ERROR: ca65/ld65 not found in PATH. Install cc65 (Fedora: sudo dnf install cc65).",
              file=sys.stderr)
        return False
    res = subprocess.run([ca65, "-g", "-t", "none", "-o", ASM_OBJ, ASM_SRC])
    if res.returncode != 0:
        return False
    res = subprocess.run([ld65, "-C", ASM_CFG, "--dbgfile", ASM_DBG, "-o", PRG_PATH, ASM_OBJ])
    if res.returncode != 0:
        return False
    size = os.path.getsize(PRG_PATH)
    end_addr = 0x0801 + (size - 2)
    print(f"[verify] Built {PRG_PATH} ({size} bytes, $0801–${end_addr:04X})")
    if end_addr >= PRG_MAX_END:
        print(f"[verify] ERROR: engine.prg ends at ${end_addr:04X}, colliding with buffer at ${PRG_MAX_END:04X}!",
              file=sys.stderr)
        return False
    return True


def verify_vice_execution() -> bool:
    print("[verify] Launching VICE Flatpak headless execution check...")

    cmd = [
        "flatpak", "run", "net.sf.VICE",
        "-limitcycles", "2000000",
        "-autostart", PRG_PATH
    ]

    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    combined_output = (res.stdout or "") + "\n" + (res.stderr or "")

    # Verify key autostart milestones in output
    if "recognized as program" in combined_output.lower() or "autostarting" in combined_output.lower():
        print("[verify] VICE Autostart Log Check: PASSED (Loaded and executed engine.prg)")
        return True
    else:
        print("[verify] VICE Autostart Log Check: FAILED", file=sys.stderr)
        print("--- Output preview ---")
        print(combined_output[:1000])
        return False


def verify_udp_integration() -> bool:
    print("[verify] Running network integration test...")
    res = subprocess.run([sys.executable, "-m", "host.python.tests.test_integration"])
    return res.returncode == 0


def verify_consistency() -> bool:
    print("[verify] Checking cross-language chunk IDs, ZP overlaps & memory map...")
    res = subprocess.run([sys.executable, os.path.join(PROJECT_ROOT, "tools", "check_consistency.py")])
    return res.returncode == 0


def verify_uci_prg() -> bool:
    print("[verify] Executing c64/engine.prg on 6502 against UCI Network Target model...")
    res = subprocess.run([sys.executable, os.path.join(PROJECT_ROOT, "tools", "test_uci_prg.py")])
    return res.returncode == 0


def main() -> None:
    print("==================================================")
    print("      C64 REMOTE DEMO ENGINE VERIFICATION        ")
    print("==================================================")

    step0 = build_and_test_host_lib()
    if not step0:
        print("[FAIL] Host C library build/test step failed.")
        sys.exit(1)

    step1 = assemble_c64_prg()
    if not step1:
        print("[FAIL] Assembly step failed.")
        sys.exit(1)

    if not verify_consistency():
        print("[FAIL] Consistency check failed.")
        sys.exit(1)

    step2 = verify_udp_integration()
    if not step2:
        print("[FAIL] UDP Integration test failed.")
        sys.exit(1)

    step3 = verify_uci_prg()
    if not step3:
        print("[FAIL] UCI PRG execution test failed.")
        sys.exit(1)

    step4 = verify_vice_execution()
    if not step4:
        print("[FAIL] VICE Emulator execution failed.")
        sys.exit(1)

    print("[verify] Note: VICE check is an autostart smoke test only; VICE has no Ultimate II+ UCI.")
    print("==================================================")
    print(" 🎉 ALL AUTOMATED VERIFICATION CHECKS PASSED!     ")
    print("==================================================")
    sys.exit(0)


if __name__ == "__main__":
    main()
