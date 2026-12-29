#!/usr/bin/env python3
"""Automation script to compile c64/engine.prg and launch Flatpak VICE emulator with test streamer."""

import argparse
import os
import subprocess
import sys
import time


def main() -> None:
    parser = argparse.ArgumentParser(description="Run C64 Demo Engine in Flatpak VICE Emulator")
    parser.add_argument("--stream", action="store_true", help="Launch UDP streamer alongside VICE")
    parser.add_argument("--stream-audio", action="store_true", help="Stream live SID audio arpeggio frames")
    parser.add_argument("--stream-text", action="store_true", help="Stream double-buffered text frames")
    parser.add_argument("--host", default="127.0.0.1", help="Target host/IP for streamer")
    parser.add_argument("--port", type=int, default=6400, help="Target UDP port")
    args = parser.parse_args()

    project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    prg_path = os.path.join(project_root, "c64", "engine.prg")

    # Step 1: Compile unified engine.prg with ca65 + ld65
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from verify_vice import assemble_c64_prg

    print("[runner] Assembling unified c64/engine.prg...")
    if not assemble_c64_prg():
        print("[runner] Assembly failed!", file=sys.stderr)
        sys.exit(1)

    # Step 2: Command to launch Flatpak VICE
    vice_cmd = [
        "flatpak", "run", "net.sf.VICE",
        "-autostart", prg_path
    ]

    print(f"[runner] Launching VICE Flatpak with autostart: {prg_path}")
    vice_proc = subprocess.Popen(vice_cmd)

    # Step 3: Stream test packets if requested
    if args.stream or args.stream_audio or args.stream_text:
        time.sleep(1.5)  # Allow VICE to finish booting BASIC
        print(f"[runner] Launching host streamer to {args.host}:{args.port}...")
        streamer_script = os.path.join(project_root, "host", "python", "streamer.py")
        cmd_args = [sys.executable, streamer_script, "--host", args.host, "--port", str(args.port)]
        if args.stream_audio:
            cmd_args.append("--stream-audio")
        elif args.stream_text:
            cmd_args.append("--stream-text")
        else:
            cmd_args.extend(["--ping", "--token", "3"])
        subprocess.run(cmd_args)

    vice_proc.wait()


if __name__ == "__main__":
    main()
