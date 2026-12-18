#!/usr/bin/env python3
"""Simulated lab analyzer: sends QC results to the interface over ASTM E1381/E1394 or HL7 MLLP.

Examples:
  python simulator/instrument_sim.py --protocol astm --port 15001 --sample-id QC-L1 \
      --analyte GLU:95:2.5:mg/dL --analyte NA:138:1.5:mmol/L --count 5
  python simulator/instrument_sim.py --protocol hl7 --port 15002 --sample-id QC-L2 \
      --analyte K:6.5:0.2:mmol/L --scenario shift --count 6 --interval 2
"""
from __future__ import annotations

import argparse
import os
import random
import socket
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from qcint.parsers import astm, hl7  # noqa: E402  (framing helpers shared with the server)


def build_astm_message(sample_id: str, results: list[tuple[str, float, str]], when: datetime) -> str:
    ts = when.strftime("%Y%m%d%H%M%S")
    recs = ["H|\\^&|||SimAnalyzer^1.0|||||||P|1|" + ts, "P|1", f"O|1|{sample_id}||^^^ALL|||{ts}"]
    for i, (code, value, unit) in enumerate(results, 1):
        recs.append(f"R|{i}|^^^{code}|{value}|{unit}||N||F||||{ts}")
    recs.append("L|1|N")
    return "\r".join(recs) + "\r"


def build_hl7_message(sample_id: str, results: list[tuple[str, float, str]], when: datetime) -> str:
    ts = when.strftime("%Y%m%d%H%M%S")
    segs = [f"MSH|^~\\&|SIM|LAB|QCINT|LAB|{ts}||ORU^R01|SIM{ts}{random.randint(0, 9999):04d}|P|2.5",
            f"OBR|1||{sample_id}|QC|||{ts}"]
    for i, (code, value, unit) in enumerate(results, 1):
        segs.append(f"OBX|{i}|NM|{code}||{value}|{unit}|||||F|||{ts}")
    return "\r".join(segs) + "\r"


def send_astm(host: str, port: int, message: str) -> None:
    with socket.create_connection((host, port), timeout=10) as sock:
        def expect_ack() -> bool:
            b = sock.recv(1)
            if not b:
                raise ConnectionError("server closed the connection")
            return b[0] == astm.ACK

        sock.sendall(bytes([astm.ENQ]))
        if not expect_ack():
            raise ConnectionError("server did not ACK ENQ")
        for frame in astm.build_frames(message):
            for attempt in range(3):
                sock.sendall(frame)
                if expect_ack():
                    break
            else:
                raise ConnectionError("frame rejected 3 times (NAK)")
        sock.sendall(bytes([astm.EOT]))


def send_hl7(host: str, port: int, message: str) -> str:
    with socket.create_connection((host, port), timeout=10) as sock:
        sock.sendall(hl7.wrap(message))
        framer, replies = hl7.MllpFramer(), []
        while not replies:
            data = sock.recv(4096)
            if not data:
                raise ConnectionError("no ACK received")
            replies = framer.feed(data)
        return replies[0]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--protocol", choices=["astm", "hl7"], required=True)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--sample-id", required=True, help="specimen ID of the control (must match a control lot's Sample ID)")
    ap.add_argument("--analyte", action="append", required=True, metavar="CODE:MEAN:SD:UNIT",
                    help="analyte to simulate (repeatable)")
    ap.add_argument("--count", type=int, default=1, help="number of runs to send")
    ap.add_argument("--interval", type=float, default=0.0, help="seconds between runs")
    ap.add_argument("--scenario", choices=["normal", "shift", "drift", "outlier"], default="normal",
                    help="shift: +2.5 SD from the 3rd run; drift: +0.5 SD more each run; outlier: one run at +4 SD")
    ap.add_argument("--seed", type=int)
    args = ap.parse_args()
    rng = random.Random(args.seed)

    specs = []
    for a in args.analyte:
        try:
            code, mean, sd, unit = a.split(":", 3)
            specs.append((code, float(mean), float(sd), unit))
        except ValueError:
            ap.error(f"bad --analyte {a!r}; expected CODE:MEAN:SD:UNIT")

    for run in range(1, args.count + 1):
        results = []
        for code, mean, sd, unit in specs:
            offset = 0.0
            if args.scenario == "shift" and run >= 3:
                offset = 2.5 * sd
            elif args.scenario == "drift":
                offset = 0.5 * sd * (run - 1)
            elif args.scenario == "outlier" and run == max(2, args.count // 2):
                offset = 4.0 * sd
            results.append((code, round(rng.gauss(mean + offset, sd * 0.6), 3), unit))
        now = datetime.now()
        if args.protocol == "astm":
            send_astm(args.host, args.port, build_astm_message(args.sample_id, results, now))
            reply = "ACK"
        else:
            ack = send_hl7(args.host, args.port, build_hl7_message(args.sample_id, results, now))
            reply = ack.replace("\r", " | ").split("MSA|")[-1][:40]
        print(f"run {run}/{args.count}: sent " + ", ".join(f"{c}={v}" for c, v, _ in results) + f"  -> {reply}")
        if run < args.count and args.interval:
            time.sleep(args.interval)
    return 0


if __name__ == "__main__":
    sys.exit(main())
