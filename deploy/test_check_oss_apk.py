"""Focused regressions for the standard-library OSS APK verifier."""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import check_oss_apk as check


class OssApkVerifierTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = self.root / "BuildConfig.java"
        self.apk = self.root / "fixture.apk"

    def config_with_values(self, values):
        self.config.write_text(
            "\n".join(f"public static final String {name} = \"{value}\";" for name, value in values.items()),
            encoding="utf-8",
        )

    def archive(self, contents):
        with ZipFile(self.apk, "w") as z:
            for name, content in contents.items():
                z.writestr(name, content)

    def test_config_rejects_each_nonempty_value(self):
        empty = dict.fromkeys(check.FIELDS, "")
        self.config_with_values(empty)
        check.check_build_config(self.config)
        for field in check.FIELDS:
            with self.subTest(field=field):
                self.config_with_values({**empty, field: "synthetic-default"})
                with self.assertRaisesRegex(ValueError, field):
                    check.check_build_config(self.config)

    def test_config_rejects_missing_field(self):
        self.config_with_values(dict.fromkeys(check.FIELDS[:-1], ""))
        with self.assertRaisesRegex(ValueError, check.FIELDS[-1]):
            check.check_build_config(self.config)

    def test_archive_rejects_missing_dex(self):
        self.archive({"AndroidManifest.xml": b"stub manifest"})
        with self.assertRaisesRegex(ValueError, r"classes\.dex"):
            check.check_archive(self.apk)

    def test_archive_rejects_corrupt_dex(self):
        payload = b"this stand-in for a DEX will be corrupted"
        self.archive({"AndroidManifest.xml": b"stub manifest", "classes.dex": payload})
        check.check_archive(self.apk)
        self.apk.write_bytes(self.apk.read_bytes().replace(payload, b"x" * len(payload)))
        with self.assertRaisesRegex(ValueError, "corrupt"):
            check.check_archive(self.apk)

    def test_archive_rejects_sentinel_in_nonprimary_dex(self):
        self.archive(
            {
                "AndroidManifest.xml": b"stub manifest",
                "classes.dex": b"stub primary DEX",
                "classes2.dex": check.SENTINEL_PREFIX + b"token",
            }
        )
        with self.assertRaisesRegex(ValueError, "synthetic"):
            check.check_archive(self.apk)

    def test_package_matches_application_and_version(self):
        badging = "package: name='com.yupan.stocknews' versionCode='23' versionName='1.2.0'\n"
        with patch.object(check.subprocess, "run") as verify, patch.object(
            check.subprocess, "check_output", return_value=badging
        ):
            check.check_package(self.root, self.apk, "1.2.0")
            self.assertEqual(verify.call_args.args[0][1:], ["verify", str(self.apk)])
            self.assertTrue(verify.call_args.kwargs["check"])
            with self.assertRaisesRegex(ValueError, "1.2.1"):
                check.check_package(self.root, self.apk, "1.2.1")

    def test_package_rejects_signer_failure(self):
        failure = subprocess.CalledProcessError(1, ["apksigner", "verify"])
        with patch.object(check.subprocess, "run", side_effect=failure), patch.object(
            check.subprocess, "check_output"
        ) as badging:
            with self.assertRaises(subprocess.CalledProcessError):
                check.check_package(self.root, self.apk, "1.2.0")
            badging.assert_not_called()


if __name__ == "__main__":
    unittest.main()
