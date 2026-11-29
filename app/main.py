"""Main entrypoint for Kayi Arena: lightweight HTTP server + webhook/polling."""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
from dataclasses import replace
from pathlib import Path

from app.database import bootstrap_naruto_database, create_character_database
from app.matches import MatchManager
from app.persistence import create_match_store
from app.telegram.bot import create_bot, create_dispatcher, register_bot_commands
from app.telegram.config import BotConfig, StartupConfigurationError, validate_startup_config
from app.telegram.restart_notify import build_restart_notifier
from app.telegram.web import build_health_app, run_self_ping_loop, start_http_server

logger = logging.getLogger(__name__)


async def run_bot() -> None:
    config = BotConfig.from_env()
    config_issues = validate_startup_config(config)
    for issue in config_issues:
        log = logger.error if issue.severity == "critical" else logger.warning
        log("Startup config %s: %s", issue.code, issue.message)
    if any(issue.severity == "critical" for issue in config_issues):
        logger.error("Startup aborted due to critical configuration findings.")
        raise StartupConfigurationError(
            ",".join(
                sorted(
                    issue.code
                    for issue in config_issues
                    if issue.severity == "critical"
                )
            )
        )
    logging.basicConfig(
        level=getattr(logging, config.log_level, logging.INFO),
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        stream=sys.stdout,
        force=True,
    )
    logger.info(
        "Starting Kayi Arena (transport=%s, backend=%s, port=%d)",
        config.transport_mode,
        config.db_backend,
        config.port,
    )

    if config.db_backend == "mongodb" and config.mongodb_uri:
        from pymongo import MongoClient
        from app.database import MongoCharacterDatabase
        from app.persistence import MongoMatchStore

        shared_client = MongoClient(
            config.mongodb_uri,
            serverSelectionTimeoutMS=5000,
            connectTimeoutMS=5000,
            socketTimeoutMS=10000,
        )
        db = MongoCharacterDatabase(
            uri=config.mongodb_uri, database_name=config.mongodb_database, client=shared_client
        )
        store = MongoMatchStore(
            uri=config.mongodb_uri, database_name=config.mongodb_database, client=shared_client
        )
    else:
        shared_client = None
        db = create_character_database(config)
        store = create_match_store(config)

    snap_path = Path(config.bootstrap_snapshot_path) if config.bootstrap_snapshot_path else None
    boot_summary = bootstrap_naruto_database(
        db,
        dataset_kind=config.dataset_kind,
        snapshot_path=snap_path,
        include_expansion=True,
    )
    logger.info(
        "Naruto bootstrap complete: loaded=%d expansion=%d draft=%d held=%d testing=%s prod=%s",
        boot_summary.total_loaded,
        boot_summary.expansion_loaded,
        boot_summary.draft_count,
        boot_summary.held_count,
        boot_summary.published_testing_version,
        boot_summary.published_production_version,
    )

    bot = create_bot(config)

    manager = MatchManager(db, dataset_kind=config.dataset_kind, store=store)
    dp, coordinator = create_dispatcher(
        bot=bot, config=config, db=db, manager=manager, store=store
    )

    use_webhook = config.transport_mode == "webhook" and bool(config.webhook_url)
    health_status: dict[str, object] = {
        "transport_mode": "webhook" if use_webhook else "polling",
        "restored_matches": 0,
        "pending_challenges": 0,
        "webhook_registered": False,
    }
    health_app = build_health_app(
        extra_status=health_status,
        readiness_check=store.integrity_check,
        bot=bot if use_webhook else None,
        dp=dp if use_webhook else None,
        webhook_path=config.webhook_path if use_webhook else None,
        webhook_secret=config.webhook_secret,
    )
    runner, _site = await start_http_server(
        health_app, host=config.host, port=config.port
    )
    logger.info(
        "HTTP server listening on %s:%d (mode=%s)",
        config.host,
        config.port,
        "webhook" if use_webhook else "polling",
    )

    try:
        me = await asyncio.wait_for(bot.get_me(), timeout=10.0)
        if me.username:
            coordinator.config = replace(coordinator.config, bot_username=me.username)
        await asyncio.wait_for(register_bot_commands(bot, coordinator.config), timeout=10.0)
    except Exception as exc:
        logger.warning("Startup metadata sync skipped: %s", type(exc).__name__)

    recovery_report = await coordinator.recover_on_startup()
    health_status["restored_matches"] = recovery_report.restored_matches
    health_status["pending_challenges"] = recovery_report.pending_challenges
    logger.info(
        "Startup recovery complete: restored=%d pending_chl=%d expired_chl=%d abandoned=%d errors=%d",
        recovery_report.restored_matches,
        recovery_report.pending_challenges,
        recovery_report.expired_challenges,
        recovery_report.abandoned_matches,
        len(recovery_report.recovery_errors),
    )

    notifier = build_restart_notifier(bot, coordinator.config)
    notify_task = asyncio.create_task(
        notifier.notify_once(recovery_report=recovery_report),
        name="kayi-arena-restart-notify",
    )

    stop_event = asyncio.Event()
    ping_task: asyncio.Task[None] | None = None
    if config.enable_self_ping and config.ping_url:
        ping_task = asyncio.create_task(
            run_self_ping_loop(
                ping_url=config.ping_url,
                stop_event=stop_event,
                initial_delay=config.self_ping_initial_delay,
                interval=config.self_ping_interval,
                timeout_seconds=config.self_ping_timeout,
            ),
            name="kayi-arena-self-ping",
        )
        logger.info(
            "Self-ping enabled (url=%s, interval=%.0fs)",
            config.ping_url,
            config.self_ping_interval,
        )
    elif config.enable_self_ping:
        logger.warning("ENABLE_SELF_PING is true but PING_URL and RENDER_EXTERNAL_URL are empty.")

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    try:
        if use_webhook:
            try:
                await asyncio.wait_for(
                    bot.set_webhook(
                        url=config.webhook_url,
                        secret_token=config.webhook_secret or None,
                        drop_pending_updates=config.drop_pending_updates,
                        allowed_updates=["message", "callback_query"],
                    ),
                    timeout=15.0,
                )
                health_status["webhook_registered"] = True
                logger.info("Webhook registered at %s", config.webhook_url)
            except Exception as exc:
                logger.error("Webhook registration failed: %s", type(exc).__name__)
            await stop_event.wait()
        else:
            # Ensure no stale webhook causes a Telegram 409 Conflict during polling
            try:
                await bot.delete_webhook(drop_pending_updates=False)
            except Exception as exc:
                logger.warning("delete_webhook skipped: %s", type(exc).__name__)
            polling_task = asyncio.create_task(
                dp.start_polling(
                    bot,
                    allowed_updates=["message", "callback_query"],
                    drop_pending_updates=config.drop_pending_updates,
                )
            )
            stop_wait = asyncio.create_task(stop_event.wait())
            done, pending = await asyncio.wait(
                {polling_task, stop_wait}, return_when=asyncio.FIRST_COMPLETED
            )
            if stop_wait in done and not polling_task.done():
                await dp.stop_polling()
            for task in pending:
                task.cancel()
    finally:
        stop_event.set()
        if ping_task is not None and not ping_task.done():
            ping_task.cancel()
        if ping_task is not None:
            try:
                await ping_task
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.warning("Shutdown: self-ping task failed: %s", type(exc).__name__)
        if not notify_task.done():
            notify_task.cancel()
        try:
            await notify_task
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.warning("Shutdown: restart notification failed: %s", type(exc).__name__)
        for label, awaitable in (
            ("coordinator", coordinator.shutdown()),
            ("http_server", runner.cleanup()),
            ("telegram_session", bot.session.close()),
        ):
            try:
                await awaitable
            except Exception as exc:
                logger.warning("Shutdown cleanup failed (%s): %s", label, type(exc).__name__)
        for label, closer in (
            ("match_store", store.close),
            ("character_db", db.close),
            ("mongo_client", shared_client.close if shared_client is not None else None),
        ):
            if closer is None:
                continue
            try:
                closer()
            except Exception as exc:
                logger.warning("Shutdown cleanup failed (%s): %s", label, type(exc).__name__)
        logger.info("Kayi Arena shutdown sequence finished.")


if __name__ == "__main__":
    asyncio.run(run_bot())
