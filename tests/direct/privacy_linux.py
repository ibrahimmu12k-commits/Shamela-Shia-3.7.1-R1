"""Linux-only T20. Trace file operations and raw pointer arguments, never write payloads."""
import os, sys, subprocess, tempfile, re, hashlib
from pathlib import Path


def run():
    with tempfile.TemporaryDirectory() as folder:
        directory = Path(folder)
        home = directory / "isolated"
        home.mkdir(mode=0o700)
        env = dict(
            os.environ,
            HOME=str(home),
            TMPDIR=str(home),
            XDG_RUNTIME_DIR=str(home),
            LOCALAPPDATA=str(home),
            QT_QPA_PLATFORM="offscreen",
        )
        marker = os.urandom(20).hex()
        env["T20_SENTINEL"] = marker
        trace = directory / "operations"
        command = [
            "strace",
            "-f",
            "-qq",
            "-y",
            "-e",
            "trace=%file,write,writev,pwrite64,connect,ftruncate",
            "-e",
            "raw=write,writev,pwrite64",
            "-o",
            str(trace),
            sys.executable,
            "-B",
            str(Path(__file__).with_name("measure.py")),
            "--kill",
        ]
        proc = subprocess.run(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        assert proc.returncode in (-9, 137) and b"100/100" in proc.stdout, proc.returncode
        assert all(
            x not in proc.stdout + proc.stderr for x in (marker.encode(), marker.encode("utf-16le"))
        )
        files = [p for p in home.rglob("*") if p.is_file()]
        for p in files:
            assert "fontconfig" in p.parts
            assert (
                marker.encode() not in p.read_bytes() and marker.encode("utf-16le") not in p.read_bytes()
            )
        lines = trace.read_text(errors="replace").splitlines()
        opens = [x for x in lines if re.search(r"O_(RDWR|WRONLY|CREAT|TMPFILE)", x) and " = -1" not in x]
        others = [x for x in opens if "fontconfig" not in x and "/dev/null" not in x]
        network = [x for x in lines if "connect(" in x and "AF_INET" in x]
        print(
            "Linux PySide2 offscreen, synthetic, 100/100 page assertions, SIGKILL, exit", proc.returncode
        )
        print("trace operations", len(lines), "successful writable opens", len(opens))
        print(
            "fontconfig opens",
            sum("fontconfig" in x for x in opens),
            "null device opens",
            sum("/dev/null" in x for x in opens),
        )
        print(
            "unexpected writable opens",
            len(others),
            "IPv4/IPv6 connects",
            len(network),
            "leftover files",
            len(files),
        )
        print(
            "sentinel absent from profile including temp and font caches (UTF-8 / UTF-16LE), stdout, stderr"
        )
        assert not others and not network
        print("PASS T20 (Linux syscall observation only)")


if __name__ == "__main__":
    run()
