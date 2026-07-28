from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "deploy-outreach.ps1"
SERVICE = ROOT / "deploy" / "stripe-fulfillment.service"
WORKER_SERVICE = ROOT / "deploy" / "iwanttoken-outreach.service"


def _script() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def _service() -> str:
    return SERVICE.read_text(encoding="utf-8")


def _worker_service() -> str:
    return WORKER_SERVICE.read_text(encoding="utf-8")


def test_deploy_script_is_parameterized_and_contains_no_credentials():
    source = _script()

    for parameter in ("RemoteHost", "RemoteUser", "SshKeyPath", "AppUser", "DryRun"):
        assert re.search(rf"\${parameter}\b", source)

    ipv4_literals = set(re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", source))
    assert ipv4_literals <= {"127.0.0.1"}
    assert not re.search(r"(?i)\b(?:passwd|pwd|secret)\s*=", source)
    assert "sshpass" not in source.lower()


def test_app_user_defaults_to_admin_and_is_verified_before_upload():
    source = _script()

    assert re.search(r'\[string\]\$AppUser\s*=\s*"admin"', source)
    assert "getent passwd" in source
    assert "getent group" in source
    assert "Remote application user or matching group does not exist" in source
    assert source.index("getent passwd") < source.index("& scp")


def test_remote_ownership_and_runuser_use_the_parameterized_identity():
    source = _script()

    for forbidden in (
        "-o ubuntu",
        "-g ubuntu",
        "ubuntu:ubuntu",
        "runuser -u ubuntu",
    ):
        assert forbidden not in source

    assert 'app_user="$3"' in source
    assert 'app_group="$app_user"' in source
    assert '-o "$app_user" -g "$app_group"' in source
    assert 'chown -R "${app_user}:${app_group}"' in source
    assert 'runuser -u "$app_user"' in source
    assert 's/^User=.*/User=$app_user/' in source
    assert 's/^Group=.*/Group=$app_group/' in source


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


def test_pre_swap_systemd_verify_uses_release_path_copies_only():
    source = _script()

    assert 'verify_dir="$stage_dir/verify-units"' in source
    assert (
        'cp -a "$stage_dir/deploy/stripe-fulfillment.service" '
        '"$verify_dir/stripe-fulfillment.service"'
    ) in source
    assert (
        'cp -a "$stage_dir/deploy/iwanttoken-outreach.service" '
        '"$verify_dir/iwanttoken-outreach.service"'
    ) in source
    assert 'sed -i "s|$live_dir|$release_dir|g" "$verify_unit"' in source

    pre_verify = source.index(
        'systemd-analyze verify \\\n'
        '  "$verify_dir/stripe-fulfillment.service"'
    )
    nginx_check = source.index("nginx -t", pre_verify)
    atomic_switch = source.index("systemctl stop stripe-fulfillment.service", pre_verify)
    assert source.index('s|$live_dir|$release_dir|g') < pre_verify
    assert pre_verify < nginx_check < atomic_switch

    assert (
        'install -m 0644 "$stage_dir/deploy/stripe-fulfillment.service" '
        '"$portal_unit_new"'
    ) in source
    assert (
        'install -m 0644 "$verify_dir/stripe-fulfillment.service" '
        '"$portal_unit_new"'
    ) not in source


def test_post_swap_systemd_verify_uses_final_units_before_restart_and_health():
    source = _script()

    post_verify_text = (
        "systemd-analyze verify \\\n"
        "  /etc/systemd/system/stripe-fulfillment.service \\\n"
        "  /etc/systemd/system/iwanttoken-outreach.service \\\n"
        "  /etc/systemd/system/iwanttoken-outreach.timer"
    )
    assert source.count("systemd-analyze verify") == 2
    post_verify = source.index(post_verify_text)
    daemon_reload = source.rindex("systemctl daemon-reload", 0, post_verify)
    final_unit_install = source.index(
        "mv \"$portal_unit_new\" /etc/systemd/system/stripe-fulfillment.service"
    )
    restart = source.index("systemctl restart stripe-fulfillment.service", post_verify)
    readiness = source.index("\nwait_for_portal_readiness\n", restart)

    assert final_unit_install < daemon_reload < post_verify < restart < readiness
    assert source.index("swapped=1") < final_unit_install


def test_portal_readiness_uses_a_bounded_condition_loop_after_restart():
    source = _script()

    function_start = source.index("wait_for_portal_readiness()")
    function_end = source.index("\n}\n", function_start) + 3
    readiness = source[function_start:function_end]

    assert "max_attempts=30" in readiness
    assert 'while [ "$attempt" -le "$max_attempts" ]' in readiness
    assert (
        "curl --fail --silent --show-error --connect-timeout 2 --max-time 5 "
        "http://127.0.0.1:8787/health"
    ) in readiness
    assert "--retry" not in readiness
    assert 'attempt=$((attempt + 1))' in readiness
    assert 'sleep "$delay_seconds"' in readiness

    restart = source.rindex("systemctl restart stripe-fulfillment.service")
    wait_call = source.index("wait_for_portal_readiness", restart)
    success_commit = source.index("swapped=0", wait_call)
    assert restart < wait_call < success_commit


def test_readiness_failure_and_timeout_emit_status_and_journal_diagnostics():
    source = _script()

    assert "emit_portal_diagnostics()" in source
    assert "systemctl status --no-pager --full stripe-fulfillment.service" in source
    assert (
        "journalctl --unit stripe-fulfillment.service "
        "--lines 100 --no-pager"
    ) in source

    function_start = source.index("wait_for_portal_readiness()")
    function_end = source.index("\n}\n", function_start) + 3
    readiness = source[function_start:function_end]
    state_check = readiness.index(
        'service_state="$(systemctl is-active stripe-fulfillment.service || true)"'
    )
    terminal_case = readiness.index("failed|inactive)", state_check)
    immediate_diagnostics = readiness.index("emit_portal_diagnostics", terminal_case)
    sleep = readiness.index('sleep "$delay_seconds"', immediate_diagnostics)
    timeout = readiness.index("Timed out waiting for portal readiness", sleep)
    timeout_diagnostics = readiness.index("emit_portal_diagnostics", timeout)

    assert state_check < terminal_case < immediate_diagnostics < sleep
    assert sleep < timeout < timeout_diagnostics


def test_portal_service_uses_venv_unprivileged_user_and_hardening():
    source = _service()

    assert "User=admin" in source
    assert "Group=admin" in source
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


def test_worker_service_uses_the_same_default_identity_and_existing_paths():
    source = _worker_service()

    assert "User=admin" in source
    assert "Group=admin" in source
    assert "User=ubuntu" not in source
    assert "WorkingDirectory=/home/ubuntu/stripe-fulfillment" in source
    assert "EnvironmentFile=/home/ubuntu/stripe-fulfillment/env" in source
    assert (
        "ExecStart=/home/ubuntu/stripe-fulfillment/.venv/bin/python "
        "/home/ubuntu/stripe-fulfillment/outreach_worker.py --mode production --once"
    ) in source
