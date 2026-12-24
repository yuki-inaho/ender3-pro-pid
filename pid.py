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
  restore LOG          info ログの設定を書き戻し、照合が一致したら M500
  autofile LOG         info ログの設定を auto0.g としてSDカードに書き、手動実行で確かめる
  level B              ベッドB℃で G28 → G29 → M420 S1 → M500（B≦60、ベッドは保温のまま）
  sd                   SDカードの一覧（M21 → M20）
  print NAME MIN       SDの NAME を印刷して見張る（MIN分で打ち切り、logs/STOP で中止）
  pos                  M114 → M105
  g CMD...             許可した命令を順に送る（温度は230℃まで、加熱は保持したまま）
  extrude S L F        S℃で安定後、F mm/min で L mm 押し出す → M104 S0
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
IGNORE = None  # 測定前だけ無視する既知の応答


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
    if IGNORE and IGNORE in line:
        return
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


def wait_ok(port, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        for line in read(port, 0.5):
            if line.startswith("ok"):
                return True
    return False


def extrude(port, target, total, feed):
    """target℃で安定させ、feed mm/min で total mm を 5 mm ずつ押し出す。"""
    send(port, f"M104 S{target}")
    start = time.monotonic()
    stable = 0
    while stable < 20:
        if time.monotonic() - start > 10 * 60:
            stop(port, "目標に到達せず")
        t = temp_of(send(port, "M105", 1.0))
        stable = stable + 1 if t and abs(t[0] - target) <= 2 else 0
    out("STABLE")
    send(port, "M83")
    temps = []
    done = 0
    while done < total:
        send(port, f"G1 E5 F{feed}", 0.2)
        out("> M400")
        port.write(b"M400\n")
        port.flush()
        if not wait_ok(port, 5 * 60 / feed * 60 + 30):
            stop(port, "押し出しが終わらない")
        done += 5
        t = temp_of(send(port, "M105", 0.6))
        if t:
            temps.append(t[0])
        out(f"EXTRUDED {done} mm")
    send(port, "M82")
    send(port, "M104 S0")
    send(port, "M105")
    out(f"STATS n={len(temps)} min={min(temps):.2f} max={max(temps):.2f}")


ALLOWED = re.compile(r"^(M104 S\d+|M105|M999|M119|M280 P0 S(?:10|90|160)|M114|M82|M83|G90|G91|M400|M18|M84|M106 S\d+|M107|M302( S\d+)?|M92|M501|M503|G1( [EF]-?[\d.]+)+|G1 Z\d{1,2} F300|G92 E0|M33 [\w~./-]+|M27|M29|M30 auto0\.g|M140 S(?:[0-5]?\d|60))$")


def gcode(port, cmds):
    """許可した命令だけを送る。M104 は 230 以下。各行のあと M400 で動作完了を待つ。"""
    for cmd in cmds:
        cmd = cmd.strip()
        if not ALLOWED.match(cmd):
            sys.exit(f"許可していない命令: {cmd}")
        m = re.match(r"M104 S(\d+)", cmd)
        if m and int(m.group(1)) > 230:
            sys.exit("230℃を超える設定は送らない")
        send(port, cmd, 0.3)
        if cmd.startswith("G1"):
            port.write(b"M400\n")
            port.flush()
            out("> M400")
            if not wait_ok(port, 300):
                stop(port, "動作が終わらない")
        send(port, "M105", 0.5)


SETTING = re.compile(r"< echo:\s*((?:M92|M20[013456]|M145|M301|M304|M413|M414|M603|M851) .+)$")


def settings_of(lines):
    found = (SETTING.search(line) for line in lines)
    return [m.group(1).strip() for m in found if m]


def restore(port, path):
    """info ログの設定を書き戻し、M503 と全項目が一致したときだけ M500 で保存する。

    メッシュ（G29 W）と M420 は原点復帰が必要なので対象外。G29 で測り直す。
    """
    want = settings_of(Path(path).read_text().splitlines())
    if len(want) < 14:
        sys.exit(f"設定が少なすぎる: {len(want)}")
    for cmd in want:
        send(port, cmd, 0.4)
    now = settings_of("< " + line for line in send(port, "M503", 3))
    diff = sorted(set(want) ^ set(now))
    if diff:
        out(f"DIFF {diff}")
        sys.exit("一致しないので保存しない")
    out(f"MATCH {len(want)} 項目")
    send(port, "M500", 2)
    send(port, "M501", 3)
    saved = settings_of("< " + line for line in send(port, "M503", 3))
    out("SAVED_OK" if set(saved) == set(want) else f"SAVED_DIFF {sorted(set(want) ^ set(saved))}")


def autofile(port, path):
    """設定だけを並べた auto0.g をSDカードに書く（起動時に自動実行される）。動作・加熱・M500 は入れない。"""
    want = settings_of(Path(path).read_text().splitlines())
    if len(want) < 14:
        sys.exit(f"設定が少なすぎる: {len(want)}")
    bad = [c for c in want if not re.match(r"M(92|20[0-6]|301|304|145|413|414|603|851)\b", c)]
    if bad:
        sys.exit(f"設定以外の命令がある: {bad}")
    send(port, "M21", 1.5)
    if any("AUTO0.G" in line.upper() for line in send(port, "M20", 3)):
        sys.exit("auto0.g がすでにある。上書きしない")
    send(port, "M110 N0", 0.4)
    if not any("Writing to file" in line for line in send(port, "M28 auto0.g", 2)):
        stop(port, "書き込みを始められない")
    # 書き込み中は行番号とチェックサムが必須（M29 だけは不要）
    for n, cmd in enumerate([*want, "M118 AUTO0 LOADED", "M117 AUTO0 LOADED"], 1):
        body = f"N{n} {cmd}"
        check_sum = 0
        for b in body.encode():
            check_sum ^= b
        send(port, f"{body}*{check_sum}", 0.4)
    send(port, "M29", 2)
    if not any("AUTO0.G" in line.upper() for line in send(port, "M20", 3)):
        sys.exit("書いたファイルが見つからない")
    # 1項目だけ仮の値にしてから実行し、戻ることを確かめる（保存はしない）
    send(port, "M851 Z-0.50", 0.5)
    send(port, "M23 auto0.g", 1.5)
    send(port, "M24", 5)
    now = settings_of("< " + line for line in send(port, "M503", 3))
    out("AUTOFILE_OK" if set(now) == set(want) else f"AUTOFILE_DIFF {sorted(set(want) ^ set(now))}")


def level(port, bed):
    """ベッドを温め、G28 → G29 → M420 S1 → M500。エラー応答があれば check() が止める。"""
    if bed > 60:
        sys.exit("ベッドは60℃まで")
    send(port, f"M140 S{bed}")
    send(port, "M104 S150")  # 測定中から温めておく。樹脂が垂れにくい温度
    end = time.monotonic() + 15 * 60
    while True:
        text = " ".join(send(port, "M105", 2.0))
        m = re.search(r"B:\s*([\d.]+)", text)
        if m and float(m.group(1)) >= bed - 0.5:
            break
        if time.monotonic() > end:
            send(port, "M140 S0")
            stop(port, "ベッドが温まらない")
    out("BED_READY")
    global IGNORE
    IGNORE = "Failed to enable Bed Leveling"  # メッシュがない状態の G28 で必ず出る
    for cmd, limit in (("G28", 180), ("G29", 600)):
        out(f"> {cmd}")
        port.write((cmd + "\n").encode())
        port.flush()
        if not wait_ok(port, limit):
            send(port, "M140 S0")
            stop(port, f"{cmd} が終わらない")
        out(f"DONE {cmd}")
    IGNORE = None
    send(port, "M420 S1", 1.0)
    send(port, "M500", 2)
    send(port, "M503", 3)
    send(port, "M114")
    out("LEVEL_OK")


def sdprint(port, name, minutes):
    """SDカードのファイルを印刷し、終わるまで温度と進みを記録する。

    logs/STOP を作るか、異常語・上限温度で M524（中止）とヒーター停止を送る。
    """
    flag = LOGS / "STOP"
    flag.unlink(missing_ok=True)
    opened = " ".join(send(port, f"M23 {name}", 2))
    if "File selected" not in opened:
        sys.exit("ファイルを開けない")
    send(port, "M24", 1)
    end = time.monotonic() + minutes * 60
    try:
        while time.monotonic() < end:
            lines = send(port, "M105", 2) + send(port, "M27", 3)
            text = " ".join(lines)
            if "Done printing" in text or "Not SD printing" in text:
                out("PRINT_DONE")
                break
            if flag.exists():
                raise RuntimeError("停止の指示")
        else:
            raise RuntimeError("時間切れ")
    except (RuntimeError, SystemExit) as e:
        for cmd in ("M524", "M104 S0", "M140 S0"):
            port.write((cmd + "\n").encode())
            port.flush()
            time.sleep(0.5)
        out(f"!! 印刷を中止: {e}")
        read_plain(port, 3)
        sys.exit(1)
    send(port, "M104 S0")
    send(port, "M140 S0")
    send(port, "M105")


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
            elif cmd == "extrude":
                extrude(port, int(args[0]), int(args[1]), int(args[2]))
            elif cmd == "g":
                gcode(port, args)
            elif cmd == "restore":
                restore(port, args[0])
            elif cmd == "autofile":
                autofile(port, args[0])
            elif cmd == "level":
                level(port, int(args[0]))
            elif cmd == "print":
                sdprint(port, args[0], int(args[1]))
            elif cmd == "sd":
                send(port, "M21", 3)
                send(port, "M20", 8)
            elif cmd == "pos":
                send(port, "M114")
                send(port, "M105")
            elif cmd == "save":
                send(port, "M500", 2)
                send(port, "M503", 3)
            else:
                sys.exit(f"不明: {cmd}")
        except KeyboardInterrupt:
            stop(port, "中断")


if __name__ == "__main__":
    main()
