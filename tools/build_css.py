import hashlib
import platform
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

VERSION = "v4.1.17"
BINARIES = {
    ("Windows", "AMD64"): (
        "tailwindcss-windows-x64.exe",
        "7170cedd7cfa57c8d35b46d211f350a8afcab2ef55bbe25179e68684e373e3b7",
    ),
}
ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "build" / "tools"
SOURCE = ROOT / "src" / "haatly" / "web" / "styles" / "app.css"
TARGET = ROOT / "src" / "haatly" / "web" / "static" / "app.css"
BANNER = re.compile(r"/\*!.*?\*/\s*", re.DOTALL)


def binary() -> Path:
    key = (platform.system(), platform.machine())
    if key not in BINARIES:
        raise SystemExit(f"no pinned Tailwind binary for {key}; add its name and sha256")
    name, digest = BINARIES[key]
    path = TOOLS / name
    if not path.exists():
        TOOLS.mkdir(parents=True, exist_ok=True)
        url = f"https://github.com/tailwindlabs/tailwindcss/releases/download/{VERSION}/{name}"
        with urllib.request.urlopen(url, timeout=120) as response:
            path.write_bytes(response.read())
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        path.unlink()
        raise SystemExit("the Tailwind binary does not match its pinned checksum")
    return path


def main() -> int:
    tool = binary()
    command = [str(tool), "-i", str(SOURCE), "-o", str(TARGET), "--minify"]
    subprocess.run(command, check=True, cwd=ROOT, encoding="utf-8")  # noqa: S603
    css = TARGET.read_text(encoding="utf-8")
    TARGET.write_text(BANNER.sub("", css).strip() + "\n", encoding="utf-8", newline="\n")
    print(f"built {TARGET.relative_to(ROOT)} ({TARGET.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
