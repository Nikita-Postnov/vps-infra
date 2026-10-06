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

## Переезд на другой VPS

Два скрипта: `scripts/migrate_export.py` (на старом сервере) и `scripts/migrate_bootstrap.py` (на новом),
рабочие копии — `/root/migrate_export.py` и `/root/migrate_bootstrap.py`.

Архив — один файл `/root/migrate_<дата>.tar.gz.gpg`, зашифрован паролем (gpg, AES-256). Внутри — код и данные ботов,
dashboard, userbot с сессией, AI-Ops, NP Runner, vps-infra, секреты из `/root`, `.ssh`, `.gnupg`, **настоящие**
(не замаскированные) юниты systemd и crontab, nginx, proxychains, Prometheus/Grafana, adguardvpn-cli и `manifest.json`
(версии, пакеты apt/pip, включённые сервисы, IP, хэш каждого файла). venv не везём — новый сервер собирает их
по `requirements.lock`.

### Заранее (ничего не меняет)
    python3 /root/migrate_export.py --check     # что попадёт в архив, размеры, чего не хватает

### Репетиция (старый сервер продолжает работать)
    python3 /root/migrate_export.py             # архив, спросит пароль
    scp /root/migrate_<дата>.tar.gz.gpg /root/migrate_bootstrap.py root@НОВЫЙ_IP:/root/
    # на новом (Debian 12, root):
    python3 /root/migrate_bootstrap.py /root/migrate_<дата>.tar.gz.gpg --check   # расшифровать, сверить, проверить сервер
    python3 /root/migrate_bootstrap.py /root/migrate_<дата>.tar.gz.gpg --fix-ip  # поставить всё, НО не запускать

### День переезда
1. Старый: `python3 /root/migrate_export.py --final` — останавливает ботов, выключает их автозапуск, делает архив
   (данные самые свежие, два бота одновременно не работают).
2. `scp` архива и `migrate_bootstrap.py` на новый сервер.
3. Новый: `python3 /root/migrate_bootstrap.py <архив> --fix-ip --start` — ставит, запускает, живые проверки.
4. Руками (скрипт напомнит в конце):
   - **Tailscale**: в admin-панели удалить старую машину, на новом `tailscale up --hostname=<прежнее имя>`
     и `tailscale funnel --bg 8080` — адрес `*.ts.net` прежний, BotFather и сторож не трогаем;
   - **AdGuard VPN**: `adguardvpn-cli login`, если вход не подхватился, потом `systemctl restart adguardvpn united_bot vk_bot`;
   - **прямой вход**: `python3 /root/setup_direct.py` — новый IP → новый адрес sslip.io и сертификат;
   - `~/gitpush.sh` — проверить пуш с нового сервера.
5. Старый сервер не удалять несколько дней. Передумал / новый не поднялся: на старом
   `python3 /root/migrate_export.py --undo-final` — всё запускается обратно.

Повторный запуск bootstrap безопасен: совпадающие файлы не трогает, отличающиеся сохраняет в `/root/migrate_backup_<дата>/`.

**Приватный GPG-ключ offsite-бэкапов на сервере не хранится и в архив не попадает — держать у себя.**
Без него зашифрованные offsite-бэкапы не прочитать, и переезд тут не поможет.
