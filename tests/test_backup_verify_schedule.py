"""Проверка порядка недельного офсайта и ежедневной верификации."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_sunday_backup_verified_after_offsite():
    timer = (ROOT / "systemd/timers/backup_verify.timer").read_text(encoding="utf-8")
    cron = (ROOT / "cron/crontab.txt").read_text(encoding="utf-8")

    assert "0 5 * * 0 " in cron
    assert "/root/offsite_backup.sh" in cron
    assert "OnCalendar=Sun *-*-* 05:30:00 Europe/Moscow" in timer
    assert "OnCalendar=Mon..Sat *-*-* 04:50:00 Europe/Moscow" in timer
    assert "Persistent=true" in timer
