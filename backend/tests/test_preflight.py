from app.core.config import settings
from app.services.preflight import run_preflight


def test_preflight_does_not_read_legacy_account_registry(tmp_path, monkeypatch) -> None:
    root = tmp_path / "x-auto-post"
    (root / "app").mkdir(parents=True)
    (root / "config").mkdir()
    (root / "app" / "cli.py").write_text("# test", encoding="utf-8")
    (root / "config" / "settings.json").write_text("{}", encoding="utf-8")
    roles = tmp_path / "roles.json"
    accounts = tmp_path / "accounts.json"
    roles.write_text("not used by Web preflight", encoding="utf-8")
    accounts.write_text("not used by Web preflight", encoding="utf-8")
    monkeypatch.setattr(settings, "x_auto_post_root", str(root))
    monkeypatch.setattr(settings, "existing_roles_path", str(roles))
    monkeypatch.setattr(settings, "existing_accounts_path", str(accounts))
    monkeypatch.setattr(settings, "allow_existing_tool_execution", False)
    monkeypatch.setattr("app.services.preflight.get_emergency_stop", lambda: (False, "settings"))

    result = run_preflight(account_source_id="external-1", profile_id="profile-1")

    assert result["dry_run_ready"] is False
    assert result["live_ready"] is False
    assert any(item["name"] == "external_execution" and item["ok"] is False for item in result["checks"])
    check_names = {item["name"] for item in result["checks"]}
    assert "account_registry" not in check_names
    assert "roles_config" not in check_names
    assert "accounts_config" not in check_names
    assert all("secret" not in str(item).lower() for item in result["checks"])


def test_preflight_ignores_legacy_enabled_false(tmp_path, monkeypatch) -> None:
    root = tmp_path / "x-auto-post"
    (root / "app").mkdir(parents=True)
    (root / "config").mkdir()
    (root / "app" / "cli.py").write_text("# test", encoding="utf-8")
    (root / "config" / "settings.json").write_text("{}", encoding="utf-8")
    roles = tmp_path / "roles.json"
    accounts = tmp_path / "accounts.json"
    roles.write_text("not used by Web preflight", encoding="utf-8")
    accounts.write_text('{"accounts": [{"accountId": "external-1", "enabled": false}]}', encoding="utf-8")
    monkeypatch.setattr(settings, "x_auto_post_root", str(root))
    monkeypatch.setattr(settings, "existing_roles_path", str(roles))
    monkeypatch.setattr(settings, "existing_accounts_path", str(accounts))
    monkeypatch.setattr(settings, "allow_existing_tool_execution", True)
    monkeypatch.setattr("app.services.preflight.get_emergency_stop", lambda: (False, "settings"))

    result = run_preflight(account_source_id="external-1", profile_id="profile-1")

    check_names = {item["name"] for item in result["checks"]}
    assert "account_registry" not in check_names
    assert "roles_config" not in check_names
    assert "accounts_config" not in check_names
