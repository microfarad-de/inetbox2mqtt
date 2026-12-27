#!/usr/bin/env python3
"""Records the LIN traffic, in order to compare the simulated CP Plus with a real one

Runs inetbox2mqtt including all of its functions, the service must be stopped meanwhile:

    svc -d /service/inetbox2mqtt
    python3 /data/inetbox2mqtt/test/tools/record_lin.py record /tmp/lin.txt     # Stop using Ctrl+C
    svc -u /service/inetbox2mqtt

Convert the recording into a trace for the tests, optionally only a part of it:

    record_lin.py convert /tmp/lin.txt test/traces/name.txt [<start in s> <end in s>]
"""
import os
import signal
import sys
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.realpath(__file__)), '../..'))


def record(name):
    sys.dont_write_bytecode = True
    sys.path[:0] = [os.path.join(ROOT, 'src'), os.path.join(ROOT, 'lib')]
    import serial
    start = time.monotonic()

    with open(name, 'w') as out:
        class Recorder(serial.Serial):
            def read(self, size=1):
                data = super().read(size)
                if data:
                    out.write(f'{time.monotonic() - start:.4f} < {bytes(data).hex()}\n')
                return data

            def write(self, data):
                out.write(f'{time.monotonic() - start:.4f} > {bytes(data).hex()}\n')
                return super().write(data)

        serial.Serial = Recorder
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        import connect
        import main
        w = connect.Connect()
        w.rel_no = main.REL_NO
        w.connect()
        try:
            main.run(w)
        except KeyboardInterrupt:
            pass


def convert(source, target, start='0', end='inf'):
    """Combine the bytes to frames, each one starts with 00 55 or is the echo of an answer"""
    frames = []
    with open(source) as f:
        for line in f:
            if line.count(' ') != 2 or not line.endswith('\n'):
                continue  # Incomplete last line
            when, direction, data = line.split()
            if not float(start) <= float(when) <= float(end):
                continue
            data = bytes.fromhex(data)
            if direction == '>' or not frames or frames[-1][0] == '>':
                frames.append([direction, bytearray(data)])
                continue
            for byte in data:
                current = frames[-1][1]
                # 00 55 may also be part of the data, thus only accept it after a complete frame:
                # 3 bytes without data, 12 bytes with data or 9 bytes for the echo of an answer
                length = len(current) - 1
                complete = (3, 12) if current[:2] == b'\0\x55' else (9,)
                if byte == 0x55 and current[-1:] == b'\0' and (length in complete or length > 12):
                    current.pop()
                    frames.append(['<', bytearray(b'\0\x55')])
                else:
                    current.append(byte)
    # Start with the first poll and end with an answer
    while frames and frames[0][1] != bytes.fromhex('0055d8'):
        frames.pop(0)
    while frames and frames[-1][0] != '>':
        frames.pop()
    with open(target, 'w') as f:
        f.write('# LIN traffic, < received and > sent by inetbox2mqtt, recorded by tools/record_lin.py\n')
        for direction, data in frames:
            f.write(f'{direction} {data.hex(" ")}\n')
    print(f'{len(frames)} frames written to {target}')


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == 'record':
        record(sys.argv[2])
    elif len(sys.argv) in (4, 6) and sys.argv[1] == 'convert':
        convert(*sys.argv[2:])
    else:
        sys.exit(__doc__)
