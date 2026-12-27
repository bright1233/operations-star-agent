import pytest
from pydantic import ValidationError

from app.core.config import Settings


def test_production_settings_reject_default_secret_key() -> None:
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        Settings(_env_file=None, app_env="production")


def test_production_settings_reject_conflicting_write_switches() -> None:
    with pytest.raises(ValidationError, match="GLOBAL_WRITE_ENABLED"):
        Settings(
            _env_file=None,
            app_env="production",
            secret_key="a" * 48,
            global_write_enabled=True,
            global_dry_run=True,
        )


def test_safe_production_settings_are_accepted() -> None:
    settings = Settings(
        _env_file=None,
        app_env="production",
        secret_key="a" * 48,
        global_write_enabled=False,
        global_dry_run=True,
        cors_origins="https://ops.example.com",
    )
    assert settings.refresh_token_days == 14
