# /// script
# requires-python = ">=3.12"
# dependencies = ["pillow>=11"]
# ///
"""Builds Synapse.app and the disk image for this Mac's chip. Run on a Mac:  uv run packaging/macos/build.py

The app contains a whole Python of its own. Synapse starts several programs with it (the background
process, the link for the CLIs, the hooks), which the usual tools that freeze a program into one file
do not allow. Nothing is installed: everything happens in build/ and dist/. See docs/macos.md.
"""

from __future__ import annotations

import argparse
import io
import os
import platform
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Callable
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
MAC = sys.platform == "darwin"  # on Linux everything runs that does not need Apple's tools, to try this file
PYTHON = "3.13"
OLDEST = "13.3"  # Ventura. The page needs Safari 16.2 or newer, which comes with the system
IDENTIFIER = "org.synapse-orch.desktop"  # macOS remembers permissions under this name, so settle it before the first release
INSTALLED = "/Applications/Synapse.app/Contents/Resources/python"
ZIG = "ziglang==0.17.1"  # a compiler that uv can fetch, for a Mac without Apple's command line tools
NOT_NEEDED = ("include", "share", "lib/pkgconfig", "lib/tcl*", "lib/tk*", "lib/libtcl*", "lib/libtk*", "lib/itcl*", "lib/thread*", "lib/libpython*.tbd*", "lib/python3*/test", "lib/python3*/idlelib", "lib/python3*/tkinter",
              "lib/python3*/turtledemo", "lib/python3*/turtle.py", "lib/python3*/ensurepip", "lib/python3*/config-*", "lib/python3*/EXTERNALLY-MANAGED", "lib/python3*/site-packages/pip*")  # fmt: skip


def run(*command: object, quiet: bool = False, **more: object) -> str:
    done = subprocess.run([str(c) for c in command], **{"capture_output": True, "text": True, "encoding": "utf-8", "errors": "replace", "cwd": "/", **more})  # type: ignore[call-overload]
    if done.returncode:
        raise SystemExit(f"FAILED: {' '.join(str(c) for c in command[:6])} …\n{(done.stdout + done.stderr).strip()[-3000:]}")
    if not quiet and (said := done.stdout.strip()):
        print("   ", said.splitlines()[-1])
    return done.stdout


def step(text: str) -> None:
    print(f"- {text}", flush=True)


# ---- the Python inside -------------------------------------------------------------------------


def python_inside(work: Path, target: Path) -> Path:
    """A Python that runs from any folder, with Synapse and the versions from uv.lock in it. Returns its program."""
    step("Python")
    # On a Mac uv writes the folder of its Python into the library, which would say who built this. So it gets a tool that does nothing
    nothing = work / "nothing" / "install_name_tool"
    nothing.parent.mkdir()
    nothing.write_text("#!/bin/sh\nexit 0\n")
    nothing.chmod(0o755)
    env = {**os.environ, "PATH": f"{nothing.parent}{os.pathsep}{os.environ['PATH']}"}
    run("uv", "python", "install", PYTHON, "--install-dir", work / "python", "--no-bin", quiet=True, env=env)
    found = [p for p in (work / "python").iterdir() if p.is_dir() and not p.is_symlink() and p.name.startswith(f"cpython-{PYTHON}")]
    if len(found) != 1:
        raise SystemExit(f"FAILED: expected one Python in {work / 'python'}, found {[p.name for p in found]}")
    shutil.copytree(found[0], target, symlinks=True)
    program = target / "bin" / f"python{PYTHON}"
    step("Synapse and what it needs")
    wanted = work / "wanted.txt"
    run("uv", "export", "--frozen", "--no-dev", "--extra", "desktop", "--no-emit-project", "-o", wanted, cwd=ROOT, quiet=True)
    run("uv", "build", "--wheel", "--out-dir", work / "wheel", ROOT, quiet=True)
    into = ("uv", "pip", "install", "--python", program, "--break-system-packages", "--link-mode", "copy")
    run(*into, "--require-hashes", "-r", wanted, quiet=True)
    run(*into, "--no-deps", *(work / "wheel").glob("*.whl"), quiet=True)
    _slim(target)
    _forget(target, [str(found[0]), str(target), str(work), str(ROOT)])
    _own_packages_only(target)
    run(program, "-I", "-m", "compileall", "-q", "-f", "-j", "0", "--invalidation-mode", "unchecked-hash", "-s", target, "-p", INSTALLED, target / "lib", quiet=True)
    return program  # compiled in advance, because an app that writes into itself breaks its signature


def _slim(target: Path) -> None:
    for pattern in NOT_NEEDED:
        for path in target.glob(pattern):
            shutil.rmtree(path) if path.is_dir() and not path.is_symlink() else path.unlink()
    for path in (target / "bin").iterdir():  # scripts that begin with the path of the Python they were installed with
        if not re.fullmatch(r"python[\d.]*", path.name):
            path.unlink()


def _forget(target: Path, folders: list[str]) -> None:
    """No file may say where, and so by whom, this was built."""
    for path in target.rglob("direct_url.json"):
        path.unlink()
    for path in target.rglob("*"):
        if path.is_file() and not path.is_symlink() and path.suffix in (".py", ".json", ".txt", ".cfg", ".pth", ".toml", "") and path.stat().st_size < 5_000_000:
            text = path.read_bytes()
            new = text
            for folder in sorted(folders, key=len, reverse=True):
                new = new.replace(folder.encode(), INSTALLED.encode())
            if new != text and b"\0" not in text:
                path.write_bytes(new)


def _own_packages_only(target: Path) -> None:
    """Packages that you installed for your own Python must not replace the app's. Python runs this file by itself at each start."""
    text = "import site, sys\n\nif site.ENABLE_USER_SITE:\n    sys.path[:] = [p for p in sys.path if p != site.getusersitepackages()]\n    site.ENABLE_USER_SITE = False\n"
    (target / "lib" / f"python{PYTHON}" / "sitecustomize.py").write_text(text, encoding="utf-8")


# ---- around it ------------------------------------------------------------------------------------


def launcher(work: Path, target: Path, library: str, chip: str) -> None:
    step("The program that macOS starts")
    names = [f'-DPYTHON="python{PYTHON}"', f'-DLIBRARY="{library}"', "-O2", "-Wall", "-Wextra", HERE / "launcher.c", "-o", target]
    if not MAC:
        run("cc", *names, "-ldl", quiet=True)
    elif tools():
        run("/usr/bin/cc", "-arch", chip, f"-mmacosx-version-min={OLDEST}", *names, quiet=True)
    else:
        zig(work, chip, names)


def zig(work: Path, chip: str, names: list[object]) -> None:
    where = {"arm64": "aarch64", "x86_64": "x86_64"}[chip]
    env = {**os.environ, "ZIG_GLOBAL_CACHE_DIR": str(work / "zig"), "ZIG_LOCAL_CACHE_DIR": str(work / "zig")}
    run("uv", "run", "--no-project", "--with", ZIG, "python", "-m", "ziglang", "cc", "-target", f"{where}-macos.{OLDEST}", *names, quiet=True, env=env)


def icon(logo: Path, target: Path) -> None:
    """The logo in the shape and with the margin of a Mac icon, in every size. Made anew each time, so a new logo is enough."""
    from PIL import Image

    full = Image.new("RGBA", (1024, 1024))
    full.paste(Image.open(logo).convert("RGBA").resize((824, 824), Image.Resampling.LANCZOS), (100, 100))
    parts = b""
    for kind, size in ((b"ic11", 32), (b"ic12", 64), (b"ic07", 128), (b"ic13", 256), (b"ic08", 256), (b"ic14", 512), (b"ic09", 512), (b"ic10", 1024)):
        png = io.BytesIO()
        full.resize((size, size), Image.Resampling.LANCZOS).save(png, "PNG", optimize=True)
        parts += kind + struct.pack(">I", len(png.getvalue()) + 8) + png.getvalue()
    target.write_bytes(b"icns" + struct.pack(">I", len(parts) + 8) + parts)


def about(version: str) -> dict[str, object]:
    folder = "Your agents work in the project that you open in Synapse, and it is in this folder."
    return {
        "CFBundleName": "Synapse", "CFBundleDisplayName": "Synapse", "CFBundleExecutable": "Synapse", "CFBundleIdentifier": IDENTIFIER,
        "CFBundleIconFile": "Synapse", "CFBundlePackageType": "APPL", "CFBundleInfoDictionaryVersion": "6.0", "CFBundleDevelopmentRegion": "en",
        "CFBundleShortVersionString": version, "CFBundleVersion": version, "LSMinimumSystemVersion": OLDEST, "LSApplicationCategoryType": "public.app-category.developer-tools",
        "NSHighResolutionCapable": True, "NSRequiresAquaSystemAppearance": False, "NSPrincipalClass": "NSApplication",
        # The page comes from this app itself, over http on 127.0.0.1. The window goes nowhere else.
        "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True, "NSAllowsArbitraryLoadsInWebContent": True},
        "NSDesktopFolderUsageDescription": folder, "NSDocumentsFolderUsageDescription": folder, "NSDownloadsFolderUsageDescription": folder,
        "NSRemovableVolumesUsageDescription": folder, "NSNetworkVolumesUsageDescription": folder,
    }  # fmt: skip


def programs(app: Path) -> list[Path]:
    """Every file that is machine code, and so needs a signature of its own. The deepest first."""
    kinds = (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf")
    found = [p for p in (app / "Contents" / "Resources").rglob("*") if p.is_file() and not p.is_symlink() and p.suffix != ".class" and _starts(p) in kinds]
    return sorted(found, key=lambda p: len(p.parts), reverse=True)


def _starts(path: Path) -> bytes:
    with open(path, "rb") as file:
        return file.read(4)


def tools() -> bool:
    """Apple's command line tools. Without them, programs such as cc only open a window that offers to install them."""
    return subprocess.run(["xcode-select", "-p"], capture_output=True).returncode == 0


def sign(app: Path, who: str) -> None:
    if who != "-" and not tools():
        raise SystemExit("FAILED: signing with your certificate needs Apple's command line tools: xcode-select --install")
    if not tools():  # signing needs one of them. A Mac runs the parts with what their own makers put in, but only the Mac that built the app
        step("No signature of its own, because Apple's command line tools are missing. This app is for this Mac only")
        for path in (*programs(app), app / "Contents/MacOS/Synapse") if platform.machine() == "arm64" else ():
            run("codesign", "--verify", path, quiet=True)
        return
    step("Signature" if who != "-" else "Signature without a name, which every Mac needs to run it at all")
    how = ["codesign", "--force", "--sign", who]
    if who != "-":
        how += ["--timestamp", "--options", "runtime", "--entitlements", HERE / "entitlements.plist"]
    inside = programs(app)
    for i in range(0, len(inside), 50):
        run(*how, *inside[i : i + 50], quiet=True)
    run(*how, app, quiet=True)


def image(work: Path, app: Path, target: Path, who: str) -> None:
    step("Disk image")
    stage = work / "image"
    stage.mkdir()
    run("ditto", app, stage / app.name, quiet=True)
    (stage / "Applications").symlink_to("/Applications")
    run("hdiutil", "create", "-volname", "Synapse", "-srcfolder", stage, "-ov", "-format", "UDZO", target, quiet=True)
    if who != "-":
        run("codesign", "--force", "--sign", who, "--timestamp", target, quiet=True)
    run("hdiutil", "verify", target, quiet=True)


# ---- is it right? -----------------------------------------------------------------------------------


def check(app: Path, version: str) -> None:
    step("Checks")
    python, start = app / "Contents/Resources/python/bin" / f"python{PYTHON}", app / "Contents/MacOS/Synapse"
    clean = {"HOME": os.environ.get("HOME", "/"), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}  # as from the Finder
    before = _files(app)

    def says(what: str, right: Callable[[], bool]) -> None:
        if not right():
            raise SystemExit(f"FAILED: {what}")
        print(f"    ok: {what}")

    says("it starts and knows its version", lambda: run(start, "--version", quiet=True, env=clean).strip() == f"synapse {version}")
    says("its Python knows where it is", lambda: Path(run(python, "-c", "import sys;print(sys.prefix)", quiet=True, env=clean).strip()).resolve() == python.parent.parent.resolve())
    with tempfile.TemporaryDirectory() as yours:
        trap = Path(yours, "lib", f"python{PYTHON}", "site-packages")
        trap.mkdir(parents=True)
        (trap / "synapse.py").write_text("print('yours')")
        says("your own packages stay out", lambda: run(python, "-c", "import synapse.cli", quiet=True, env={**clean, "PYTHONUSERBASE": yours}) == "")
    parts = "synapse.host.service, synapse.agents.link, synapse.tui.app, webview" + (", synapse.desktop.mac, synapse.desktop.window" if MAC else "")
    says("all its parts can be loaded", lambda: run(python, "-c", f"import {parts};print('yes')", quiet=True, env=clean).strip() == "yes")
    says("it did not change itself while running", lambda: _files(app) == before)
    home = str(Path.home()).encode()
    says("it does not say who built it", lambda: not [p for p in app.rglob("*") if p.is_file() and not p.is_symlink() and home in p.read_bytes()])
    if MAC:
        run("plutil", "-lint", app / "Contents/Info.plist", quiet=True)
        if tools():
            run("codesign", "--verify", "--deep", "--strict", app, quiet=True)
            print("    ok: the signature fits")


def _files(app: Path) -> dict[str, tuple[int, int]]:
    return {str(p): (p.stat().st_size, p.stat().st_mtime_ns) for p in app.rglob("*") if p.is_file()}


def main() -> None:
    parser = argparse.ArgumentParser(description="Builds Synapse.app and its disk image for this Mac's chip.")
    parser.add_argument("--out", type=Path, default=ROOT / "dist", help="where the results go")
    parser.add_argument("--sign", default=os.environ.get("SYNAPSE_SIGN", "-"), help="the name of your Developer ID certificate. Without it the app has no name that a Mac trusts")
    options = parser.parse_args()
    if sys.platform == "win32":
        raise SystemExit("This runs on a Mac.")
    chip, version = platform.machine(), tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    out, work = options.out.resolve(), ROOT / "build" / "macos"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    out.mkdir(parents=True, exist_ok=True)
    app = out / "Synapse.app"
    if app.exists():
        shutil.rmtree(app)
    contents = app / "Contents"
    (contents / "MacOS").mkdir(parents=True)
    (contents / "Resources").mkdir()
    python_inside(work, contents / "Resources" / "python")
    library = f"libpython{PYTHON}.dylib" if MAC else next(p.name for p in (contents / "Resources/python/lib").glob("libpython3.*.so.1.0"))
    launcher(work, contents / "MacOS" / "Synapse", library, chip)
    icon(ROOT / "src/synapse/desktop/page/logo.png", contents / "Resources" / "Synapse.icns")
    (contents / "Info.plist").write_bytes(plistlib.dumps(about(version)))
    if MAC:
        sign(app, options.sign)
    check(app, version)
    if MAC:
        target = out / f"Synapse-{version}-{'apple-silicon' if chip == 'arm64' else 'intel'}.dmg"
        image(work, app, target, options.sign)
        print(f"\nDone: {target}")
    print(f"{'' if MAC else chr(10)}Done: {app}")
    shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
