import io
import os
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from tools import deploy_receiver


class DeploymentReceiverTests(unittest.TestCase):
    def setUp(self):
        self.client = deploy_receiver.app.test_client()
        self.env = patch.dict(os.environ, {"DEPLOY_PASSWORD": "a" * 32}, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_unauthorized_upload_is_rejected(self):
        response = self.client.post("/deploy", data={"archive": (io.BytesIO(b"x"), "release.zip")})
        self.assertEqual(response.status_code, 401)

    def test_authorized_upload_calls_fixed_deploy(self):
        with patch.object(deploy_receiver, "_deploy") as deploy:
            response = self.client.post(
                "/deploy", headers={"Authorization": "Bearer " + "a" * 32},
                data={"archive": (io.BytesIO(b"zip-data"), "release.zip")},
            )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(response.get_json()["service"], "thecg")
        self.assertIn("within about 30 seconds", response.get_json()["caution"])
        deploy.assert_called_once()

    def test_archive_path_traversal_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "bad.zip"
            with zipfile.ZipFile(archive, "w") as zf:
                zf.writestr("../escape.txt", "unsafe")
            target = Path(temp) / "target"
            target.mkdir()
            with self.assertRaisesRegex(ValueError, "unsafe path"):
                deploy_receiver._unpack(archive, target)
            self.assertFalse((Path(temp).parent / "escape.txt").exists())

    @unittest.skipUnless(os.name == "posix", "Unix file modes only")
    def test_unpacked_files_are_read_only(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "app.zip"
            info = zipfile.ZipInfo("app.py")
            info.create_system = 3
            info.external_attr = (0o100666 << 16)
            with zipfile.ZipFile(archive, "w") as zf:
                zf.writestr(info, "print('ok')\n")
            target = Path(temp) / "target"
            target.mkdir()
            deploy_receiver._unpack(archive, target)
            self.assertEqual(stat.S_IMODE((target / "app.py").stat().st_mode), 0o644)
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o755)

    def test_archive_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "link.zip"
            info = zipfile.ZipInfo("link")
            info.create_system = 3
            info.external_attr = (0o120777 << 16)
            with zipfile.ZipFile(archive, "w") as zf:
                zf.writestr(info, "../../etc/passwd")
            with self.assertRaisesRegex(ValueError, "link or special"):
                deploy_receiver._unpack(archive, Path(temp) / "target")


if __name__ == "__main__":
    unittest.main()
