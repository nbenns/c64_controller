#!/usr/bin/env python3
"""Scanner tool to auto-discover Ultimate II+ IP address on local network."""

import ipaddress
import socket
import sys
import threading

found_ips = []


def check_ip(ip_str: str, port: int = 21, timeout: float = 0.5) -> None:
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        result = sock.connect_ex((ip_str, port))
        if result == 0:
            # Check FTP banner if port 21
            banner = ""
            try:
                banner = sock.recv(64).decode("ascii", errors="ignore").strip()
            except Exception:
                pass
            sock.close()
            found_ips.append((ip_str, banner))
        else:
            sock.close()
    except Exception:
        pass


def discover_subnets() -> None:
    print("[discover] Scanning local network interfaces for Ultimate II+ FTP server...")

    # Get local IPs
    hostname = socket.gethostname()
    local_ips = []
    try:
        local_ips = socket.gethostbyname_ex(hostname)[2]
    except Exception:
        pass

    # Also try creating dummy socket to get primary route interface IP
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        primary_ip = s.getsockname()[0]
        s.close()
        if primary_ip not in local_ips:
            local_ips.append(primary_ip)
    except Exception:
        pass

    if not local_ips:
        print("[discover] Could not determine local IP interfaces.", file=sys.stderr)
        return

    threads = []
    for ip in local_ips:
        if ip.startswith("127."):
            continue

        network_str = f"{ip.rsplit('.', 1)[0]}.0/24"
        print(f"[discover] Scanning subnet {network_str}...")

        net = ipaddress.ip_network(network_str, strict=False)
        for host_ip in net.hosts():
            t = threading.Thread(target=check_ip, args=(str(host_ip), 21, 0.4))
            threads.append(t)
            t.start()
            if len(threads) >= 50:
                for tr in threads:
                    tr.join()
                threads = []

    for tr in threads:
        tr.join()

    print("\n==================================================")
    if found_ips:
        print(" 🎉 FOUND ULTIMATE II+ / FTP DEVICES ON NETWORK:")
        for ip, banner in found_ips:
            print(f"  ➜ IP: {ip} | Banner: {banner if banner else 'FTP Port 21 Open'}")
        print("==================================================")
        print(f"To deploy, run:\n  python3 scripts/deploy_c64.py --host {found_ips[0][0]}")
    else:
        print(" ❌ No FTP devices found on local subnets.")
        print(" Please check 'F2 -> Network Settings' on your C64 screen for the IP address.")
        print("==================================================")


if __name__ == "__main__":
    discover_subnets()
