# vps-infra

Версионирование инфраструктурных скриптов и systemd-юнитов VPS (ultravds-3kquo).
Sync-подход: реальные файлы живут в /root и /etc/systemd/system, сюда
собираются копией через `infra_collect.sh` с маскировкой секретов.

## Использование
    ./infra_collect.sh        # собрать свежие копии (маскирует секреты)
    git add -A && git commit  # зафиксировать

## Что НЕ хранится здесь (секреты — подставить вручную при восстановлении)
- token.txt, *key*.txt, proxychains4.conf — берутся отдельно
- PROXY_USER/PROXY_PASS в systemd/dropins/*/noproxychains.conf
- DUCKDNS_TOKEN в cron/crontab.txt

## Структура
- scripts/   — /root/*.sh, *.py (читают секреты из файлов, безопасны)
- systemd/   — *.service (секреты замаскированы)
- systemd/dropins/<svc>/ — drop-in conf
- cron/crontab.txt — дамп crontab (токены замаскированы)
