"""Validate the version and every download referenced by Electron Builder."""

import base64
import hashlib
from pathlib import Path
import sys
import zipfile

import yaml

UPDATE_FEED = "https://download.rabah.ai/desktop/electron"
MAC_FEED_FILE = "Rabah Desktop.app/Contents/Resources/app-update.yml"
# Already out without the file. The hourly sync still checks the latest release.
MAC_RELEASES_WITHOUT_FEED = {"0.3.13"}


def check_mac_app_knows_feed(archive, version):
    """An installed Mac app without app-update.yml can never find an update."""
    if version in MAC_RELEASES_WITHOUT_FEED:
        return
    with zipfile.ZipFile(archive) as app:
        if MAC_FEED_FILE not in app.namelist():
            raise ValueError(f"{archive.name} has no app-update.yml: installed Macs could not update")
        feed = yaml.safe_load(app.read(MAC_FEED_FILE))
    if feed.get("url") != UPDATE_FEED:
        raise ValueError(f"{archive.name} looks for updates at {feed.get('url')}")


def check(root, version):
    windows = f"Rabah-Desktop-Setup-{version}-x64.exe"
    mac_zip = f"Rabah-Desktop-{version}-arm64.zip"
    mac_dmg = f"Rabah-Desktop-{version}-arm64.dmg"
    for filename, primary, allowed in (
        ("latest.yml", windows, {windows}),
        ("latest-mac.yml", mac_zip, {mac_zip, mac_dmg}),
    ):
        manifest = yaml.safe_load((root / filename).read_text(encoding="utf-8"))
        if manifest["version"] != version or manifest["path"] != primary:
            raise ValueError(f"{filename} points at the wrong version or installer")
        seen = set()
        for item in manifest["files"]:
            name = item["url"]
            if name not in allowed or name in seen:
                raise ValueError(f"Unexpected file in {filename}: {name}")
            seen.add(name)
            artifact = root / name
            hasher = hashlib.sha512()
            with artifact.open("rb") as data:
                for chunk in iter(lambda: data.read(1024 * 1024), b""):
                    hasher.update(chunk)
            digest = base64.b64encode(hasher.digest()).decode()
            if item["sha512"] != digest or item["size"] != artifact.stat().st_size:
                raise ValueError(f"Electron updater checksum or size mismatch: {name}")
            if name == primary and manifest["sha512"] != digest:
                raise ValueError(f"Electron updater top-level checksum mismatch: {name}")
        if primary not in seen:
            raise ValueError(f"Missing primary installer in {filename}")
    check_mac_app_knows_feed(root / mac_zip, version)


if __name__ == "__main__":
    check(Path(sys.argv[1]), sys.argv[2])
