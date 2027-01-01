"""Build the offline package from the patched tree, using only the pinned base."""
import hashlib, json, sys, subprocess, shutil
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
import update

ROOT = Path(__file__).resolve().parents[1]


def original(name):
    return subprocess.check_output(["git", "show", update.BASE + ":" + name], cwd=str(ROOT))


def build(dest):
    dest.mkdir(parents=True)
    files = {}
    for name in sorted(update.NEW | update.OLD):
        source = ROOT / name
        target = dest / "payload" / name
        target.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(str(source), str(target))
        files[name] = {
            "old": hashlib.sha256(original(name)).hexdigest() if name in update.OLD else None,
            "new": update.digest(target),
        }
    scenes = json.loads((ROOT / update.EXT / "opening/manifest.json").read_text(encoding="utf8"))[
        "scenes"
    ]
    if len(scenes) != 3:
        raise ValueError("Unexpected scenes")
    for scene in scenes:
        for scale in ["hd", "4k"]:
            node = scene[scale]
            if files[update.EXT + "opening/" + node["path"]]["new"] != node["sha256"]:
                raise ValueError("Image mismatch")
    (dest / "update.json").write_text(
        json.dumps({"base": update.BASE, "files": files}, indent=2), encoding="utf8"
    )
    shutil.copyfile(str(ROOT / "delivery/update.py"), str(dest / "update.py"))
    for cmd in ("verify", "install", "rollback"):
        script = (
            "@echo off\r\nsetlocal DisableDelayedExpansion\r\n"
            'if "%~1"=="" (echo Supply an existing 3.7.1 root directory. & exit /b 2)\r\n'
            '"%~f1\\ext_runtime\\python\\python.exe" -I -B "%~dp0update.py" ' + cmd + ' "%~f1"\r\n'
            "exit /b %errorlevel%\r\n"
        )
        (dest / (cmd + ".cmd")).write_bytes(script.encode("ascii"))
    guide = ROOT / "delivery/README-AR.md"
    if guide.exists():
        shutil.copyfile(str(guide), str(dest / guide.name))
    items = sorted(p for p in dest.rglob("*") if p.is_file())
    (dest / "SHA256SUMS.txt").write_bytes(
        "".join(update.digest(p) + "  " + p.relative_to(dest).as_posix() + "\n" for p in items).encode(
            "ascii"
        )
    )
    return dest


if __name__ == "__main__":
    dest = build(Path(sys.argv[1]).resolve())
    with ZipFile(str(dest) + ".zip", "x", ZIP_DEFLATED) as package:
        for p in sorted(dest.rglob("*")):
            if p.is_file():
                package.write(str(p), p.relative_to(dest.parent).as_posix())
    print(update.digest(Path(str(dest) + ".zip")), dest.name + ".zip")
