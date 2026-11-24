#!/usr/bin/env bash
# Preserve live AI Ops provider diagnostics without modifying running services.
# Run only from a pinned, verified Git commit.
set -Eeuo pipefail
unset LD_PRELOAD LD_LIBRARY_PATH PYTHONPATH
umask 077
cd /

repo=/root/vps-infra
base=2ac44930bd10f393b5fe411670b1d0dae6c083b0
source_branch=fix/retire-adguard-browsec-config-20261124
new_branch=sync/aiops-browsec-live-openrouter-20261124

exec 9>/run/lock/npcore-aiops-source-sync.lock
flock -n 9

echo "=== PRECHECK ==="
test "$(git -C "$repo" branch --show-current)" = master
test -z "$(git -C "$repo" status --porcelain)"
test "$(git -C "$repo" rev-parse HEAD)" = "$base"
test -z "$(git -C "$repo" ls-remote --heads origin "refs/heads/$new_branch")"
for f in ai_ops.py network_checks.py; do
  test -f "/root/ai_ops/$f"
done
for svc in dashboard united_bot tg_userbot npcore-browsec-stable npcore-browsec-proxy; do
  systemctl is-active --quiet "$svc"
done
! systemctl is-active --quiet adguardvpn.service

target=$(git -C "$repo" rev-parse "origin/$source_branch")
test "$(git -C "$repo" cat-file -t "$target")" = commit
git -C "$repo" merge-base --is-ancestor "$base" "$target"

work=$(mktemp -d /var/tmp/npcore-aiops-sync-reviewed.XXXXXXXX)
cleanup() {
  git -C "$repo" worktree remove --force "$work" 2>/dev/null || true
  rmdir "$work" 2>/dev/null || true
}
trap cleanup EXIT

echo "=== PREPARE ISOLATED CANDIDATE ==="
git -C "$repo" worktree add --detach "$work" "$target"
cp /root/ai_ops/ai_ops.py "$work/ai_ops/ai_ops.py"
cp /root/ai_ops/network_checks.py "$work/ai_ops/network_checks.py"

python3 - "$work" <<'PY'
import ast
import sys
from pathlib import Path

root = Path(sys.argv[1])
path = root / "ai_ops/ai_ops.py"
source = path.read_text(encoding="utf-8")
lines = source.splitlines(keepends=True)
tree = ast.parse(source)
functions = {
    node.name: node
    for node in tree.body
    if isinstance(node, ast.FunctionDef)
}

for name in ("first_aid", "act_restart", "act_vpn_repick", "_provider_snapshot"):
    if name not in functions:
        raise RuntimeError(f"Required live function missing: {name}")

first_aid = functions["first_aid"]
restart = functions["act_restart"]
repick = functions["act_vpn_repick"]

def direct_call(node, name):
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
        and node.value.func.id == name
    )

def adguard_call(node):
    return (
        direct_call(node, "act_restart")
        and len(node.value.args) >= 1
        and isinstance(node.value.args[0], ast.Constant)
        and node.value.args[0].value == "adguardvpn"
    )

adguard_blocks, repick_blocks = [], []
for statement in first_aid.body:
    if not isinstance(statement, ast.If):
        continue
    if (
        len(statement.body) == 2
        and adguard_call(statement.body[0])
        and isinstance(statement.body[1], ast.Return)
        and not statement.orelse
    ):
        adguard_blocks.append(statement)
    if (
        len(statement.body) == 1
        and direct_call(statement.body[0], "act_vpn_repick")
        and not statement.orelse
    ):
        repick_blocks.append(statement)

if len(adguard_blocks) != 1 or len(repick_blocks) != 1:
    raise RuntimeError(
        "Unexpected live AdGuard recovery structure: "
        f"first_aid={len(adguard_blocks)}, repick={len(repick_blocks)}"
    )

if lines[restart.lineno - 1].strip() != "def act_restart(svc, state, actions):":
    raise RuntimeError("Unexpected act_restart signature")
if lines[repick.lineno - 1].strip() != "def act_vpn_repick(state, actions):":
    raise RuntimeError("Unexpected act_vpn_repick signature")

edits = []
for block, label in (
    (adguard_blocks[0], "AdGuard recovery removed"),
    (repick_blocks[0], "AdGuard repick removed"),
):
    edits.append((
        block.lineno - 1, block.end_lineno,
        [" " * block.col_offset
         + f"# {label}; Browsec recovery is manual.\n"],
    ))

edits.append((
    repick.lineno - 1, repick.end_lineno,
    [
        "def act_vpn_repick(state, actions):\n",
        "    return 'отказ: старый AdGuard reconnect отключён; используется Browsec'\n",
    ],
))
edits.append((
    restart.lineno, restart.lineno,
    [
        "    if svc == 'adguardvpn':\n",
        "        return 'запрещено: AdGuard VPN выведен из эксплуатации'\n",
    ],
))

for start, end, replacement in sorted(edits, key=lambda edit: edit[0], reverse=True):
    lines[start:end] = replacement

updated = "".join(lines)
ast.parse(updated, filename=str(path))
path.write_text(updated, encoding="utf-8")
print("LIVE_PROVIDER_DIAGNOSTICS=PRESERVED")
print("ADGUARD_FIRST_AID=REMOVED")
print("ADGUARD_RESTART=FORBIDDEN")
print("ADGUARD_REPICK=DISABLED")
PY

echo "=== SECURITY AND ROUTING VALIDATION ==="
python3 - "$work" <<'PY'
import ast
import json
import re
import sys
from pathlib import Path

root = Path(sys.argv[1])
ops_path = root / "ai_ops/ai_ops.py"
net_path = root / "ai_ops/network_checks.py"
ops = ops_path.read_text(encoding="utf-8")
net = net_path.read_text(encoding="utf-8")
cfg = json.loads((root / "ai_ops/config.json").read_text(encoding="utf-8"))

tree = ast.parse(ops)
ast.parse(net)
funcs = {
    n.name: n for n in tree.body
    if isinstance(n, ast.FunctionDef)
}
assert "_provider_snapshot" in funcs
assert cfg["socks"] == "127.0.0.1:1086"
assert "npcore-browsec-proxy" in cfg["services"]
assert "adguardvpn" not in cfg["services"]
assert "adguardvpn" not in cfg["restartable"]
assert "npcore-browsec-proxy" not in cfg["restartable"]
assert "fallback='127.0.0.1:1086'" in net
assert len(funcs["act_vpn_repick"].body) == 1
assert isinstance(funcs["act_vpn_repick"].body[0], ast.Return)
assert isinstance(funcs["act_restart"].body[0], ast.If)
assert isinstance(funcs["act_restart"].body[0].body[0], ast.Return)

for node in ast.walk(funcs["first_aid"]):
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
        continue
    assert node.func.id != "act_vpn_repick"
    if node.func.id == "act_restart" and node.args:
        first = node.args[0]
        assert not (
            isinstance(first, ast.Constant)
            and first.value == "adguardvpn"
        )

patterns = [
    rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
    rb"gsk_[A-Za-z0-9]{20,}",
    rb"sk-or-v1-[A-Za-z0-9]{20,}",
    rb"ghp_[A-Za-z0-9]{20,}",
    rb"github_pat_[A-Za-z0-9_]{20,}",
    rb"[0-9]{7,12}:[A-Za-z0-9_-]{35,}",
]
for path in (ops_path, net_path):
    for pattern in patterns:
        if re.search(pattern, path.read_bytes()):
            raise RuntimeError("Possible embedded secret: " + path.name)
print("BROWSEC_CONFIGURATION=PASSED")
print("ADGUARD_RECOVERY=BLOCKED")
print("BASIC_SECRET_SCAN=PASSED")
PY

echo "=== FULL ISOLATED REGRESSION SUITE ==="
(
  cd "$work"
  python3 -m py_compile \
    ai_ops/ai_ops.py \
    ai_ops/network_checks.py \
    ai_ops/backup_verify.py
  python3 -m pytest -q \
    tests/test_browsec_migration.py \
    tests/test_network_checks.py \
    tests/test_aiops_incidents.py \
    tests/test_aiops_recovery.py \
    tests/test_aiops_openrouter_fallback.py
)

echo "=== CHECK PATCH SCOPE ==="
actual=$(git -C "$work" diff --name-only)
expected=$(printf '%s\n' ai_ops/ai_ops.py ai_ops/network_checks.py)
test "$actual" = "$expected"
git -C "$work" diff --check
git -C "$work" diff --stat

echo "=== COMMIT AND PUSH NEW BRANCH ==="
git -C "$work" add -- ai_ops/ai_ops.py ai_ops/network_checks.py
git -C "$work" commit -m \
  "sync(aiops): preserve live provider diagnostics and retire AdGuard recovery"
candidate=$(git -C "$work" rev-parse HEAD)
git -C "$work" push origin "HEAD:refs/heads/$new_branch"

echo "=== VERIFY LIVE SERVICES UNCHANGED ==="
for svc in dashboard united_bot tg_userbot npcore-browsec-stable npcore-browsec-proxy; do
  systemctl is-active --quiet "$svc"
  echo "$svc=ACTIVE"
done
! systemctl is-active --quiet adguardvpn.service

echo "ADGUARD=INACTIVE"
echo "CANDIDATE_COMMIT=$candidate"
echo "REMOTE_BRANCH=$new_branch"
echo "AIOPS_SOURCE_SYNC=SUCCESS"
