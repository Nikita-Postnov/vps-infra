#!/usr/bin/env bash
# НП: Согласованное развёртывание NPCore с проверкой состояния и откатом.
set -Eeuo pipefail
unset LD_PRELOAD LD_LIBRARY_PATH
umask 077

D=/root/dashboard
B=/root/telegram_bot
SAFE=/root/vps-infra/scripts/safe-deploy.sh
MARK=/var/lib/npcore/deployments
D0=a7ff245c06a6ded3c862b7c1320762fe7e44f316
D1=3d06756edeca53c49ff6628337b4959a52bf5c50
B0=c20ef61c3e1f9642111c6e0c4b6908b7e0319bd6
B1=95c3f2755340ac737fda1553712135c06abf8e44

[[ $(id -u) == 0 ]] || { echo 'ОШИБКА: нужен root'; exit 1; }
exec 9>/run/lock/npcore-dashboard-deploy.lock
flock -n 9 || { echo 'ОШИБКА: развёртывание уже выполняется'; exit 1; }

health() {
    local service=$1 url=$2
    systemctl is-active --quiet "$service" &&
    [[ $(curl --noproxy '*' -sS -m 5 -o /dev/null -w '%{http_code}' "$url" 2>/dev/null || true) == 200 ]]
}
head_is() { [[ $(git -C "$1" rev-parse HEAD) == "$2" ]]; }
recorded() { [[ -f "$MARK/$1.sha" ]] && [[ $(cat "$MARK/$1.sha") == "$2" ]]; }
rollback_one() {
    local repo=$1 service=$2 old=$3 new=$4 url=$5 head
    head=$(git -C "$repo" rev-parse HEAD) || return 1
    if [[ $head == "$new" ]]; then
        git -C "$repo" reset --hard "$old" || return 1
        systemctl restart "$service" || return 1
    elif [[ $head != "$old" ]]; then
        echo "КРИТИЧНО: неизвестный коммит $repo; откат запрещён" >&2
        return 1
    fi
    if health "$service" "$url"; then
        if [[ -f "$MARK/$service.sha" ]]; then
            local tmp
            tmp=$(mktemp "$MARK/.$service.restore.XXXXXX") || return 1
            printf '%s\n' "$old" > "$tmp"
            mv -f "$tmp" "$MARK/$service.sha"
        fi
        echo "ОТКАТ ПОДТВЕРЖДЁН: $service"
    else
        echo "КРИТИЧНО: $service не прошёл health-check после отката" >&2
        return 1
    fi
}
started=0
on_exit() {
    local rc=$?
    trap - EXIT ERR
    if (( rc != 0 && started == 1 )); then
        set +e
        echo '=== ОШИБКА: восстановление прежних версий ===' >&2
        rollback_one "$D" dashboard "$D0" "$D1" 'http://127.0.0.1:8081/api/health'
        local dash_rc=$?
        rollback_one "$B" united_bot "$B0" "$B1" 'http://127.0.0.1:9102/healthz'
        local bot_rc=$?
        if (( dash_rc != 0 || bot_rc != 0 )); then
            echo 'КРИТИЧНО: один из компонентов требует ручного восстановления' >&2
        fi
    fi
    exit "$rc"
}
trap on_exit EXIT

echo '=== ПРОВЕРКА ИСХОДНОГО СОСТОЯНИЯ ==='
for repo in "$D" "$B"; do
    [[ $(git -C "$repo" branch --show-current) == master ]]
    git -C "$repo" diff --quiet
    git -C "$repo" diff --cached --quiet
done
[[ -f "$SAFE" ]] && [[ -f "$B/Data/reminders.db" ]]
[[ $(git hash-object "$SAFE") == ae4fc58912497f044ebe2fc989e2c05b28a4ac0a ]] || {
    echo "ОШИБКА: установлен другой safe-deploy.sh, запуск запрещён" >&2
    exit 1
}
systemctl is-active --quiet cron
health dashboard 'http://127.0.0.1:8081/api/health'
health united_bot 'http://127.0.0.1:9102/healthz'
if head_is "$D" "$D1" && head_is "$B" "$B1" &&
   recorded dashboard "$D1" && recorded united_bot "$B1"; then
    echo 'УЖЕ УСТАНОВЛЕНО: обе версии актуальны'
    exit 0
fi
head_is "$D" "$D0" && head_is "$B" "$B0" || {
    echo 'ОШИБКА: неожиданная версия, ничего не изменено' >&2; exit 1;
}
for entry in "dashboard:$D0" "united_bot:$B0"; do
    service=${entry%%:*}
    old=${entry#*:}
    if [[ -f "$MARK/$service.sha" ]] && ! recorded "$service" "$old"; then
        echo "ОШИБКА: маркер $service отличается от HEAD" >&2
        exit 1
    fi
done
echo '=== ПРОВЕРКА ЦЕЛЕВЫХ КОММИТОВ ==='
git -C "$D" fetch origin master
git -C "$B" fetch origin master
[[ $(git -C "$D" rev-parse origin/master) == "$D1" ]]
[[ $(git -C "$B" rev-parse origin/master) == "$B1" ]]
git -C "$D" merge-base --is-ancestor "$D0" "$D1"
git -C "$B" merge-base --is-ancestor "$B0" "$B1"
crontab -l | grep -Fq '/root/dashboard/archive_backup_scheduler.py'

started=1
echo '=== ОБНОВЛЕНИЕ TELEGRAM-БОТА ==='
git -C "$B" merge --ff-only "$B1"
bash "$SAFE" united_bot "$B0"
health united_bot 'http://127.0.0.1:9102/healthz'
recorded united_bot "$B1"
echo '=== ОБНОВЛЕНИЕ DASHBOARD ==='
git -C "$D" merge --ff-only "$D1"
bash "$SAFE" dashboard "$D0"
health dashboard 'http://127.0.0.1:8081/api/health'
recorded dashboard "$D1"
systemctl is-active --quiet cron
crontab -l | grep -Fq '/root/dashboard/archive_backup_scheduler.py'
checkpoint=$(mktemp "$MARK/.dashboard-before-pair-20261109.XXXXXX")
printf '%s\\n' "$D0" > "$checkpoint"
mv -f "$checkpoint" "$MARK/dashboard-before-pair-20261109.sha"
started=0
echo '=== УСПЕХ: ОБА СЕРВИСА ОБНОВЛЕНЫ, CRON СОХРАНЁН ==='
