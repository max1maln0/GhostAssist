import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

from config.env_file import update_env
from config.migration import ConfigurationError, migrate_env
from config.settings import Settings, load_settings, validate_hotkeys


class ConfigurationTests(unittest.TestCase):
    def test_interview_preferences_are_optional_and_persist_without_migration(self):
        update_env({"START_MODE": "INTERVIEW", "BRIEF_ANSWERS": "true"}, self.path)
        settings = load_settings(self.path)
        self.assertEqual(settings.groups.application.start_mode, "INTERVIEW")
        self.assertTrue(settings.groups.application.brief_answers)
        self.assertEqual(settings.schema_version, 2)
        with self.assertRaises(ValidationError):
            Settings(_env_file=None, start_mode="invalid")

    def test_delete_removes_existing_mixed_case_secrets_from_disk(self):
        self.path.write_text(
            "SCHEMA_VERSION=2\ngemini_api_key=old-secret # keep\n"
            "GEMINI_API_KEY=current-secret\nunknown=value\n",
            encoding="utf-8",
        )
        update_env({"GEMINI_API_KEY": ""}, self.path)
        written = self.path.read_text(encoding="utf-8")
        self.assertNotIn("secret", written)
        self.assertIn("# keep", written)
        self.assertIn("unknown=value", written)
        self.assertFalse(load_settings(self.path).has_api_key)

    def test_existing_explicit_assignment_beats_implicit_new_audio_default(self):
        custom = "<ctrl>+<shift>+<f11>"
        settings = Settings(_env_file=None, hotkey_mode=custom)
        validate_hotkeys(settings)
        self.assertEqual(settings.hotkey_mode, custom)
        self.assertNotEqual(settings.hotkey_audio, custom)

    def test_live_default_uses_second_bank_when_first_is_full(self):
        names = [
            name
            for name in Settings.model_fields
            if name.startswith("hotkey_") and name != "hotkey_live"
        ]
        bank = [f"<ctrl>+<alt>+<f{index}>" for index in range(1, 13) if index != 4]
        explicit = dict(zip(names[:12], [*bank, "<ctrl>+<shift>+<f6>"], strict=True))
        explicit[names[12]] = "<ctrl>+<alt>+<shift>+<f12>"
        settings = Settings(_env_file=None, **explicit)
        validate_hotkeys(settings)
        self.assertEqual(settings.hotkey_live, "<ctrl>+<alt>+<shift>+<f1>")
        self.assertEqual({name: getattr(settings, name) for name in explicit}, explicit)

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / ".env"
        self.environment = patch.dict(os.environ, {}, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_legacy_migration_preserves_values_comments_and_profiles(self):
        original = "# comment\nGEMINI_API_KEY='private-test-key'\nGEMINI_MODEL=custom\nAUDIO_DEVICE='Headset'\nHOTKEY_SCREEN='<alt>+z'\nACTIVE_PROFILE=my.md\nUNKNOWN=keep\n"
        self.path.write_text(original, encoding="utf-8")
        original_bytes = self.path.read_bytes()
        profile = self.path.parent / "my.md"
        profile.write_text("private profile", encoding="utf-8")
        settings = load_settings(self.path)
        self.assertEqual(settings.gemini_api_key.get_secret_value(), "private-test-key")
        self.assertEqual(settings.groups.provider.model, "custom")
        self.assertEqual(settings.hotkey_screen, "<alt>+z")
        self.assertEqual(settings.groups.audio.device, "Headset")
        migrated = self.path.read_bytes()
        self.assertIn(original_bytes, migrated)
        self.assertIn(b"SCHEMA_VERSION='2'", migrated)
        self.assertFalse(migrate_env(self.path))
        self.assertEqual(self.path.read_bytes(), migrated)
        self.assertEqual(profile.read_text(encoding="utf-8"), "private profile")
        self.assertNotIn("private-test-key", repr(settings) + repr(settings.groups))

    def test_missing_file_and_defaults(self):
        settings = load_settings(self.path)
        self.assertEqual(settings.schema_version, 2)
        self.assertFalse(self.path.exists())
        self.assertEqual(settings.groups.memory.depth, 6)

    def test_future_duplicate_and_invalid_versions_never_written(self):
        for content in (
            "SCHEMA_VERSION=9\n",
            "SCHEMA_VERSION=1\nSCHEMA_VERSION=1\n",
            "SCHEMA_VERSION=oops\n",
        ):
            with self.subTest(content=content):
                self.path.write_text(content, encoding="utf-8")
                with self.assertRaises(ConfigurationError):
                    load_settings(self.path)
                with self.assertRaises(ConfigurationError):
                    update_env({"GEMINI_MODEL": "new"}, self.path)
                self.assertEqual(self.path.read_text(encoding="utf-8"), content)

    def test_bad_encoding_and_syntax(self):
        for data in (b"GEMINI_API_KEY='unterminated\n", b"\xff\xfeinvalid"):
            self.path.write_bytes(data)
            with self.assertRaises(ConfigurationError):
                load_settings(self.path)
            self.assertEqual(self.path.read_bytes(), data)

    def test_invalid_values_block_migration_even_with_environment_override(self):
        self.path.write_text("AUDIO_MAX_SECONDS=500\n", encoding="utf-8")
        with patch.dict(os.environ, {"AUDIO_MAX_SECONDS": "10"}):
            with self.assertRaises(ValidationError):
                load_settings(self.path)
        self.assertNotIn("SCHEMA_VERSION", self.path.read_text(encoding="utf-8"))

    def test_failed_write_preserves_original_and_cleans_temporary_file(self):
        original = b"GEMINI_API_KEY='private-test-key'\n"
        self.path.write_bytes(original)
        with patch(
            "config.env_file.replace_file", side_effect=PermissionError("denied")
        ):
            with self.assertRaises(PermissionError):
                load_settings(self.path)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(
            sorted(p.name for p in self.path.parent.iterdir()), [".env", ".env.lock"]
        )

    def test_environment_precedence_and_raw_file_version(self):
        self.path.write_text("GEMINI_MODEL=file-model\n", encoding="utf-8")
        with patch.dict(os.environ, {"GEMINI_MODEL": "environment-model"}):
            self.assertEqual(load_settings(self.path).gemini_model, "environment-model")
        self.assertIn("GEMINI_MODEL=file-model", self.path.read_text(encoding="utf-8"))
        self.path.write_text("SCHEMA_VERSION=9\n", encoding="utf-8")
        with patch.dict(os.environ, {"SCHEMA_VERSION": "1"}):
            with self.assertRaises(ConfigurationError):
                load_settings(self.path)

    def test_secret_validation_error_does_not_include_key(self):
        with self.assertRaises(ValidationError) as error:
            Settings(
                _env_file=None, gemini_api_key="private-test-key", schema_version=9
            )
        self.assertNotIn("private-test-key", str(error.exception))

    def test_dotenv_interpolation_and_unknown_environment_version(self):
        self.path.write_text("BASE=20\nTASK_TIMEOUT=${BASE}\n", encoding="utf-8")
        self.assertEqual(load_settings(self.path).task_timeout, 20)
        self.assertIn("TASK_TIMEOUT=${BASE}", self.path.read_text(encoding="utf-8"))
        before = self.path.read_bytes()
        with patch.dict(os.environ, {"SCHEMA_VERSION": "9"}):
            with self.assertRaises(ValidationError):
                load_settings(self.path)
        self.assertEqual(self.path.read_bytes(), before)

    def test_version_case_is_consistent_with_settings_loading(self):
        self.path.write_text("schema_version=9\n", encoding="utf-8")
        with self.assertRaises(ConfigurationError):
            load_settings(self.path)
        self.path.write_text("schema_version=1\n", encoding="utf-8")
        update_env({"MEMORY_DEPTH": "3"}, self.path)
        self.assertEqual(load_settings(self.path).memory_depth, 3)
        self.assertEqual(
            self.path.read_text(encoding="utf-8").upper().count("SCHEMA_VERSION"), 1
        )
