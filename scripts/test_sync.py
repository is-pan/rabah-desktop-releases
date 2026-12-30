"""Exercise the release pipeline using local GitHub and R2 substitutes."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
import zipfile

SCRIPT = Path(__file__).with_name("sync-latest-release-to-r2.sh")


class ReleaseSyncTest(unittest.TestCase):
    def test_complete_desktop_release_is_published_and_old_updater_is_untouched(self):
        self.run_sync()

    def test_wrong_archive_root_stops_before_upload(self):
        self.run_sync(root="Other.app", fail=True)

    def test_bad_signature_checksum_stops_before_upload(self):
        self.run_sync(bad_signature=True, fail=True)

    def test_readback_failure_keeps_manifests_unchanged(self):
        self.run_sync(corrupt_readback=True, fail=True)

    def test_unexpected_bucket_is_rejected_without_writes(self):
        self.run_sync(bucket_name="unrelated-bucket", fail=True)

    def test_electron_publishes_new_feed_without_touching_tauri(self):
        self.run_sync(electron=True)

    def test_electron_bad_feed_stops_before_upload(self):
        self.run_sync(electron=True, bad_feed=True, fail=True)

    def test_mac_app_without_update_feed_stops_before_upload(self):
        self.run_sync(electron=True, mac_feed=None, fail=True)

    def test_mac_app_with_another_update_feed_stops_before_upload(self):
        self.run_sync(electron=True, mac_feed="https://example.com/feed", fail=True)

    def test_release_already_out_without_update_feed_still_syncs(self):
        self.run_sync(electron=True, mac_feed=None, version="0.3.13")

    def test_electron_migration_stage_does_not_write_production(self):
        self.run_sync(electron=True, handover="stage")

    def test_electron_migration_can_switch_explicitly(self):
        self.run_sync(electron=True, handover="production")

    def run_sync(self, root="Rabah Desktop.app", bad_signature=False,
                 corrupt_readback=False, fail=False, bucket_name="rabah-desktop-downloads",
                 electron=False, bad_feed=False, handover=None, version=None,
                 mac_feed="https://download.rabah.ai/desktop/electron"):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            assets, bucket, bins = [base / name for name in ("assets", "bucket", "bin")]
            for directory in (assets, bucket, bins):
                directory.mkdir()
            names = ["Rabah-Desktop-Windows-x64-v0.2.0-setup.exe",
                     "Rabah-Desktop-Windows-x64-v0.2.0-setup.exe.sig",
                     "Rabah-Desktop-macOS-arm64-v0.2.0.dmg",
                     "Rabah-Desktop-macOS-arm64-v0.2.0.app.tar.gz",
                     "Rabah-Desktop-macOS-arm64-v0.2.0.app.tar.gz.sig"]
            version = version or ("0.3.2" if electron else "0.2.0")
            if electron:
                win = f"Rabah-Desktop-Setup-{version}-x64.exe"
                mac = f"Rabah-Desktop-{version}-arm64.zip"
                dmg = f"Rabah-Desktop-{version}-arm64.dmg"
                names = [win, mac, dmg, win + ".blockmap", mac + ".blockmap", "latest.yml", "latest-mac.yml"]
                if handover:
                    archive_name = f"Rabah-Desktop-macOS-arm64-v{version}.app.tar.gz"
                    names += [win + ".sig", archive_name, archive_name + ".sig"]
            for name in names:
                (assets / name).write_bytes(name.encode())
            if electron:
                with zipfile.ZipFile(assets / mac, "w") as archive:
                    archive.writestr("Rabah Desktop.app/Contents/Info.plist", "app")
                    if mac_feed:
                        archive.writestr("Rabah Desktop.app/Contents/Resources/app-update.yml",
                                         f"provider: generic\nurl: {mac_feed}\n")
                for channel, package in (("latest.yml", win), ("latest-mac.yml", mac)):
                    data = (assets / package).read_bytes()
                    digest = base64.b64encode(hashlib.sha512(data).digest()).decode()
                    (assets / channel).write_text(json.dumps({
                        "version": version, "path": package,
                        "sha512": "invalid" if bad_feed else digest,
                        "files": [{"url": package, "sha512": digest, "size": len(data)}],
                    }))
            if not electron or handover:
                with tarfile.open(assets / (archive_name if electron else names[3]), "w:gz") as archive:
                    entry = tarfile.TarInfo(root)
                    entry.type = tarfile.DIRTYPE
                    archive.addfile(entry)
                    content = b"app"
                    entry = tarfile.TarInfo(root + "/Contents/app")
                    entry.size = len(content)
                    archive.addfile(entry, io.BytesIO(content))
            hashes = [hashlib.sha256((assets / name).read_bytes()).hexdigest() for name in names]
            if bad_signature:
                hashes[1] = "0" * 64
            (assets / "SHA256SUMS.txt").write_text("".join(f"{digest}  {name}\n" for digest, name in zip(hashes, names)))
            release = {"draft": False, "prerelease": handover == "stage", "tag_name": f"desktop-v{version}",
                       "html_url": f"https://github.com/is-pan/rabah-desktop-releases/releases/tag/desktop-v{version}",
                       "published_at": "2026-10-13T00:00:00Z", "body": "Desktop",
                       "assets": [{"name": name} for name in names + ["SHA256SUMS.txt"]]}
            (base / "releases.json").write_text(json.dumps([release]))
            # The old updater and a previous Desktop version both exist.
            old = bucket / "updater/latest.json"
            old.parent.mkdir()
            old.write_text("old Companion updater")
            tauri = bucket / "desktop/updater/latest.json"
            tauri.parent.mkdir(parents=True)
            tauri.write_text("existing Tauri updater")
            stale = bucket / "versions/desktop-v0.1.66/file"
            stale.parent.mkdir(parents=True)
            stale.write_text("old Desktop")
            (bins / "gh").write_text("""#!/usr/bin/env python3
import os, shutil, sys
from pathlib import Path
base = Path(os.environ['FIXTURE'])
args = sys.argv[1:]
if args[0] == 'api': print((base/'releases.json').read_text())
else:
    out = Path(args[args.index('--dir')+1])
    for i, value in enumerate(args):
        if value == '--pattern': shutil.copyfile(base/'assets'/args[i+1], out/args[i+1])
""")
            (bins / "aws").write_text("""#!/usr/bin/env python3
import os, sys
from pathlib import Path
base = Path(os.environ['FIXTURE']); bucket=base/'bucket'; args=sys.argv[1:]
with (base/'calls').open('a') as log: log.write(' '.join(args)+'\\n')
if args[:2] == ['s3','cp']:
    source, target = args[2:4]
    if source.startswith('s3://'):
        data=(bucket/source.split('/',3)[3]).read_bytes()
        if os.environ.get('CORRUPT_READBACK'): data=b'wrong bytes'
        sys.stdout.buffer.write(data)
    else:
        path=bucket/target.split('/',3)[3]; path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(Path(source).read_bytes())
elif args[1] == 'list-objects-v2':
    print('\\t'.join(str(p.relative_to(bucket)) for p in bucket.rglob('*') if p.is_file() and str(p.relative_to(bucket)).startswith('versions/')))
elif args[1] == 'delete-object': (bucket/args[args.index('--key')+1]).unlink()
""")
            (bins / "sha256sum").write_text("""#!/usr/bin/env python3
import hashlib, sys
from pathlib import Path
data=Path(sys.argv[1]).read_bytes() if len(sys.argv)>1 else sys.stdin.buffer.read()
print(hashlib.sha256(data).hexdigest()+'  file')
""")
            (bins / "stat").write_text("""#!/usr/bin/env python3
import sys
from pathlib import Path
print(Path(sys.argv[-1]).stat().st_size)
""")
            for path in bins.iterdir():
                path.chmod(0o755)
            env = {**os.environ, "PATH": str(bins) + os.pathsep + os.environ["PATH"],
                   "FIXTURE": tmp, "RUNNER_TEMP": tmp, "GITHUB_REPOSITORY": "is-pan/rabah-desktop-releases",
                   "R2_ACCOUNT_ID": "fixture", "R2_ACCESS_KEY_ID": "fixture",
                   "R2_SECRET_ACCESS_KEY": "fixture", "R2_BUCKET_NAME": bucket_name,
                   "DOWNLOAD_BASE_URL": "https://download.rabah.ai"}
            if corrupt_readback:
                env["CORRUPT_READBACK"] = "1"
            if handover == "stage":
                env["ELECTRON_STAGE_TAG"] = f"desktop-v{version}"
            elif handover == "production":
                env["ELECTRON_TAURI_HANDOVER_TAG"] = f"desktop-v{version}"
            result = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode == 0, not fail, result.stderr + result.stdout)
            self.assertEqual(old.read_text(), "old Companion updater")
            manifest = bucket / "desktop/latest.json"
            if handover == "stage":
                self.assertFalse(manifest.exists())
                self.assertEqual(tauri.read_text(), "existing Tauri updater")
                staged = json.loads((bucket/"desktop/updater-test/latest.json").read_text())
                self.assertEqual(staged["version"], version)
                self.assertIn("/desktop/updater-test/versions/", staged["platforms"]["windows-x86_64"]["url"])
                self.assertFalse((bucket/"desktop/electron/latest.yml").exists())
                self.assertFalse((bucket/"latest").exists())
                return
            if fail:
                self.assertFalse(manifest.exists())
                self.assertTrue(stale.exists())
                self.assertEqual(tauri.read_text(), "existing Tauri updater")
                self.assertFalse((bucket/"desktop/electron/latest.yml").exists())
            else:
                self.assertEqual(json.loads(manifest.read_text())["version"], version)
                self.assertFalse((bucket/"desktop/index.html").exists())
                if electron:
                    if handover == "production":
                        self.assertEqual(json.loads(tauri.read_text())["version"], version)
                    else:
                        self.assertEqual(tauri.read_text(), "existing Tauri updater")
                    self.assertTrue(stale.exists())
                    for name in names[:7]:
                        self.assertEqual((bucket/"desktop/electron"/name).read_bytes(), (assets/name).read_bytes())
                    calls = (base/"calls").read_text()
                    self.assertLess(calls.index(f"desktop/electron/{win}"), calls.index("desktop/electron/latest.yml"))
                    self.assertEqual((bucket/"latest/Rabah-Desktop-Windows-x64-setup.exe").read_bytes(), win.encode())
                else:
                    self.assertEqual(json.loads(tauri.read_text())["version"], version)
                    self.assertFalse(stale.exists())


if __name__ == "__main__":
    unittest.main()
