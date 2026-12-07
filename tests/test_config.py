import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from meet_halfway.config import (
    DEFAULT_DEEPSEEK_BASE_URL,
    DEFAULT_DEEPSEEK_MODEL,
    get_amap_key,
    get_deepseek_config,
    get_setting,
    load_env,
)


class ConfigTests(unittest.TestCase):
    def temp_dir(self) -> Path:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return Path(directory.name)

    def write_env(self, text: str) -> Path:
        path = self.temp_dir() / ".env"
        path.write_text(text, encoding="utf-8")
        return path

    def test_loads_quoted_values_comments_and_export(self) -> None:
        path = self.write_env(
            "# comment\n"
            "AMAP_WEB_KEY='amap-key'\n"
            "export DEEPSEEK_API_KEY=sk-test # inline comment\n"
            'DEEPSEEK_MODEL="deepseek-reasoner"\n'
            "INVALID LINE\n"
            "=empty\n"
        )

        with patch.dict(os.environ, {}, clear=True):
            loaded = load_env(path)

            self.assertEqual(loaded["AMAP_WEB_KEY"], "amap-key")
            self.assertEqual(loaded["DEEPSEEK_API_KEY"], "sk-test")
            self.assertEqual(loaded["DEEPSEEK_MODEL"], "deepseek-reasoner")
            self.assertNotIn("INVALID LINE", loaded)
            self.assertEqual(os.environ["AMAP_WEB_KEY"], "amap-key")

    def test_existing_environment_wins_and_empty_environment_is_filled(self) -> None:
        path = self.write_env("AMAP_WEB_KEY=from-file\nDEEPSEEK_API_KEY=from-file\n")

        with patch.dict(os.environ, {"AMAP_WEB_KEY": "from-env", "DEEPSEEK_API_KEY": ""}, clear=True):
            load_env(path)

            self.assertEqual(os.environ["AMAP_WEB_KEY"], "from-env")
            self.assertEqual(os.environ["DEEPSEEK_API_KEY"], "from-file")

    def test_missing_file_and_empty_values_are_ignored(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(load_env(self.temp_dir() / "missing.env"), {})

        path = self.write_env("AMAP_WEB_KEY=\nDEEPSEEK_API_KEY=   \n")
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(load_env(path), {})

    def test_get_setting_reads_the_configured_env_file(self) -> None:
        path = self.write_env(
            "AMAP_WEB_KEY=amap-key\n"
            "DEEPSEEK_API_KEY=sk-test\n"
            "DEEPSEEK_BASE_URL=https://example.test/v1/\n"
        )

        with patch.dict(os.environ, {"MEET_HALFWAY_ENV_FILE": str(path)}, clear=True):
            self.assertEqual(get_amap_key(), "amap-key")
            self.assertEqual(get_setting("NOT_SET"), None)

            config = get_deepseek_config()

            assert config is not None
            self.assertEqual(config.api_key, "sk-test")
            self.assertEqual(config.base_url, "https://example.test/v1")
            self.assertEqual(config.model, DEFAULT_DEEPSEEK_MODEL)

    def test_get_setting_prefers_environment_and_deepseek_defaults(self) -> None:
        path = self.write_env("AMAP_WEB_KEY=from-file\nDEEPSEEK_API_KEY=sk-test\n")

        with patch.dict(
            os.environ,
            {"AMAP_WEB_KEY": "from-env", "MEET_HALFWAY_ENV_FILE": str(path)},
            clear=True,
        ):
            self.assertEqual(get_setting("AMAP_WEB_KEY"), "from-env")

            config = get_deepseek_config()

            assert config is not None
            self.assertEqual(config.base_url, DEFAULT_DEEPSEEK_BASE_URL)
            self.assertEqual(config.model, DEFAULT_DEEPSEEK_MODEL)

    def test_deepseek_config_is_none_without_a_key(self) -> None:
        path = self.write_env("AMAP_WEB_KEY=amap-key\n")

        with patch.dict(os.environ, {"MEET_HALFWAY_ENV_FILE": str(path)}, clear=True):
            self.assertIsNone(get_deepseek_config())
