#!/usr/bin/env python3
"""Deploy c64/engine.prg directly to Ultimate II+ cartridge over Ethernet FTP."""

import argparse
import ftplib
import os
import sys

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PRG_PATH = os.path.join(PROJECT_ROOT, "c64", "engine.prg")


def deploy(host: str, filename: str = "engine.prg") -> bool:
    if not os.path.exists(PRG_PATH):
        print(f"[deploy] ERROR: File not found: {PRG_PATH}", file=sys.stderr)
        return False

    print(f"[deploy] Connecting to Ultimate II+ FTP server at {host}:21...")
    try:
        ftp = ftplib.FTP(host, timeout=10)
        ftp.login("anonymous", "")

        # Try changing to writable directory on Ultimate II+ (Temp, Usb, Flash)
        writable_dirs = ["Temp", "Usb", "USB", "Flash", "sd", "SD"]
        target_dir = None

        root_dirs = []
        try:
            root_dirs = ftp.nlst()
        except Exception:
            pass

        for d in writable_dirs:
            try:
                ftp.cwd(f"/{d}")
                target_dir = f"/{d}"
                print(f"[deploy] Found writable folder: {target_dir}")
                break
            except Exception:
                continue

        with open(PRG_PATH, "rb") as f:
            print(f"[deploy] Uploading {filename} to {target_dir or '/'} ({os.path.getsize(PRG_PATH)} bytes)...")
            ftp.storbinary(f"STOR {filename}", f)

        ftp.quit()
        print(f"[deploy] SUCCESS! {filename} uploaded to Ultimate II+ at {target_dir or ''}/{filename}.")
        print("[deploy] Now select 'engine.prg' in the Ultimate II+ screen menu under Temp/ (or Usb/) and press RETURN!")
        return True
    except Exception as e:
        print(f"[deploy] ERROR: FTP upload failed: {e}", file=sys.stderr)
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description="Upload PRG to Ultimate II+ Ethernet FTP")
    parser.add_argument("--host", default="10.0.0.34", help="Ultimate II+ IP address")
    args = parser.parse_args()

    success = deploy(args.host)
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
