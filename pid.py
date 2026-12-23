# /// script
# requires-python = ">=3.10"
# dependencies = ["pyserial==3.5"]
# ///
"""Ender-3 Pro ノズルPID調整用。サブコマンドを1つずつ実行する。

  info                 M105/M115/M503 を読む
  tune S C             M107 → M303 E0 S<S> C<C>（結果は適用しない）
  apply P I D          M301 で設定（保存しない）→ M503
  hold S SECONDS       M104 S<S> で保持試験 → M104 S0
  save                 M500 → M503
異常語・上限温度・時間切れで M108 / M104 S0 を送って終了する。
"""
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import serial

PORT = Path("/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0")
LOGS = Path(__file__).resolve().parent / "logs"
ALARM = re.compile(r"heating failed|thermal runaway|mintemp|maxtemp|printer halted|error", re.I)
TEMP = re.compile(r"T:\s*(-?[\d.]+)\s*/\s*(-?[\d.]+)")
LIMIT = 235.0

log = None


def out(line):
    stamp = datetime.now().strftime("%H:%M:%S")
    print(f"{stamp} {line}", flush=True)
    log.write(f"{stamp} {line}\n")
    log.flush()


def read(port, seconds):
    end = time.monotonic() + seconds
    lines = []
    while time.monotonic() < end:
        raw = port.readline()
        if raw:
            line = raw.decode("ascii", errors="replace").strip()
            if line:
                out(f"< {line}")
                lines.append(line)
                check(port, line)
    return lines


def stop(port, why):
    out(f"!! 中止: {why}")
    for cmd in ("M108", "M104 S0"):
        port.write((cmd + "\n").encode())
        port.flush()
        out(f"> {cmd}")
        time.sleep(0.3)
    read_plain(port, 2)
    sys.exit(f"中止: {why}")


def read_plain(port, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        raw = port.readline()
        if raw:
            out(f"< {raw.decode('ascii', errors='replace').strip()}")


def check(port, line):
    if ALARM.search(line) and "echo:" not in line.lower():
        stop(port, f"本体の警告: {line}")
    m = TEMP.search(line)
    if m and float(m.group(1)) > LIMIT:
        stop(port, f"上限温度超過 {m.group(1)}")


def send(port, cmd, wait=1.5):
    out(f"> {cmd}")
    port.write((cmd + "\n").encode())
    port.flush()
    return read(port, wait)


def temp_of(lines):
    for line in reversed(lines):
        m = TEMP.search(line)
        if m:
            return float(m.group(1)), float(m.group(2))
    return None


def open_port():
    port = serial.Serial(baudrate=115200, timeout=0.2, write_timeout=2, exclusive=True)
    port.dtr = False
    port.rts = False
    port.port = str(PORT)
    port.open()
    read(port, 2.0)
    return port


def info(port):
    send(port, "M105")
    send(port, "M115", 2)
    send(port, "M503", 3)


def tune(port, target, cycles):
    send(port, "M107")
    out(f"> M303 E0 S{target} C{cycles}")
    port.write(f"M303 E0 S{target} C{cycles}\n".encode())
    port.flush()
    end = time.monotonic() + 20 * 60
    result = {}
    while time.monotonic() < end:
        for line in read(port, 1):
            for key in ("Kp", "Ki", "Kd"):
                m = re.search(rf"DEFAULT_{key}\s+([\d.]+)", line)
                if m:
                    result[key] = m.group(1)
            if "PID Autotune failed" in line:
                stop(port, line)
            if line.startswith("ok") and len(result) == 3:
                send(port, "M104 S0")
                send(port, "M105")
                out(f"RESULT P{result['Kp']} I{result['Ki']} D{result['Kd']}")
                return
    stop(port, "時間切れ（20分）")


def hold(port, target, seconds):
    send(port, "M107")
    send(port, f"M104 S{target}")
    start = time.monotonic()
    reached = None
    temps = []
    while time.monotonic() - start < 15 * 60:
        t = temp_of(send(port, "M105", 1.0))
        if not t:
            continue
        now = time.monotonic() - start
        if reached is None and t[0] >= target - 0.5:
            reached = now
            out(f"REACHED {now:.1f}s")
        if reached is not None:
            temps.append(t[0])
            if now - reached >= seconds:
                break
    send(port, "M104 S0")
    send(port, "M105")
    if reached is None:
        sys.exit("目標に到達せず")
    out(f"STATS n={len(temps)} min={min(temps):.2f} max={max(temps):.2f} "
        f"mean={sum(temps)/len(temps):.2f} reach_s={reached:.1f}")


def main():
    global log
    cmd, *args = sys.argv[1:]
    LOGS.mkdir(exist_ok=True)
    name = datetime.now().strftime("%Y%m%d-%H%M%S") + f"-{cmd}.log"
    log = open(LOGS / name, "w")
    out(f"# {' '.join(sys.argv[1:])}")
    with open_port() as port:
        try:
            if cmd == "info":
                info(port)
            elif cmd == "tune":
                tune(port, int(args[0]), int(args[1]))
            elif cmd == "apply":
                p, i, d = args
                send(port, f"M301 P{p} I{i} D{d}")
                send(port, "M503", 3)
            elif cmd == "hold":
                hold(port, int(args[0]), int(args[1]))
            elif cmd == "save":
                send(port, "M500", 2)
                send(port, "M503", 3)
            else:
                sys.exit(f"不明: {cmd}")
        except KeyboardInterrupt:
            stop(port, "中断")


if __name__ == "__main__":
    main()
