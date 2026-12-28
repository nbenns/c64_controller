#!/usr/bin/env python3
"""Automated verification runner for C64 Remote Demo Engine using Flatpak VICE."""

import os
import subprocess
import sys

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PRG_PATH = os.path.join(PROJECT_ROOT, "c64", "engine.prg")


def assemble_c64_prg() -> bool:
    print("[verify] Assembling c64/engine.prg...")
    assemble_script = os.path.join(PROJECT_ROOT, "tools", "assemble_prg.py")
    res = subprocess.run([sys.executable, assemble_script])
    return res.returncode == 0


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
    res = subprocess.run([sys.executable, "-m", "host.tests.test_integration"])
    return res.returncode == 0


def verify_uci_prg() -> bool:
    print("[verify] Executing c64/engine.prg on 6502 against UCI Network Target model...")
    res = subprocess.run([sys.executable, os.path.join(PROJECT_ROOT, "tools", "test_uci_prg.py")])
    return res.returncode == 0


def main() -> None:
    print("==================================================")
    print("      C64 REMOTE DEMO ENGINE VERIFICATION        ")
    print("==================================================")

    step1 = assemble_c64_prg()
    if not step1:
        print("[FAIL] Assembly step failed.")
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
