#!/usr/bin/env bash
# Deploy verified source, preserving runtime state. Optional explicit model switch.
set -euo pipefail
HOST="${DEPLOY_HOST:-botnastya}"
REMOTE="${DEPLOY_DIR:-/home/almalinux/BotNastya}"
ROOT="$(cd "$(dirname "$0")" && pwd)"
[[ "$REMOTE" =~ ^/[a-zA-Z0-9_./-]+$ ]] || { echo 'Unsupported DEPLOY_DIR'; exit 1; }
cd "$ROOT"
REVISION="$(git rev-parse HEAD)"
MODEL="${DEPLOY_OPENAI_MODEL:-}"
ATTENDANCE_DELAY="${DEPLOY_ATTENDANCE_UNMARKED_AFTER_MIN:-}"
[[ "$ATTENDANCE_DELAY" =~ ^[0-9]*$ ]] || { echo 'Invalid attendance delay'; exit 1; }
[[ "$MODEL" =~ ^[a-zA-Z0-9._-]*$ ]] || { echo 'Unsupported model name'; exit 1; }
FILES=(bot.py attendance_monitor.py teacher_reminders.py runtime_state.py conversation_memory.py dialog_policy.py usage_reporting.py campaigns.py campaign_import.py manage_campaigns.py campaign_gm_intellect.json test_pre_deploy_smoke.py test_reliability.py test_conversation.py test_debt_notifications.py test_incidents.py test_branch_routing.py test_campaigns.py test_incoming_recovery.py test_teacher_reminders.py test_audit_fixes.py test_audit_fixes_2511.py test_pause_filter.py test_audit_fixes_1112.py)
ARCHIVE="$(mktemp "${TMPDIR:-/tmp}/botnastya-release.XXXXXX")"
trap 'rm -f "$ARCHIVE"' EXIT
COPYFILE_DISABLE=1 tar -czf "$ARCHIVE" "${FILES[@]}"
REVISION="$REVISION-$(shasum -a 256 "$ARCHIVE" | cut -c1-12)"
STAGE="$(ssh -o BatchMode=yes -o ConnectTimeout=10 "$HOST" 'mktemp -d /tmp/botnastya-release.XXXXXXXX')"
[[ "$STAGE" =~ ^/tmp/botnastya-release\.[a-zA-Z0-9]+$ ]] || exit 1
scp -o BatchMode=yes -o ConnectTimeout=10 "$ARCHIVE" "$HOST:$STAGE/release.tar.gz"
# SSH joins arguments into a shell command; quote empty optional values so the
# attendance delay cannot shift into the model argument.
ssh -o BatchMode=yes -o ConnectTimeout=10 "$HOST" bash -s -- "$REMOTE" "$STAGE" "$REVISION" "'$MODEL'" "'$ATTENDANCE_DELAY'" <<'REMOTE_SCRIPT'
set -euo pipefail
REMOTE="$1"
STAGE="$2"
REVISION="$3"
MODEL="${4:-}"
ATTENDANCE_DELAY="${5:-}"
PYTHON="$REMOTE/venv/bin/python3"
FILES=(bot.py attendance_monitor.py teacher_reminders.py runtime_state.py conversation_memory.py dialog_policy.py usage_reporting.py campaigns.py campaign_import.py manage_campaigns.py campaign_gm_intellect.json test_pre_deploy_smoke.py test_reliability.py test_conversation.py test_debt_notifications.py test_incidents.py test_branch_routing.py test_campaigns.py test_incoming_recovery.py test_teacher_reminders.py test_audit_fixes.py test_audit_fixes_2511.py test_pause_filter.py test_audit_fixes_1112.py)
cd "$STAGE"
tar -xzf release.tar.gz
PY_FILES=()
for file in "${FILES[@]}"; do
    if [[ "$file" == *.py ]]; then PY_FILES+=("$file"); fi
done
"$PYTHON" -m py_compile "${PY_FILES[@]}"
"$PYTHON" test_pre_deploy_smoke.py > smoke.log 2>&1 || { cat smoke.log; exit 1; }
"$PYTHON" -m unittest -v test_reliability test_conversation test_debt_notifications test_incidents test_branch_routing test_campaigns test_incoming_recovery test_teacher_reminders test_audit_fixes test_audit_fixes_2511 test_pause_filter test_audit_fixes_1112 > reliability.log 2>&1 || { cat reliability.log; exit 1; }
tail -n 2 smoke.log
tail -n 4 reliability.log

BACKUP="$REMOTE/.deploy-backups/$(date -u +%Y%m%dT%H%M%SZ)-${REVISION:0:12}"
mkdir -p "$BACKUP"
if [[ -n "$MODEL" || -n "$ATTENDANCE_DELAY" ]]; then cp -p "$REMOTE/.env" "$BACKUP/.env"; fi
for file in "${FILES[@]}"; do
    if [[ -f "$REMOTE/$file" ]]; then
        cp -p "$REMOTE/$file" "$BACKUP/$file"
    else
        touch "$BACKUP/$file.missing"
    fi
done
rollback() {
    trap - ERR
    echo "Deploy failed; restoring $BACKUP" >&2
    for file in "${FILES[@]}"; do
        if [[ -f "$BACKUP/$file.missing" ]]; then
            rm -f "$REMOTE/$file"
        else
            cp -p "$BACKUP/$file" "$REMOTE/$file"
        fi
    done
    if [[ -n "$MODEL" || -n "$ATTENDANCE_DELAY" ]]; then cp -p "$BACKUP/.env" "$REMOTE/.env"; fi
    sudo -n systemctl restart bot.service
    exit 1
}
trap rollback ERR
for file in "${FILES[@]}"; do
    install -m 644 "$STAGE/$file" "$REMOTE/$file.deploy-new"
    mv "$REMOTE/$file.deploy-new" "$REMOTE/$file"
done
if [[ -n "$MODEL" || -n "$ATTENDANCE_DELAY" ]]; then
    "$PYTHON" - "$REMOTE/.env" "$MODEL" "$ATTENDANCE_DELAY" <<'PY'
import os, re, sys
from pathlib import Path
path = Path(sys.argv[1])
text = path.read_text()
for key, value in (('OPENAI_MODEL', sys.argv[2]), ('ATTENDANCE_UNMARKED_AFTER_MIN', sys.argv[3])):
    if not value:
        continue
    line = key + '=' + value
    pattern = r'^\s*(?:export\s+)?' + key + r'\s*=.*$'
    text = re.sub(pattern, line, text, flags=re.M) if re.search(pattern, text, re.M) else text.rstrip() + '\n' + line + '\n'
tmp = path.with_name('.env.deploy-new')
tmp.write_text(text)
tmp.chmod(path.stat().st_mode)
os.replace(tmp, path)
PY
fi
sudo -n systemctl restart bot.service
healthy=0
# Import and startup hooks can take more than 15 seconds on the production host.
for attempt in $(seq 1 60); do
    if curl --fail --silent --max-time 2 http://127.0.0.1:8000/health | "$PYTHON" -c 'import json,sys; assert json.load(sys.stdin) == {"status": "ok"}' 2>/dev/null; then
        healthy=1
        break
    fi
    sleep 1
done
[[ "$healthy" == 1 ]]
systemctl is-active --quiet bot.service
printf '%s\n' "$REVISION" > "$REMOTE/.deployed-revision"
trap - ERR
echo "Deployed: $REVISION"
echo "Backup: $BACKUP"
echo 'Service: active; /health: ok'
cd "$REMOTE"
sha256sum "${FILES[@]}"
rm -rf "$STAGE"
REMOTE_SCRIPT
