[CmdletBinding()]
param(
    [string]$RemoteHost,
    [string]$RemoteUser = "root",
    [string]$SshKeyPath,
    [string]$AppUser = "admin",
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$timestamp = Get-Date -Format "yyyyMMdd-HHmmss"
$workRoot = Join-Path ([System.IO.Path]::GetTempPath()) "iwanttoken-outreach-$timestamp"
$archivePath = Join-Path $workRoot "iwanttoken-outreach-$timestamp.tar"

if ($AppUser -notmatch "^[a-z_][a-z0-9_-]*[$]?$") {
    throw "AppUser is not a valid Linux account name."
}

function Invoke-Checked {
    param(
        [Parameter(Mandatory)]
        [string]$FilePath,
        [Parameter(Mandatory)]
        [string[]]$Arguments
    )

    & $FilePath @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$FilePath failed with exit code $LASTEXITCODE"
    }
}

function Assert-TrackedGitStateClean {
    & git diff --quiet --
    if ($LASTEXITCODE -ne 0) {
        throw "Deployment refused: tracked changes are present in the working tree."
    }

    & git diff --cached --quiet --
    if ($LASTEXITCODE -ne 0) {
        throw "Deployment refused: tracked changes are present in the index."
    }
}

function Assert-PinnedRequirements {
    $requirements = Join-Path $repoRoot "portal/requirements.txt"
    $invalid = Get-Content $requirements |
        Where-Object { $_.Trim() -and -not $_.Trim().StartsWith("#") } |
        Where-Object { $_ -notmatch "^[A-Za-z0-9_.-]+==[A-Za-z0-9_.+!-]+(?:\s*;.*)?$" }

    if ($invalid) {
        throw "portal/requirements.txt contains dependencies without exact version pins."
    }
}

function Assert-ArchiveContainsRequiredFiles {
    param(
        [Parameter(Mandatory)]
        [string[]]$Entries
    )

    $requiredEntries = @(
        "portal/fulfill.py",
        "portal/outreach_worker.py",
        "portal/requirements.txt",
        "site/index.html",
        "outreach-admin/index.html",
        "assets/outreach/iwanttoken-b2b-poster-concept.png",
        "deploy/stripe-fulfillment.service",
        "deploy/iwanttoken-outreach.service",
        "deploy/iwanttoken-outreach.timer"
    )
    foreach ($required in $requiredEntries) {
        if ($Entries -notcontains $required) {
            throw "Deployment archive is incomplete: missing $required"
        }
    }
}

function Invoke-LocalVerification {
    New-Item -ItemType Directory -Path $workRoot -Force | Out-Null
    Push-Location $repoRoot
    try {
        # Equivalent command: python -m pytest portal/tests -v
        Invoke-Checked "python" @("-m", "pytest", "portal/tests", "-v")

        # Equivalent command: python -m unittest tests.test_b2b_trial_ui tests.test_outreach_admin_ui test_customer_cost_labels -v
        Invoke-Checked "python" @(
            "-m", "unittest",
            "tests.test_b2b_trial_ui",
            "tests.test_outreach_admin_ui",
            "test_customer_cost_labels",
            "-v"
        )

        $javascriptCheck = @'
const fs = require("fs");
for (const file of ["site/index.html", "outreach-admin/index.html"]) {
  const html = fs.readFileSync(file, "utf8");
  const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)]
    .map((match) => match[1])
    .join("\n");
  new Function(scripts);
}
console.log("JavaScript syntax OK");
'@
        $javascriptCheckPath = Join-Path $workRoot "check-inline-javascript.cjs"
        [System.IO.File]::WriteAllText(
            $javascriptCheckPath,
            $javascriptCheck,
            [System.Text.UTF8Encoding]::new($false)
        )
        Invoke-Checked "node" @($javascriptCheckPath)

        $pythonFiles = Get-ChildItem (Join-Path $repoRoot "portal") -Filter "*.py" |
            ForEach-Object { $_.FullName }
        Invoke-Checked "python" (@("-m", "py_compile") + $pythonFiles)
        Assert-PinnedRequirements
    }
    finally {
        Pop-Location
    }
}

function New-DeploymentArchive {
    New-Item -ItemType Directory -Path $workRoot -Force | Out-Null
    Push-Location $repoRoot
    try {
        # git archive only packages committed files from the approved application paths.
        Invoke-Checked "git" @(
            "archive",
            "--format=tar",
            "--output=$archivePath",
            "HEAD",
            "--",
            "portal",
            "site",
            "outreach-admin",
            "assets/outreach/iwanttoken-b2b-poster-concept.png",
            "deploy"
        )
    }
    finally {
        Pop-Location
    }

    $archiveEntries = & tar -tf $archivePath
    if ($LASTEXITCODE -ne 0) {
        throw "Unable to inspect the deployment archive."
    }
    Assert-ArchiveContainsRequiredFiles -Entries $archiveEntries

    $forbiddenPatterns = @(
        "(^|/)env$",
        "\.sqlite(?:3)?(?:-|$)",
        "token.*cache|cache.*token",
        "\.log(?:\.|$)",
        "(^|/)postgres(?:ql)?(/|$)",
        "(^|/)pgdata(/|$)"
    )
    foreach ($entry in $archiveEntries) {
        foreach ($pattern in $forbiddenPatterns) {
            if ($entry -match $pattern) {
                throw "Deployment archive contains forbidden runtime data: $entry"
            }
        }
    }

    return $archivePath
}

if (-not $DryRun) {
    Assert-TrackedGitStateClean
}

Invoke-LocalVerification
$package = New-DeploymentArchive
$packageHash = (Get-FileHash -Algorithm SHA256 $package).Hash.ToLowerInvariant()
Write-Host "Package verified: $package"
Write-Host "SHA256: $packageHash"

if ($DryRun) {
    $trackedChanges = (& git -C $repoRoot status --short --untracked-files=no)
    if ($trackedChanges) {
        Write-Warning "Dry-run used committed HEAD while tracked changes exist; a real deployment would refuse them."
    }
    Write-Host "Dry-run complete. No SSH or remote mutation was performed."
    return
}

if (-not $RemoteHost) {
    throw "RemoteHost is required for a real deployment."
}
if (-not $RemoteUser) {
    throw "RemoteUser is required for a real deployment."
}
if ($SshKeyPath -and -not (Test-Path -LiteralPath $SshKeyPath -PathType Leaf)) {
    throw "SshKeyPath does not point to a readable file."
}

$sshArgs = @("-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new")
$scpArgs = @("-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new")
if ($SshKeyPath) {
    $resolvedKey = (Resolve-Path -LiteralPath $SshKeyPath).Path
    $sshArgs += @("-i", $resolvedKey)
    $scpArgs += @("-i", $resolvedKey)
}

$remoteTarget = "$RemoteUser@$RemoteHost"
$remoteArchive = "/tmp/iwanttoken-outreach-$timestamp.tar"
$identityCheck = "getent passwd '$AppUser' >/dev/null && getent group '$AppUser' >/dev/null"
& ssh @sshArgs $remoteTarget $identityCheck
if ($LASTEXITCODE -ne 0) {
    throw "Remote application user or matching group does not exist: $AppUser"
}

& scp @scpArgs $package "${remoteTarget}:$remoteArchive"
if ($LASTEXITCODE -ne 0) {
    throw "Upload failed."
}

$remoteScript = @'
set -Eeuo pipefail

timestamp="$1"
archive="$2"
app_user="$3"
app_group="$app_user"
live_dir="/home/ubuntu/stripe-fulfillment"
release_dir="/home/ubuntu/stripe-fulfillment.release-$timestamp"
previous_dir="/home/ubuntu/stripe-fulfillment.previous-$timestamp"
stage_dir="/home/ubuntu/.iwanttoken-deploy-$timestamp"
verify_dir="$stage_dir/verify-units"
backup_dir="/home/ubuntu/backups/outreach-$timestamp"
site_new="/home/ubuntu/iwanttoken-site/index.html.new-$timestamp"
admin_new="/home/ubuntu/iwanttoken-outreach-admin/index.html.new-$timestamp"
portal_unit_new="/etc/systemd/system/stripe-fulfillment.service.new-$timestamp"
outreach_unit_new="/etc/systemd/system/iwanttoken-outreach.service.new-$timestamp"
outreach_timer_new="/etc/systemd/system/iwanttoken-outreach.timer.new-$timestamp"
swapped=0

getent passwd "$app_user" >/dev/null
getent group "$app_group" >/dev/null

cleanup() {
  rm -f "$archive"
  rm -rf "$stage_dir"
}

emit_portal_diagnostics() {
  systemctl status --no-pager --full stripe-fulfillment.service >&2 || true
  journalctl --unit stripe-fulfillment.service --lines 100 --no-pager >&2 || true
}

wait_for_portal_readiness() {
  max_attempts=30
  delay_seconds=2
  attempt=1

  while [ "$attempt" -le "$max_attempts" ]; do
    if curl --fail --silent --show-error --connect-timeout 2 --max-time 5 http://127.0.0.1:8787/health \
      >/dev/null 2>&1
    then
      return 0
    fi

    service_state="$(systemctl is-active stripe-fulfillment.service || true)"
    case "$service_state" in
      failed|inactive)
        printf 'Portal entered terminal state %s before becoming ready.\n' "$service_state" >&2
        emit_portal_diagnostics
        return 1
        ;;
    esac

    if [ "$attempt" -lt "$max_attempts" ]; then
      sleep "$delay_seconds"
    fi
    attempt=$((attempt + 1))
  done

  printf 'Timed out waiting for portal readiness after %s attempts.\n' "$max_attempts" >&2
  emit_portal_diagnostics
  return 1
}

rollback() {
  status=$?
  set +e
  if [ "$swapped" -eq 1 ]; then
    systemctl stop stripe-fulfillment.service
    failed_dir="${live_dir}.failed-$timestamp"
    [ -e "$live_dir" ] && mv "$live_dir" "$failed_dir"
    [ -e "$previous_dir" ] && mv "$previous_dir" "$live_dir"
    [ -f "$backup_dir/site-index.html" ] &&
      cp -a "$backup_dir/site-index.html" /home/ubuntu/iwanttoken-site/index.html
    [ -f "$backup_dir/outreach-admin-index.html" ] &&
      cp -a "$backup_dir/outreach-admin-index.html" /home/ubuntu/iwanttoken-outreach-admin/index.html
    rm -f \
      /etc/systemd/system/stripe-fulfillment.service \
      /etc/systemd/system/iwanttoken-outreach.service \
      /etc/systemd/system/iwanttoken-outreach.timer
    for unit_name in \
      stripe-fulfillment.service \
      iwanttoken-outreach.service \
      iwanttoken-outreach.timer
    do
      [ -f "$backup_dir/$unit_name" ] &&
        cp -a "$backup_dir/$unit_name" "/etc/systemd/system/$unit_name"
    done
    systemctl daemon-reload
    systemctl restart stripe-fulfillment.service
  fi
  cleanup
  exit "$status"
}
trap rollback ERR

install -d -m 0700 -o root -g root "$backup_dir"
if [ -d "$live_dir" ]; then
  tar -czf "$backup_dir/stripe-fulfillment.tar.gz" \
    -C /home/ubuntu stripe-fulfillment
fi
[ -f /home/ubuntu/iwanttoken-site/index.html ] &&
  cp -a /home/ubuntu/iwanttoken-site/index.html "$backup_dir/site-index.html"
[ -f /home/ubuntu/iwanttoken-outreach-admin/index.html ] &&
  cp -a /home/ubuntu/iwanttoken-outreach-admin/index.html "$backup_dir/outreach-admin-index.html"
[ -f /etc/nginx/sites-available/iwanttoken ] &&
  cp -a /etc/nginx/sites-available/iwanttoken "$backup_dir/nginx-iwanttoken"
for unit in \
  /etc/systemd/system/stripe-fulfillment.service \
  /etc/systemd/system/iwanttoken-outreach.service \
  /etc/systemd/system/iwanttoken-outreach.timer
do
  [ -f "$unit" ] && cp -a "$unit" "$backup_dir/"
done

rm -rf "$stage_dir" "$release_dir"
install -d -m 0750 -o "$app_user" -g "$app_group" "$stage_dir" "$release_dir"
tar -xf "$archive" -C "$stage_dir"
cp -a "$stage_dir/portal/." "$release_dir/"
install -d -m 0755 -o "$app_user" -g "$app_group" "$release_dir/assets"
install -m 0644 -o "$app_user" -g "$app_group" \
  "$stage_dir/assets/outreach/iwanttoken-b2b-poster-concept.png" \
  "$release_dir/assets/iwanttoken-b2b-poster.png"
chown -R "${app_user}:${app_group}" "$release_dir"

runuser -u "$app_user" -- python3 -m venv "$release_dir/.venv"
"$release_dir/.venv/bin/pip" install --disable-pip-version-check --requirement "$release_dir/requirements.txt"
"$release_dir/.venv/bin/python" -m py_compile "$release_dir"/*.py
[ -f "$live_dir/env" ] && cp -a "$live_dir/env" "$release_dir/env"

install -m 0644 -o "$app_user" -g "$app_group" "$stage_dir/site/index.html" "$site_new"
install -d -m 0755 -o "$app_user" -g "$app_group" /home/ubuntu/iwanttoken-outreach-admin
install -m 0644 -o "$app_user" -g "$app_group" "$stage_dir/outreach-admin/index.html" "$admin_new"
for service_unit in \
  "$stage_dir/deploy/stripe-fulfillment.service" \
  "$stage_dir/deploy/iwanttoken-outreach.service"
do
  sed -i -E "s/^User=.*/User=$app_user/" "$service_unit"
  sed -i -E "s/^Group=.*/Group=$app_group/" "$service_unit"
done
install -d -m 0750 -o "$app_user" -g "$app_group" "$verify_dir"
cp -a "$stage_dir/deploy/stripe-fulfillment.service" "$verify_dir/stripe-fulfillment.service"
cp -a "$stage_dir/deploy/iwanttoken-outreach.service" "$verify_dir/iwanttoken-outreach.service"
cp -a "$stage_dir/deploy/iwanttoken-outreach.timer" "$verify_dir/iwanttoken-outreach.timer"
for verify_unit in \
  "$verify_dir/stripe-fulfillment.service" \
  "$verify_dir/iwanttoken-outreach.service"
do
  sed -i "s|$live_dir|$release_dir|g" "$verify_unit"
done
install -m 0644 "$stage_dir/deploy/stripe-fulfillment.service" "$portal_unit_new"
install -m 0644 "$stage_dir/deploy/iwanttoken-outreach.service" "$outreach_unit_new"
install -m 0644 "$stage_dir/deploy/iwanttoken-outreach.timer" "$outreach_timer_new"

systemd-analyze verify \
  "$verify_dir/stripe-fulfillment.service" \
  "$verify_dir/iwanttoken-outreach.service" \
  "$verify_dir/iwanttoken-outreach.timer"
nginx -t

systemctl stop stripe-fulfillment.service
if [ -d "$live_dir" ]; then
  for runtime_item in \
    "$live_dir"/env \
    "$live_dir"/*.sqlite \
    "$live_dir"/*.sqlite3 \
    "$live_dir"/*.sqlite-* \
    "$live_dir"/*.sqlite3-* \
    "$live_dir"/*token*cache* \
    "$live_dir"/*.log \
    "$live_dir"/logs
  do
    [ -e "$runtime_item" ] && cp -a "$runtime_item" "$release_dir/"
  done
  mv "$live_dir" "$previous_dir"
fi
mv "$release_dir" "$live_dir"
swapped=1

mv "$site_new" /home/ubuntu/iwanttoken-site/index.html
mv "$admin_new" /home/ubuntu/iwanttoken-outreach-admin/index.html
mv "$portal_unit_new" /etc/systemd/system/stripe-fulfillment.service
mv "$outreach_unit_new" /etc/systemd/system/iwanttoken-outreach.service
mv "$outreach_timer_new" /etc/systemd/system/iwanttoken-outreach.timer
chown -R "${app_user}:${app_group}" "$live_dir"

systemctl daemon-reload
systemctl disable --now iwanttoken-outreach.timer
systemd-analyze verify \
  /etc/systemd/system/stripe-fulfillment.service \
  /etc/systemd/system/iwanttoken-outreach.service \
  /etc/systemd/system/iwanttoken-outreach.timer
systemctl restart stripe-fulfillment.service
test "$(systemctl is-enabled iwanttoken-outreach.timer 2>/dev/null || true)" != "enabled"
wait_for_portal_readiness

swapped=0
cleanup
trap - ERR
printf 'Deployment %s completed; outreach timer remains disabled.\n' "$timestamp"
'@

$remoteScript | & ssh @sshArgs $remoteTarget "bash -s -- '$timestamp' '$remoteArchive' '$AppUser'"
if ($LASTEXITCODE -ne 0) {
    throw "Remote deployment failed."
}
