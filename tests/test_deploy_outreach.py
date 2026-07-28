from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "deploy-outreach.ps1"
SERVICE = ROOT / "deploy" / "stripe-fulfillment.service"


def _script() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def _service() -> str:
    return SERVICE.read_text(encoding="utf-8")


def test_deploy_script_is_parameterized_and_contains_no_credentials():
    source = _script()

    for parameter in ("RemoteHost", "RemoteUser", "SshKeyPath", "DryRun"):
        assert re.search(rf"\${parameter}\b", source)

    ipv4_literals = set(re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", source))
    assert ipv4_literals <= {"127.0.0.1"}
    assert not re.search(r"(?i)\b(?:passwd|pwd|secret)\s*=", source)
    assert "sshpass" not in source.lower()


def test_dry_run_runs_verification_and_packages_before_any_remote_command():
    source = _script()

    assert "python -m pytest portal/tests -v" in source
    assert (
        "python -m unittest tests.test_b2b_trial_ui "
        "tests.test_outreach_admin_ui test_customer_cost_labels -v"
    ) in source
    assert "JavaScript syntax OK" in source
    assert "git archive" in source
    assert re.search(r"if\s*\(\$DryRun\)[\s\S]+?\breturn\b", source)

    dry_run_return = source.index("return", source.index("if ($DryRun)"))
    first_ssh = min(
        index
        for token in ("& ssh", "& scp")
        if (index := source.find(token)) >= 0
    )
    assert dry_run_return < first_ssh


def test_real_deploy_refuses_tracked_dirty_state():
    source = _script()

    assert "git diff --quiet --" in source
    assert "git diff --cached --quiet --" in source
    assert "tracked changes" in source.lower()
    assert re.search(r"if\s*\(-not \$DryRun\)[\s\S]+?Assert-TrackedGitStateClean", source)


def test_upload_archive_excludes_runtime_data_and_remote_backup_covers_live_files():
    source = _script()

    for excluded in (
        "(^|/)env$",
        r"\.sqlite",
        "token.*cache",
        r"\.log",
        "postgres",
        "pgdata",
    ):
        assert excluded in source

    for remote_path in (
        "/home/ubuntu/stripe-fulfillment",
        "/home/ubuntu/iwanttoken-site/index.html",
        "/etc/nginx/sites-available/iwanttoken",
        "/etc/systemd/system/stripe-fulfillment.service",
        "/etc/systemd/system/iwanttoken-outreach.service",
        "/etc/systemd/system/iwanttoken-outreach.timer",
    ):
        assert remote_path in source

    assert "backups/outreach-" in source
    assert 'install -d -m 0700 -o root -g root "$backup_dir"' in source
    assert 'tar -czf "$backup_dir/stripe-fulfillment.tar.gz"' in source


def test_deploy_stages_then_atomically_replaces_release_and_static_files():
    source = _script()

    assert "Assert-ArchiveContainsRequiredFiles" in source
    assert "stripe-fulfillment.release-" in source
    assert "stripe-fulfillment.previous-" in source
    assert "iwanttoken-site/index.html.new-" in source
    assert "iwanttoken-outreach-admin/index.html.new-" in source
    assert "mv " in source
    assert "iwanttoken-b2b-poster-concept.png" in source
    assert "assets/iwanttoken-b2b-poster.png" in source


def test_deploy_builds_venv_validates_before_restart_and_keeps_timer_disabled():
    source = _script()

    required_in_order = (
        '.venv/bin/pip" install --disable-pip-version-check --requirement',
        '.venv/bin/python" -m py_compile',
        "systemd-analyze verify",
        "nginx -t",
        "systemctl restart stripe-fulfillment.service",
    )
    positions = [
        source.rindex(token)
        if token == "systemctl restart stripe-fulfillment.service"
        else source.index(token)
        for token in required_in_order
    ]
    assert positions == sorted(positions)

    assert "systemctl disable --now iwanttoken-outreach.timer" in source
    assert "systemctl enable iwanttoken-outreach.timer" not in source
    assert "systemctl start iwanttoken-outreach.timer" not in source
    assert "/health" in source


def test_portal_service_uses_venv_unprivileged_user_and_hardening():
    source = _service()

    assert "User=ubuntu" in source
    assert "Group=ubuntu" in source
    assert "WorkingDirectory=/home/ubuntu/stripe-fulfillment" in source
    assert "EnvironmentFile=/home/ubuntu/stripe-fulfillment/env" in source
    assert (
        "ExecStart=/home/ubuntu/stripe-fulfillment/.venv/bin/python "
        "/home/ubuntu/stripe-fulfillment/fulfill.py"
    ) in source
    assert "NoNewPrivileges=true" in source
    assert "PrivateTmp=true" in source
    assert "ProtectSystem=strict" in source
    assert "ReadWritePaths=/home/ubuntu/stripe-fulfillment" in source
    assert "Restart=on-failure" in source
