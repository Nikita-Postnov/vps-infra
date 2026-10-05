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

## Прямой вход в MiniApp (без Tailscale)

У части мобильных операторов адреса `*.ts.net` (Tailscale Funnel) не открываются — MiniApp падает с `ERR_CONNECTION_CLOSED`.
Для таких пользователей есть прямой вход на сервер: `https://45-15-252-19.sslip.io/miniapp`
(Let's Encrypt, автопродление certbot; nginx `sites-available/miniapp-direct`, только MiniApp и `/api/`).

- `python3 /root/setup_direct.py --check` — проверки, ничего не меняет
- `python3 /root/setup_direct.py` — настроить и переключить кнопку меню всем, кроме владельца (новых пользователей — тоже, повторный запуск безопасен)
- `--all` — и владельцу; `--undo` — вернуть кнопки как в BotFather и убрать сайт nginx

