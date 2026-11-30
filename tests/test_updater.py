import io
import os
import sys
import tarfile
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from core import updater


class TestUpdater(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.temp_path = Path(self.temp_dir.name).resolve()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_version_parsing_and_comparison(self):
        self.assertTrue(updater.is_newer_version("v1.0.7", "1.0.6"))
        self.assertTrue(updater.is_newer_version("v1.1.0-rc.1", "1.0.6"))
        self.assertTrue(updater.is_newer_version("v1.1.0-rc.2", "1.1.0-rc.1"))
        self.assertTrue(updater.is_newer_version("v1.1.0", "1.1.0-rc.2"))
        self.assertFalse(updater.is_newer_version("v1.0.6", "1.1.0-rc.1"))
        self.assertFalse(updater.is_newer_version("v1.1.0-rc.1", "1.1.0-rc.1"))
        self.assertFalse(updater.is_newer_version("invalid-tag", "1.0.0"))

    @patch("urllib.request.urlopen")
    def test_fetch_latest_version_redirect_and_errors(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.geturl.return_value = "https://github.com/Ferrddd/ag-bypass/releases/tag/v1.1.0"
        mock_urlopen.return_value.__enter__.return_value = mock_resp
        self.assertEqual(updater.fetch_latest_version(), "v1.1.0")

        mock_urlopen.side_effect = urllib.error.URLError("offline")
        self.assertIsNone(updater.fetch_latest_version())

    def test_download_and_apply_tar_preserves_config_json(self):
        app_dir = self.temp_path / "app"
        (app_dir / "core").mkdir(parents=True)
        (app_dir / "ag").write_text("#!/usr/bin/env python3\n# old\n", encoding="utf-8")
        (app_dir / "core" / "__init__.py").write_text('__version__ = "1.0.6"\n', encoding="utf-8")
        user_cfg = '{"custom": true, "nodes": ["1.2.3.4"]}\n'
        (app_dir / "config.json").write_text(user_cfg, encoding="utf-8")

        tar_bytes = io.BytesIO()
        with tarfile.open(fileobj=tar_bytes, mode="w:gz") as tf:
            files = {
                "ag": b"#!/usr/bin/env python3\n# new\n",
                "core/__init__.py": b'__version__ = "1.1.0"\n',
                "config.json": b'{"custom": false, "nodes": []}\n',
                "../escape.txt": b"evil",
            }
            for name, content in files.items():
                ti = tarfile.TarInfo(name=name)
                ti.size = len(content)
                tf.addfile(ti, io.BytesIO(content))
        tar_bytes.seek(0)

        mock_resp = MagicMock()
        mock_resp.headers = {"Content-Length": str(len(tar_bytes.getvalue()))}
        mock_resp.read.side_effect = [tar_bytes.getvalue(), b""]
        mock_cm = MagicMock()
        mock_cm.__enter__.return_value = mock_resp

        with patch.object(sys, "platform", "linux"), \
             patch("sys.stdout", io.StringIO()), \
             patch("urllib.request.urlopen", return_value=mock_cm):
            ok, msg = updater.download_and_apply_update("v1.1.0", app_dir)

        self.assertTrue(ok, msg)
        self.assertIn("config.json сохранён", msg)
        self.assertEqual((app_dir / "ag").read_text(encoding="utf-8"), "#!/usr/bin/env python3\n# new\n")
        self.assertEqual((app_dir / "core" / "__init__.py").read_text(encoding="utf-8"), '__version__ = "1.1.0"\n')
        self.assertEqual((app_dir / "config.json").read_text(encoding="utf-8"), user_cfg)
        self.assertFalse((self.temp_path / "escape.txt").exists())

    def test_download_and_apply_zip_creates_config_only_when_missing(self):
        app_dir = self.temp_path / "win_app"
        app_dir.mkdir()

        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, "w") as zf:
            zf.writestr("ag", "#!/usr/bin/env python3\n")
            zf.writestr("core/__init__.py", '__version__ = "1.1.0"\n')
            zf.writestr("config.json", '{"default": true}\n')
        zip_raw = zip_buf.getvalue()

        mock_resp = MagicMock()
        mock_resp.headers = {"Content-Length": str(len(zip_raw))}
        mock_resp.read.side_effect = [zip_raw, b""]
        mock_cm = MagicMock()
        mock_cm.__enter__.return_value = mock_resp

        with patch.object(sys, "platform", "win32"), \
             patch("sys.stdout", io.StringIO()), \
             patch("urllib.request.urlopen", return_value=mock_cm):
            ok, _ = updater.download_and_apply_update("v1.1.0", app_dir)

        self.assertTrue(ok)
        self.assertEqual((app_dir / "config.json").read_text(encoding="utf-8"), '{"default": true}\n')

    def test_maybe_prompt_and_update_choices(self):
        fake_tty = MagicMock()
        fake_tty.isatty.return_value = True

        # Declining update -> returns False and continues on current version
        out_no = io.StringIO()
        out_no.isatty = lambda: True
        with patch("sys.stdin", fake_tty), \
             patch("sys.stdout", out_no), \
             patch.dict(os.environ, {}, clear=False), \
             patch("core.updater.fetch_latest_version", return_value="v1.1.0"), \
             patch("core.updater.download_and_apply_update") as mock_dl, \
             patch("builtins.input", return_value="n"):
            os.environ.pop("AG_NO_UPDATE_CHECK", None)
            self.assertFalse(updater.maybe_prompt_and_update(self.temp_path, current_version="1.0.6", cmd="status"))
            mock_dl.assert_not_called()
            self.assertIn("Продолжаем на текущей версии", out_no.getvalue())

        # Accepting update -> downloads and returns True
        out_yes = io.StringIO()
        out_yes.isatty = lambda: True
        with patch("sys.stdin", fake_tty), \
             patch("sys.stdout", out_yes), \
             patch("core.updater.fetch_latest_version", return_value="v1.1.0"), \
             patch("core.updater.download_and_apply_update", return_value=(True, "Обновлено до v1.1.0 (config.json сохранён).")) as mock_dl, \
             patch("builtins.input", return_value="y"):
            self.assertTrue(updater.maybe_prompt_and_update(self.temp_path, current_version="1.0.6", cmd="on"))
            mock_dl.assert_called_once_with("v1.1.0", self.temp_path)

        # check command skips update prompt even on TTY
        with patch("sys.stdin", fake_tty), \
             patch("sys.stdout", out_yes), \
             patch("core.updater.fetch_latest_version") as mock_fetch:
            self.assertFalse(updater.maybe_prompt_and_update(self.temp_path, current_version="1.0.6", cmd="check"))
            mock_fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
