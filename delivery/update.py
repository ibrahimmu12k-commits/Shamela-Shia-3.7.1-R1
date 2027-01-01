"""Offline, allow-listed update and resumable rollback. Standard library only."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

BASE = "e4d97017b638cc6e5c5bf9fd87f5871e68af4f3d"
EXT = "app/win/64/112/lib/shamela_ext/"
OLD = {
    EXT + "bootstrap.py",
    EXT + "abl_bridge/downloader_ui.py",
    "ext_runtime/src/abl_sharded_worker.py",
}
NEW = {
    EXT + n
    for n in (
        "abl_bridge/manual.py",
        "cloud/__init__.py",
        "cloud/transport.py",
        "ui_cloud.py",
        "ui_startup_gallery.py",
        "opening/manifest.json",
    )
}
NEW.update(
    EXT + "opening/" + size + "/" + name + ".jpg"
    for size in ("hd", "4k")
    for name in ("01-majlisi", "02-hilli", "03-karbasi")
)
BACKUP = ".shamela-371-direct-r1"
PACKAGE = Path(__file__).resolve().parent


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for part in iter(lambda: f.read(1048576), b""):
            h.update(part)
    return h.hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def safe(root, rel):
    p = root / rel
    for item in [p] + list(p.parents):
        if item == root:
            break
        require(
            not item.is_symlink() and not getattr(item, "is_junction", lambda: False)(),
            "Linked target refused: " + rel,
        )
    require(root in p.resolve().parents, "Outside root")
    return p


def manifest(folder):
    data = json.loads((folder / "update.json").read_text(encoding="utf-8"))
    files = data["files"]
    require(data["base"] == BASE and set(files) == NEW | OLD, "Wrong package")
    for name, e in files.items():
        require(bool(e["old"]) == (name in OLD) and len(e["new"]) == 64, "Bad entry")
    return files


def atomic(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    f = tempfile.NamedTemporaryFile(prefix=".direct-", dir=str(path.parent), delete=False)
    try:
        with f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, str(path))
    finally:
        if os.path.exists(f.name):
            os.unlink(f.name)


def check_root(root):
    require(
        (root / "shamela.exe").is_file() and (root / EXT).is_dir(), "Select an existing 3.7.1 x64 root"
    )
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes as w

        api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.CreateFileW.restype = w.HANDLE
        api.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE]
        handle = api.CreateFileW(str(root / "shamela.exe"), 0x80000000, 0, None, 3, 0, None)
        require(handle != ctypes.c_void_p(-1).value, "Close the application and its workers first")
        api.CloseHandle(w.HANDLE(handle))


def verify(root, folder=PACKAGE):
    check_root(root)
    files = manifest(folder)
    require(not safe(root, BACKUP).exists(), "Backup already exists. Use rollback first.")
    for name, e in files.items():
        p = safe(root, name)
        require(
            (p.is_file() and digest(p) == e["old"]) if e["old"] else not p.exists(),
            "Unexpected base or occupied path: " + name,
        )
        require(digest(safe(folder, "payload/" + name)) == e["new"], "Corrupt payload: " + name)
    return files


def install(root, folder=PACKAGE):
    files = verify(root, folder)
    back = root / BACKUP
    back.mkdir()
    try:
        for name in OLD:
            target = back / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(root / name), str(target))
            require(digest(target) == files[name]["old"], "Backup mismatch")
        atomic(back / "manifest.sha256", digest(folder / "update.json").encode("ascii"))
    except Exception:
        shutil.rmtree(str(back))
        raise
    try:
        # Start new bootstrap last. Only the audited application paths are eligible.
        for name in sorted(files, key=lambda n: (n.endswith("bootstrap.py"), n in OLD, n)):
            target = safe(root, name)
            require(
                (digest(target) if target.exists() else None) == files[name]["old"],
                "Base changed during installation",
            )
            data = (folder / "payload" / name).read_bytes()
            require(
                hashlib.sha256(data).hexdigest() == files[name]["new"],
                "Package changed during installation",
            )
            atomic(target, data)
            require(digest(target) == files[name]["new"], "Readback failed")
    except BaseException:
        rollback(root, folder)
        raise


def rollback(root, folder=PACKAGE):
    check_root(root)
    files = manifest(folder)
    back = safe(root, BACKUP)
    require(
        safe(back, "manifest.sha256").read_bytes() == digest(folder / "update.json").encode("ascii"),
        "Backup does not match package",
    )
    # Complete preflight before removing or replacing a single file.
    for name, e in files.items():
        p = safe(root, name)
        state = digest(p) if p.exists() else None
        require(state in [e["old"], e["new"]], "Preserving later edit: " + name)
        if name in OLD:
            require(digest(safe(back, name)) == e["old"], "Invalid backup")
    for name in sorted(OLD, key=lambda x: not x.endswith("bootstrap.py")):
        if digest(root / name) != files[name]["old"]:
            atomic(root / name, (back / name).read_bytes())
        require(digest(root / name) == files[name]["old"], "Restoration failed")
    for name in NEW:
        path = root / name
        if path.exists():
            require(digest(path) == files[name]["new"], "Refusing to remove modified file")
            path.unlink()
    # Remove only our known backup files. Leave unrelated data intact.
    for name in OLD | {"manifest.sha256"}:
        (back / name).unlink()
    for d in sorted(back.rglob("*"), key=lambda p: -len(p.parts)):
        if d.is_dir():
            try:
                d.rmdir()
            except OSError:
                pass
    try:
        back.rmdir()
    except OSError:
        pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["verify", "install", "rollback"])
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    try:
        globals()[args.action](args.root.resolve())
    except (OSError, ValueError, KeyError) as e:
        parser.exit(1, "STOP: " + str(e) + "\n")
    print("OK", args.action)
