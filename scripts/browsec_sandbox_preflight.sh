#!/usr/bin/env bash
# НП: Проверка изоляции пространств имён и системной D-Bus без запуска Browsec.
set -Eeuo pipefail
unset LD_PRELOAD
export PATH=/usr/sbin:/usr/bin:/sbin:/bin

if [ "$(id -u)" -ne 0 ]; then
    echo 'Запускать от root (внутренний процесс будет запущен от npcore-browsec)' >&2
    exit 1
fi
for c in ip runuser unshare mount timeout; do
    command -v "$c" >/dev/null || { echo "Нет утилиты: $c" >&2; exit 2; }
done
id npcore-browsec >/dev/null

before=$(ip -4 route show default)
echo '=== МАРШРУТ ХОСТА ДО ПРОВЕРКИ ==='
printf '%s\n' "$before"
echo '=== ПРОВЕРКА В ОДНОРАЗОВОЙ ПЕСОЧНИЦЕ ==='

status=0
timeout 15 runuser -u npcore-browsec -- \
    unshare --user --map-root-user --net --mount --pid --mount-proc --fork \
    /bin/bash -c '
        set -Eeuo pipefail
        unset LD_PRELOAD
        export PATH=/usr/sbin:/usr/bin:/sbin:/bin

        echo "UID внутри пользовательского пространства: $(id -u)"
        echo "PID1 внутри изоляции: $(cat /proc/1/comm)"
        if [ "$(cat /proc/1/comm)" = "systemd" ]; then
            echo "ОШИБКА: не изолировано пространство процессов" >&2
            exit 1
        fi

        if [ -n "$(ip -4 route show default)" ]; then
            echo "ОШИБКА: внутри изоляции неожиданно присутствует маршрут" >&2
            exit 1
        fi
        echo "NETNS: без маршрутов хоста"

        if [ -d /run/dbus ]; then
            if [ -S /run/dbus/system_bus_socket ]; then
                echo "Системный D-Bus до маскирования: виден"
            else
                echo "Системный D-Bus до маскирования: отсутствует"
            fi
            mount -t tmpfs -o size=64k,mode=0700,nosuid,nodev,noexec \
                tmpfs /run/dbus
            if [ -e /run/dbus/system_bus_socket ]; then
                echo "ОШИБКА: системный D-Bus после маскирования виден" >&2
                exit 1
            fi
            echo "D-Bus: системный сокет скрыт в пространстве монтирования"
        else
            echo "D-Bus: /run/dbus отсутствует"
        fi
        echo "Проверка песочницы завершена"
    ' || status=$?

echo '=== МАРШРУТ ХОСТА ПОСЛЕ ПРОВЕРКИ ==='
after=$(ip -4 route show default)
printf '%s\n' "$after"
if [ "$before" != "$after" ]; then
    echo 'ВНИМАНИЕ: маршрут хоста изменился!' >&2
    exit 1
fi
echo 'OK: маршрут хоста не изменился'
if [ "$status" -ne 0 ]; then
    echo "Проверка изоляции не пройдена (код $status)" >&2
    exit "$status"
fi
echo 'Проверка изоляции успешно пройдена; Browsec не запускался'
