from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from vpn_control_plane.backup import FullBackup
from vpn_control_plane.config import Settings
from vpn_control_plane.data import ControlPlaneStore
from vpn_control_plane.reports.schedule import CronScheduleError, next_cron_time, validate_cron_expression
from vpn_control_plane.reports.telegram import (
    REPORT_CAPTION,
    send_telegram_backup_report,
    send_telegram_backup_report_to_admins,
)


def test_next_cron_time_supports_basic_crontab_syntax() -> None:
    now = datetime(2026, 5, 8, 6, 11, tzinfo=UTC)

    assert next_cron_time("*/15 6 * * *", now) == datetime(2026, 5, 8, 6, 15, tzinfo=UTC)
    assert next_cron_time("0 3 * * *", now) == datetime(2026, 5, 9, 3, 0, tzinfo=UTC)


def test_validate_cron_expression_rejects_invalid_syntax() -> None:
    with pytest.raises(CronScheduleError):
        validate_cron_expression("not a cron")


@pytest.mark.asyncio
async def test_send_telegram_backup_report_sends_archive_to_every_admin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings.model_validate(
        {
            "VPN_DATA_FILE": str(tmp_path / "data.db"),
            "VPN_TELEGRAM_ADMIN_IDS": "2,1",
        }
    )
    sent: list[dict[str, Any]] = []

    async def fake_build_backup(*_args: object, **_kwargs: object) -> FullBackup:
        return FullBackup(file_name="vpn-backup-20261113-0010.tar.gz", content=b"backup-archive")

    class FakeBot:
        async def send_document(self, **kwargs: Any) -> None:
            sent.append(kwargs)

    monkeypatch.setattr("vpn_control_plane.reports.telegram.build_full_backup", fake_build_backup)
    store = ControlPlaneStore.from_settings(settings)
    store.initialize()

    await send_telegram_backup_report(settings, store, cast(Any, FakeBot()))

    assert [item["chat_id"] for item in sent] == [1, 2]
    assert [item["document"].filename for item in sent] == ["vpn-backup-20261113-0010.tar.gz"] * 2
    assert [item["caption"] for item in sent] == [REPORT_CAPTION] * 2


@pytest.mark.asyncio
async def test_scheduled_report_allows_other_tasks_to_run_while_database_is_locked(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, VPN_DATA_FILE=tmp_path / "control-plane.db")
    store = ControlPlaneStore.from_settings(settings)
    store.initialize()
    with closing(sqlite3.connect(store.data_file)) as writer:
        writer.execute("BEGIN EXCLUSIVE")
        asyncio.get_running_loop().call_soon(writer.rollback)
        await send_telegram_backup_report_to_admins(settings, store)
