# /// script
# requires-python = ">=3.9"
# dependencies = ["pyserial"]
# ///
"""起動時のメッセージを記録するだけ。本体には何も送らない。使い方: uv run bootlog.py 分"""
import re, sys, time
from datetime import datetime
from pathlib import Path
import serial

PORT = "/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0"
path = Path(__file__).resolve().parent / "logs" / datetime.now().strftime("%Y%m%d-%H%M%S-boot.log")
end = time.monotonic() + float(sys.argv[1]) * 60
with path.open("w") as log:
    def out(text):
        text = re.sub(r"UUID:[0-9a-fA-F-]{36}", "UUID:<伏せ字>", text)
        line = f"{datetime.now():%H:%M:%S} {text}"
        print(line, flush=True); log.write(line + "\n"); log.flush()
    port = None
    while time.monotonic() < end:
        try:
            if port is None:
                port = serial.Serial(baudrate=115200, timeout=0.2, exclusive=True)
                port.dtr = False; port.rts = False; port.port = PORT; port.open()
                out("# 接続")
            raw = port.readline()
            if raw.strip():
                text = raw.decode("ascii", "replace").strip()
                out("< " + text)
        except (serial.SerialException, OSError):
            if port is not None and port.is_open:
                out("# 切断")
            port = None
            time.sleep(0.2)
    out("# 終了")
