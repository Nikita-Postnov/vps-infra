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

## Telegram: защита мониторинга от повторных рестартов

`scripts/cross_monitor.sh` объединяет состояние сервиса, `/healthz`, heartbeat и доступность Telegram API в один инцидент. Он допускает до 10 минут на запуск, подтверждает сбой несколькими проверками, выполняет не более одного рестарта за проверку и не более двух попыток за непрерывный инцидент, с интервалом не менее 30 минут. Одинаковое предупреждение повторяется не чаще раза в 6 часов; новая попытка рестарта и подтверждённое восстановление — отдельные значимые события. Восстановление требует двух успешных проверок подряд.

Недоступность внешнего Telegram API сама по себе не перезапускает процесс, если локальные проверки бота исправны. `/healthz` проверяется напрямую, без прокси. Heartbeat допускает формат без завершающего перевода строки, который использует `main.py`.

Один экземпляр `cross_monitor.sh` удерживает `flock` на `/run/cross_monitor.lock`. Интервалы, состояние инцидента и бюджет рестартов сохраняются атомарно в `/run/cross_monitor_tg.state`, включая перезапуск самого монитора. `/run` очищается при перезагрузке VPS. При невозможности сохранить защитное состояние рестарт отменяется, а не выполняется без ограничений.

`scripts/monitor.sh` больше не конкурирует с ним за рестарт `united_bot`: Telegram обслуживает `cross_monitor`, а cron сообщает, если защитный монитор не активен. Проверки VK, ресурсов и прокси остаются прежними. Обновлять нужно оба скрипта вместе.

### Проверки без работающего сервера

```sh
python3 -m pytest tests/test_cross_monitor.py -q
bash -n scripts/cross_monitor.sh
bash -n scripts/monitor.sh
```

Тесты подменяют сеть, время, уведомления и `systemctl`, работают с временными файлами и не читают токены. Нужны Python, pytest и Bash. Для другого Bash можно указать `BASH_FOR_TESTS`.

### Предупреждение о памяти

Проверка `MemoryHigh` предупреждает при занятости от 90%, с прежним интервалом повторов не менее часа для каждого сервиса. `MemoryCurrent` учитывает группу сервиса, её дочерние процессы и файловый кэш: одно высокое значение не доказывает утечку или зависание. Размеры в уведомлении указаны в МиБ. Превышение `MemoryHigh` может вызывать замедление, но само предупреждение не подтверждает состояние D или OOM.

Уведомление не предлагает универсальный новый лимит или рестарт: прежний совет `MemoryHigh=300M` мог уменьшить уже установленный более высокий порог. Сначала проверяются `free -h`, фактические `MemoryHigh`/`MemoryMax`, `memory.events` и `memory.pressure`. Лимиты и перезапуски этой проверкой не изменяются; отдельная проверка здоровья бота сохраняет свои защитные правила.

### Перед установкой на VPS

Этот репозиторий хранит снимки инфраструктуры: один `git pull` не обновляет действующие `/root/cross_monitor.sh` и `/root/monitor.sh`.

Сначала проверить состояние и сверить версии, ничего не меняя:

```sh
systemctl is-active united_bot cross_monitor
command -v flock
systemctl show united_bot -p ActiveState -p SubState -p NRestarts -p ExecMainStatus -p ExecMainStartTimestamp
curl --noproxy '*' -sS --max-time 5 -o /dev/null -w 'healthz HTTP %{http_code}\n' http://127.0.0.1:9102/healthz
date +%s
stat -c 'heartbeat mtime: %Y' /root/telegram_bot/Data/healthcheck.txt
sha256sum /root/cross_monitor.sh /root/monitor.sh
cd /root/vps-infra
git show HEAD:scripts/cross_monitor.sh | sha256sum
git show HEAD:scripts/monitor.sh | sha256sum
systemctl list-units --all --no-pager | grep -E 'cross_monitor|watchdog|united_bot'
```

Сравнивать рабочие файлы со снимком нужно до обновления репозитория. Если они отличаются, сначала разобрать локальные правки, не заменять их автоматически. Не печатать токены, прокси-пароли и содержимое пользовательских сообщений.

После отдельного согласования установки: сохранить обе рабочие копии для отката, обновить репозиторий, проверить синтаксис, установить оба скрипта на действующие пути и перезапустить `cross_monitor`. Убедиться, что он активен, нет второго экземпляра и состояние бота восстанавливается без серии перезапусков. Не удалять файл состояния для обхода защитных интервалов.

Ограничение: эти изменения исправляют повторные уведомления и рестарты в двух инфраструктурных скриптах, но не доказывают причину исходной недоступности бота. В `telegram-bot` есть отдельные `watchdog.py` и `watchdog_addon.py`; второй может завершать процесс при сетевых ошибках. Их фактический запуск, настройки systemd и причины HTTP `000` нужно проверять по состоянию и очищенным от секретов журналам VPS. Внешний `bot-watchdog` уже ограничивает уведомления и здесь не изменяется.
Без него зашифрованные offsite-бэкапы не прочитать, и переезд тут не поможет.

