#!/usr/bin/env python3
"""Minimal multicast sender / receiver for the lab hosts.

  mcast send 239.1.1.1                     send 10 packets/s until Ctrl-C
  mcast recv 239.1.1.1                     join (*,G)
  mcast recv 232.1.1.1 -s 192.168.1.10     join (S,G) with IGMPv3 (SSM)

The receiver prints the TTL of each packet whenever it changes. The sender
starts at 64, so the TTL shows how many routers the packet went through.
"""
import argparse
import signal
import socket
import struct
import time

IP_ADD_SOURCE_MEMBERSHIP = 39  # Linux value; not exported by every Python
IP_RECVTTL = 12


def iface_addr(name):
    import fcntl
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    return fcntl.ioctl(s.fileno(), 0x8915, struct.pack("256s", name.encode()))[20:24]


def send(a):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, iface_addr(a.iface))
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, a.ttl)
    seq = 0
    start = time.monotonic()
    print(f"sending to {a.group}:{a.port} at {a.rate}/s, ttl {a.ttl}", flush=True)
    while not a.count or seq < a.count:
        s.sendto(struct.pack("!Q", seq), (a.group, a.port))
        seq += 1
        time.sleep(max(0, start + seq / a.rate - time.monotonic()))
    print(f"sent {seq}", flush=True)


def recv(a):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.setsockopt(socket.IPPROTO_IP, IP_RECVTTL, 1)
    s.bind((a.group, a.port))
    group, local = socket.inet_aton(a.group), iface_addr(a.iface)
    if a.source:
        s.setsockopt(socket.IPPROTO_IP, IP_ADD_SOURCE_MEMBERSHIP,
                     group + local + socket.inet_aton(a.source))
    else:
        s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, group + local)
    label = f"({a.source or '*'},{a.group})"
    print(f"joined {label}", flush=True)

    t0 = time.monotonic()
    flows = {}  # source -> [received, lost, duplicated, next_seq, ttl, last_time]
    try:
        while True:
            left = a.time - (time.monotonic() - t0) if a.time else None
            if left is not None and left <= 0:
                break
            s.settimeout(left)
            try:
                data, anc, _, (src, _) = s.recvmsg(64, 64)
            except socket.timeout:
                break
            now = time.monotonic()
            ttl = next((struct.unpack("i", d)[0] for lv, t, d in anc
                        if lv == socket.IPPROTO_IP and t == socket.IP_TTL), None)
            seq = struct.unpack("!Q", data[:8])[0]
            f = flows.get(src)
            if f is None or seq == 0:
                f = flows[src] = [0, 0, 0, seq, None, now]
            if ttl != f[4]:
                print(f"{now - t0:7.2f}s  from {src}  seq {seq}  ttl {ttl}", flush=True)
                f[4] = ttl
            if seq < f[3]:
                f[2] += 1
                continue
            if seq > f[3]:
                f[1] += seq - f[3]
                print(f"{now - t0:7.2f}s  from {src}  lost {seq - f[3]} packets "
                      f"({now - f[5]:.1f}s gap)", flush=True)
            f[0] += 1
            f[3], f[5] = seq + 1, now
    except KeyboardInterrupt:
        pass
    if not flows:
        print("received nothing")
    for src, f in sorted(flows.items()):
        print(f"{label} from {src}: received {f[0]}, lost {f[1]}, duplicated {f[2]}")


p = argparse.ArgumentParser(description=__doc__,
                            formatter_class=argparse.RawDescriptionHelpFormatter)
sub = p.add_subparsers(dest="cmd", required=True)
for name in ("send", "recv"):
    c = sub.add_parser(name)
    c.add_argument("group")
    c.add_argument("-p", "--port", type=int, default=5000)
    c.add_argument("-i", "--iface", default="eth1")
    if name == "send":
        c.add_argument("-r", "--rate", type=float, default=10, help="packets per second")
        c.add_argument("-c", "--count", type=int, default=0, help="0 = until Ctrl-C")
        c.add_argument("--ttl", type=int, default=64)
    else:
        c.add_argument("-s", "--source", help="SSM source address")
        c.add_argument("-t", "--time", type=float, default=0, help="seconds, 0 = until Ctrl-C")
args = p.parse_args()
# `docker exec` without -t and `timeout` stop the process with SIGTERM
signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt))
try:
    send(args) if args.cmd == "send" else recv(args)
except KeyboardInterrupt:
    pass
