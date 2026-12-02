"""Verify a release APK built with the OSS wrapper."""
import argparse
import os
import re
import subprocess
from pathlib import Path
from zipfile import BadZipFile, ZipFile

FIELDS = ("DISCOVERY_URL", "DEFAULT_SERVER_URL", "SERVER_CANDIDATES", "DEFAULT_API_TOKEN")
SENTINEL_PREFIX = b"guxun-oss-verification-"
APPLICATION_ID = "com.yupan.stocknews"


def check_build_config(path: Path) -> None:
    source = path.read_text(encoding="utf-8")
    for field in FIELDS:
        declaration = re.compile(rf"\bString\s+{field}\s*=\s*([^;\r\n]*);")
        if declaration.findall(source) != ['""']:
            raise ValueError(f"Expected exactly one empty release BuildConfig value for {field}")


def check_archive(path: Path) -> None:
    with ZipFile(path) as apk:
        missing = {"AndroidManifest.xml", "classes.dex"} - set(apk.namelist())
        if missing:
            raise ValueError(f"APK is missing expected entries: {', '.join(sorted(missing))}")
        for entry in apk.infolist():
            try:
                payload = apk.read(entry)  # Reads and checks the entry CRC.
            except BadZipFile as exc:
                raise ValueError("APK contains a corrupt entry") from exc
            if SENTINEL_PREFIX in payload:
                raise ValueError("APK contains a synthetic server configuration value")


def check_package(build_tools: Path, apk: Path, version: str) -> None:
    windows = os.name == "nt"
    signer = build_tools / ("apksigner.bat" if windows else "apksigner")
    aapt = build_tools / ("aapt.exe" if windows else "aapt")
    subprocess.run([str(signer), "verify", str(apk)], check=True)
    badging = subprocess.check_output(
        [str(aapt), "dump", "badging", str(apk)], encoding="utf-8", errors="replace"
    )
    package = re.search(r"^package: name='([^']+)' versionCode='[^']+' versionName='([^']*)'", badging, re.M)
    if not package or package.groups() != (APPLICATION_ID, version):
        raise ValueError(f"APK package ID or release version does not match {APPLICATION_ID} {version}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk", type=Path)
    parser.add_argument("--build-tools", type=Path, required=True)
    parser.add_argument("--android-dir", type=Path, default=Path("android"))
    parser.add_argument("--version", required=True, help="Expected Android versionName (without v prefix)")
    args = parser.parse_args()
    config = (
        args.android_dir
        / "app/build/generated/source/buildConfig/release/com/yupan/stocknews/BuildConfig.java"
    )
    try:
        check_build_config(config)
        check_archive(args.apk)
        check_package(args.build_tools.resolve(), args.apk.resolve(), args.version)
    except (OSError, ValueError, subprocess.CalledProcessError, BadZipFile) as exc:
        parser.exit(1, f"OSS APK verification failed: {exc}\n")
    print(f"Verified OSS APK {args.version}: blank bundled configuration, archive, signature and package.")


if __name__ == "__main__":
    main()
