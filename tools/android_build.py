import hashlib
import http.client
import json
import os
import secrets
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "build" / "tools" / "android"
JDK_DIR = TOOLS / "jdk-17"
SDK_DIR = TOOLS / "sdk"
BUBBLEWRAP = ROOT / "build" / "tools" / "bubblewrap" / "node_modules" / ".bin" / "bubblewrap.cmd"
BUBBLEWRAP_PACKAGE = "@bubblewrap/cli@1.24.1"
PROJECT = ROOT / "build" / "android"
KEYS = ROOT / "build" / "android-keystore"
MANIFEST = ROOT / "android" / "twa-manifest.json"
JDK_URL = (
    "https://download.visualstudio.microsoft.com/download/pr/"
    "0c51dbc9-60e3-4f86-8bb5-c028c9b7fc63/b628e110a3ef603aa695752b657879ae/"
    "microsoft-jdk-17.0.21.1-windows-x64.zip"
)
JDK_SHA256 = "364901796b376c427b4a0ff1caebc7ed37c0b055d6a1846b2e2258fc3b166683"
CHUNK = 1024 * 1024
ATTEMPTS = 20
SDK_URL = "https://dl.google.com/android/repository/commandlinetools-win-16111833_latest.zip"
SDK_SHA1 = "57d04f2d75eb8e8fffc5000a987e5de4b5a63e9d"
SDK_PACKAGES = ("build-tools;36.1.0", "platforms;android-36", "platform-tools")


def fetch_part(url: str, part: Path) -> bool:
    have = part.stat().st_size if part.exists() else 0
    request = urllib.request.Request(url, headers={"Range": f"bytes={have}-"})  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=120) as response, part.open("ab") as out:  # noqa: S310
            if response.status != 206:
                out.truncate(0)
            while chunk := response.read(CHUNK):
                out.write(chunk)
    except urllib.error.HTTPError as error:
        return error.code == 416
    except (OSError, http.client.IncompleteRead) as error:
        print(f"download interrupted at {part.stat().st_size} bytes: {error}; resuming")
        return False
    return True


def download(url: str, target: Path, algorithm: str, digest: str) -> None:
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        print(f"downloading {url}")
        part = target.with_name(target.name + ".part")
        if not any(fetch_part(url, part) for _ in range(ATTEMPTS)):
            raise SystemExit(f"could not download {url}")
        part.replace(target)
    found = hashlib.new(algorithm, target.read_bytes()).hexdigest()
    if found != digest:
        target.unlink()
        raise SystemExit(f"{target.name} does not match its pinned {algorithm}")


def unpack(archive: Path, into: Path) -> Path:
    with zipfile.ZipFile(archive) as bundle:
        bundle.extractall(into)
        top = bundle.namelist()[0].split("/")[0]
    return into / top


def install_jdk() -> Path:
    if (JDK_DIR / "bin" / "java.exe").exists():
        return JDK_DIR
    archive = TOOLS / "jdk17.zip"
    download(JDK_URL, archive, "sha256", JDK_SHA256)
    unpacked = unpack(archive, TOOLS / "jdk-unpack")
    shutil.move(str(unpacked), str(JDK_DIR))
    shutil.rmtree(TOOLS / "jdk-unpack", ignore_errors=True)
    return JDK_DIR


def install_sdk(jdk: Path) -> Path:
    manager = SDK_DIR / "tools" / "bin" / "sdkmanager.bat"
    if not manager.exists():
        archive = TOOLS / "cmdline-tools.zip"
        download(SDK_URL, archive, "sha1", SDK_SHA1)
        unpacked = unpack(archive, TOOLS / "sdk-unpack")
        SDK_DIR.mkdir(parents=True, exist_ok=True)
        shutil.move(str(unpacked), str(SDK_DIR / "tools"))
        shutil.rmtree(TOOLS / "sdk-unpack", ignore_errors=True)
    if all((SDK_DIR / name.replace(";", "/")).exists() for name in SDK_PACKAGES):
        return SDK_DIR
    env = os.environ | {"JAVA_HOME": str(jdk)}
    accept = "y\n" * 30
    for command in (["--licenses"], list(SDK_PACKAGES)):
        subprocess.run(  # noqa: S603
            [str(manager), f"--sdk_root={SDK_DIR}", *command],
            input=accept,
            check=True,
            env=env,
            encoding="utf-8",
            stdout=subprocess.DEVNULL,
        )
    return SDK_DIR


def configure_bubblewrap(jdk: Path, sdk: Path) -> None:
    folder = Path.home() / ".bubblewrap"
    folder.mkdir(exist_ok=True)
    config = {"jdkPath": str(jdk), "androidSdkPath": str(sdk)}
    (folder / "config.json").write_text(json.dumps(config), encoding="utf-8")
    if BUBBLEWRAP.exists():
        return
    npm = shutil.which("npm")
    if npm is None:
        raise SystemExit("Node.js (npm) is needed to install Bubblewrap")
    prefix = str(BUBBLEWRAP.parents[2])
    subprocess.run(  # noqa: S603
        [npm, "install", "--silent", "--prefix", prefix, BUBBLEWRAP_PACKAGE],
        check=True,
        encoding="utf-8",
    )


def dev_keystore(jdk: Path) -> dict[str, str]:
    keystore = KEYS / "dev.jks"
    secret_file = KEYS / "dev-password.txt"
    if not keystore.exists():
        KEYS.mkdir(parents=True, exist_ok=True)
        password = secrets.token_urlsafe(24)
        subprocess.run(  # noqa: S603
            [
                str(jdk / "bin" / "keytool.exe"),
                "-genkeypair",
                "-keystore",
                str(keystore),
                "-alias",
                "haatly-dev",
                "-keyalg",
                "RSA",
                "-keysize",
                "2048",
                "-validity",
                "10000",
                "-storepass",
                password,
                "-keypass",
                password,
                "-dname",
                "CN=Haatly Development, O=Haatly, C=IN",
            ],
            check=True,
            encoding="utf-8",
            stdout=subprocess.DEVNULL,
        )
        secret_file.write_text(password, encoding="utf-8")
    password = secret_file.read_text(encoding="utf-8").strip()
    return {
        "path": str(keystore),
        "alias": "haatly-dev",
        "store_password": password,
        "key_password": password,
    }


def signing(jdk: Path) -> dict[str, str]:
    path = os.environ.get("HAATLY_ANDROID_KEYSTORE")
    if not path:
        return dev_keystore(jdk)
    return {
        "path": path,
        "alias": os.environ["HAATLY_ANDROID_KEY_ALIAS"],
        "store_password": os.environ["HAATLY_ANDROID_KEYSTORE_PASSWORD"],
        "key_password": os.environ["HAATLY_ANDROID_KEY_PASSWORD"],
    }


def render_manifest(host: str, keystore: dict[str, str]) -> None:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    manifest["host"] = host
    manifest["iconUrl"] = f"https://{host}/static/icons/icon-512.png"
    manifest["maskableIconUrl"] = f"https://{host}/static/icons/maskable-512.png"
    manifest["webManifestUrl"] = f"https://{host}/manifest.webmanifest"
    manifest["fullScopeUrl"] = f"https://{host}/"
    manifest["signingKey"] = {"path": keystore["path"], "alias": keystore["alias"]}
    PROJECT.mkdir(parents=True, exist_ok=True)
    target = PROJECT / "twa-manifest.json"
    target.write_text(json.dumps(manifest, indent=2), encoding="utf-8", newline="\n")
    for icon in ("icon-512.png", "maskable-512.png"):
        shutil.copy(ROOT / "src" / "haatly" / "web" / "static" / "icons" / icon, PROJECT / icon)


def fingerprint(jdk: Path, keystore: dict[str, str]) -> str:
    listing = subprocess.run(  # noqa: S603
        [
            str(jdk / "bin" / "keytool.exe"),
            "-list",
            "-v",
            "-keystore",
            keystore["path"],
            "-alias",
            keystore["alias"],
            "-storepass",
            keystore["store_password"],
        ],
        check=True,
        capture_output=True,
        encoding="utf-8",
    ).stdout
    line = next(row for row in listing.splitlines() if "SHA256:" in row)
    return line.split("SHA256:")[1].strip()


def build(jdk: Path, keystore: dict[str, str]) -> None:
    env = os.environ | {
        "JAVA_HOME": str(jdk),
        "ANDROID_HOME": str(SDK_DIR),
        "BUBBLEWRAP_KEYSTORE_PASSWORD": keystore["store_password"],
        "BUBBLEWRAP_KEY_PASSWORD": keystore["key_password"],
    }
    for command in (["update", "--skipVersionUpgrade"], ["build", "--skipPwaValidation"]):
        subprocess.run(  # noqa: S603
            [str(BUBBLEWRAP), *command],
            check=True,
            cwd=PROJECT,
            env=env,
            encoding="utf-8",
            stdin=subprocess.DEVNULL,
            shell=False,
        )


def main() -> int:
    host = os.environ.get("HAATLY_ANDROID_HOST") or os.environ.get("HAATLY_DOMAIN") or "localhost"
    jdk = install_jdk()
    sdk = install_sdk(jdk)
    configure_bubblewrap(jdk, sdk)
    keystore = signing(jdk)
    render_manifest(host, keystore)
    build(jdk, keystore)
    for name in ("app-release-signed.apk", "app-release-bundle.aab"):
        if not (PROJECT / name).exists():
            raise SystemExit(f"Bubblewrap did not produce {name}")
    print(f"built {PROJECT / 'app-release-bundle.aab'} and {PROJECT / 'app-release-signed.apk'}")
    print(f"HAATLY_ANDROID_CERT_SHA256={fingerprint(jdk, keystore)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
