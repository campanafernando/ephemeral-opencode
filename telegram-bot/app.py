"""Assistant — long-polling Telegram bot for the ephemeral-opencode repo.

Run: ``python app.py``.  No inbound webhook is required.  On startup the bot
validates configuration, fetches ``getMe`` once, then polls ``getUpdates`` and
routes allowlisted group messages to /help, /status, /backup and /ask.

Set ``BOT_DRY_RUN=1`` to validate configuration without any network I/O.
Set ``HEALTH_PORT=8080`` to expose optional ``/health`` + ``/ready``.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading
import time
from dataclasses import replace
from typing import Any, Iterable, Mapping, Optional

from config import (
    DEFAULT_BOT_NAME,
    DEFAULT_SESSION_ID,
    Config,
    front_display_name,
    local_front,
)
from handlers import BotHandler
from health import HealthState, Notifier, start_health_server, stop_health_server
from llm import LLMClient
from ops import OpsClient
from store import HistoryStore
from telegram import TelegramClient, TelegramError

LOGGER = logging.getLogger("telegram_bot")


def configure_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stdout,
        force=True,
    )
    # httpx logs full URLs at INFO/DEBUG, and the Bot API token lives in the URL.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


def next_offset(updates: Iterable[Mapping[str, Any]], current: Optional[int] = None) -> Optional[int]:
    """Return the next Telegram offset after a batch (max update_id + 1)."""
    highest: Optional[int] = None
    for update in updates:
        try:
            update_id = int(update.get("update_id"))
        except (TypeError, ValueError, AttributeError):
            continue
        highest = update_id if highest is None else max(highest, update_id)
    if highest is None:
        return current
    candidate = highest + 1
    if current is None:
        return candidate
    return max(candidate, int(current))


def _front_pick(entry: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        value = entry.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return str(value).strip()
    return ""


def _find_front(fronts: Any, slug: str) -> Optional[dict[str, Any]]:
    if not isinstance(fronts, (list, tuple)):
        return None
    for item in fronts:
        if not isinstance(item, Mapping):
            continue
        if _front_pick(item, "slug", "id", "front").lower() == slug:
            return dict(item)
    return None


def resolve_front(config: Config, gateway: Any = None) -> Config:
    """Resolve ``BOT_FRONT`` identity best-effort; never raises for I/O.

    Precedence per field: explicit env (recorded in ``Config``) > gateway
    ``GET /api/gateway/fronts`` > embedded local map > current value.
    Without a front slug the config is returned unchanged and no client is
    created (no network).  Gateway failures log only a sanitized ``kind`` —
    never the token, URL or response body — and fall back to local defaults.
    """
    slug = str(getattr(config, "front", "") or "").strip().lower()
    if not slug:
        return config
    local = local_front(slug) or {}
    remote: dict[str, Any] = {}
    client = gateway
    owns_client = client is None
    try:
        if client is None:
            from gateway_client import FRONTS_TIMEOUT, GatewayClient

            timeout = min(
                float(getattr(config, "gateway_timeout", FRONTS_TIMEOUT) or FRONTS_TIMEOUT),
                FRONTS_TIMEOUT,
            )
            client = GatewayClient(
                config.gateway_url, config.gateway_token, timeout=timeout
            )
        found = _find_front(client.fronts(), slug)
        if found is not None:
            remote = found
        else:
            LOGGER.warning(
                "front %s not found in gateway fronts; using local defaults", slug
            )
    except Exception as exc:  # noqa: BLE001 - boot must never fail on this
        kind = str(getattr(exc, "kind", "error") or "error")
        LOGGER.warning(
            "front resolution via gateway failed kind=%s front=%s; using local defaults",
            kind,
            slug,
        )
    finally:
        if owns_client and client is not None:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass

    emoji = (
        _front_pick(remote, "emoji", "symbol", "icon")
        or str(local.get("emoji") or "")
        or str(getattr(config, "front_emoji", "") or "")
    )
    remote_name = _front_pick(remote, "bot_name", "name", "display_name", "bot")
    bot_name_resolved = front_display_name(
        {"bot_name": remote_name or str(local.get("bot_name") or ""), "emoji": emoji}
    )
    session_resolved = _front_pick(
        remote, "session_id", "session", "opencode_session_id"
    ) or str(local.get("session_id") or "")
    domain_resolved = _front_pick(remote, "domain", "slug").lower() or slug

    local_display = front_display_name(local) if local else ""
    bot_explicit = bool(getattr(config, "bot_name_explicit", False)) or (
        bool(config.bot_name)
        and config.bot_name not in {DEFAULT_BOT_NAME, local_display, str(local.get("bot_name") or "")}
    )
    session_explicit = bool(getattr(config, "session_id_explicit", False)) or (
        bool(config.llm_session_id)
        and config.llm_session_id not in {DEFAULT_SESSION_ID, str(local.get("session_id") or "")}
    )
    domain_explicit = bool(getattr(config, "domain_explicit", False)) or (
        bool(config.domain) and str(config.domain).lower() != slug
    )
    bot_slug_resolved = str(getattr(config, "bot_slug", "") or "")
    if (
        not bot_slug_resolved
        and not bool(getattr(config, "bot_slug_explicit", False))
        and not domain_explicit
    ):
        # No BOT_SLUG/front/domain env supplied a slug: the resolved front
        # is the slug.  Never override an existing or explicit slug.
        bot_slug_resolved = slug
    return replace(
        config,
        bot_slug=bot_slug_resolved,
        front=slug,
        front_emoji=emoji,
        bot_name=config.bot_name if bot_explicit else (bot_name_resolved or config.bot_name),
        llm_session_id=(
            config.llm_session_id if session_explicit else (session_resolved or config.llm_session_id)
        ),
        domain=config.domain if domain_explicit else (domain_resolved or config.domain),
    )


_pg_pool: Any = None


def _close_pg_pool() -> None:
    """Close the app-owned shared PG pool exactly once (shutdown only).

    Store ``close()`` methods never touch the pool; ``main`` calls this
    after every component has been closed.  Nulling the reference first
    makes repeat calls no-ops.
    """
    global _pg_pool
    pool, _pg_pool = _pg_pool, None
    if pool is None:
        return
    try:
        import pg_store
    except Exception:  # noqa: BLE001 - pool close must not raise at shutdown
        pg_store = None
    if pg_store is not None and getattr(pg_store, "_pool", None) is pool:
        # Registered singleton: close_pool clears it and closes it once.
        pg_store.close_pool()
        return
    try:
        pool.close()
    except Exception:  # noqa: BLE001
        pass


def _build_runtime(
    config: Config,
) -> tuple[Any, Any, Any, Any, Any, Any, Any, Any, Any, Any, Any, Any]:
    global _pg_pool
    pool = None
    if config.database_url:
        from pg_store import PgHistoryStore, get_pool

        pool = get_pool(config.database_url, config.pg_pool_min, config.pg_pool_max)
        _pg_pool = pool
        try:
            store = PgHistoryStore(
                pool,
                config.bot_slug,
                max_messages=config.max_history,
                ttl_seconds=config.history_ttl_hours * 3600,
                max_content_chars=max(config.max_input_chars, config.max_reply_chars),
                max_total_chars=config.max_context_chars,
                session_id=config.llm_session_id,
            )
            store.ping()  # fatal like SQLite init: dead PG fails at boot
        except Exception:
            _close_pg_pool()
            raise
    else:
        store = HistoryStore(
            config.db_path,
            max_messages=config.max_history,
            ttl_seconds=config.history_ttl_hours * 3600,
            max_content_chars=max(config.max_input_chars, config.max_reply_chars),
            max_total_chars=config.max_context_chars,
        )
    telegram = TelegramClient(
        token=config.telegram_token,
        api_base=config.telegram_api_base,
        timeout=config.telegram_timeout,
        poll_timeout=config.poll_timeout,
    )
    llm = LLMClient(
        api_key=config.api_key,
        base_url=config.api_base,
        model=config.model,
        session_id=config.llm_session_id,
        timeout=config.llm_timeout,
        max_attempts=config.llm_max_attempts,
        max_output_tokens=config.llm_max_output_tokens,
        temperature=config.llm_temperature,
    )
    ops = OpsClient(
        status_urls=config.status_urls,
        backup_url=config.backup_url,
        status_timeout=config.status_timeout,
        backup_timeout=config.backup_timeout,
    )
    memory = None
    if config.memory_enabled:
        try:
            if pool is not None:
                from pg_memory import PgMemoryStore

                memory = PgMemoryStore(
                    pool, config.bot_slug, session_id=config.llm_session_id
                )
            else:
                from memory import MemoryStore

                memory = MemoryStore(config.db_path)
        except Exception:  # noqa: BLE001 - memory is best-effort
            LOGGER.warning("memory initialization failed; continuing without it")
            memory = None
    profile = None
    aux_sqlite = config.db_path if config.front in ("", "infra") else ":memory:"
    try:
        from profile import ProfileStore

        profile = ProfileStore(aux_sqlite)
        seed = os.environ.get("PERSONAL_OPS_PROFILE_SEED", "").strip()
        if seed:
            try:
                import json

                values = json.loads(seed)
                if isinstance(values, dict):
                    profile.set_many(values)
            except Exception:  # noqa: BLE001 - a bad seed must not stop the bot
                LOGGER.warning("profile seed ignored (invalid JSON)")
    except Exception:  # noqa: BLE001 - applications still work, just ask more
        LOGGER.warning("profile initialization failed; continuing without it")
    gateway = None
    session_bridge = None
    orchestrator = None
    if config.gateway_enabled:
        if not config.gateway_token:
            LOGGER.warning("gateway enabled without BOT_GATEWAY_TOKEN; disabled")
        else:
            try:
                from gateway_client import GatewayClient

                gateway = GatewayClient(
                    config.gateway_url,
                    config.gateway_token,
                    timeout=config.gateway_timeout,
                )
            except Exception:  # noqa: BLE001 - gateway is optional
                LOGGER.warning("gateway initialization failed; continuing without it")
    if config.session_bridge_enabled:
        if not config.session_bridge_token:
            LOGGER.warning("session bridge enabled without token; disabled")
        else:
            try:
                from session_client import SessionBridgeClient

                session_bridge = SessionBridgeClient(
                    config.session_bridge_url,
                    config.session_bridge_token,
                    timeout=config.session_bridge_timeout,
                )
            except Exception:  # noqa: BLE001 - session bridge is optional
                LOGGER.warning("session bridge initialization failed; continuing without it")
    if gateway is not None or session_bridge is not None:
        try:
            from orchestrator import Orchestrator

            orchestrator = Orchestrator(gateway, session_bridge=session_bridge)
        except Exception:  # noqa: BLE001
            LOGGER.warning("orchestrator initialization failed; continuing without it")
    media = None
    vision = None
    if config.media_enabled:
        try:
            from media import MediaNormalizer, MediaPolicy, TelegramMediaAdapter

            policy = MediaPolicy.from_values(
                max_bytes=config.media_max_bytes,
                max_text_chars=config.media_max_text_chars,
                extra_mimes=config.media_allowed_mimes,
                allow_unknown_mime=config.media_allow_unknown_mime,
            )
            normalizer = None
            if config.vision_enabled:
                from vision import VisionDescriber

                vision = LLMClient(
                    api_key=config.api_key,
                    base_url=config.api_base,
                    model=config.vision_model,
                    session_id=config.llm_session_id,
                    timeout=config.llm_timeout,
                    max_attempts=2,
                    max_output_tokens=config.vision_max_output_tokens,
                    temperature=0.1,
                )
                normalizer = MediaNormalizer(
                    policy,
                    ocr=VisionDescriber(
                        vision,
                        model=config.vision_model,
                        max_bytes=config.vision_max_bytes,
                    ).describe_file,
                )
            media = TelegramMediaAdapter(
                policy,
                normalizer,
                workspace_root=config.media_temp_dir or None,
            )
        except Exception:  # noqa: BLE001 - media is optional
            LOGGER.warning("media adapter initialization failed; disabled")
    personal_client = None
    if config.personal_ops_linkedin_enabled:
        if not config.personal_ops_token:
            LOGGER.warning(
                "personal-ops LinkedIn enabled without PERSONAL_OPS_TOKEN; disabled"
            )
        elif not config.personal_ops_api_url:
            LOGGER.warning(
                "personal-ops LinkedIn enabled without PERSONAL_OPS_API_URL; disabled"
            )
        else:
            try:
                from personal_client import PersonalOpsClient

                personal_client = PersonalOpsClient(
                    config.personal_ops_api_url,
                    config.personal_ops_token,
                    timeout=config.personal_ops_timeout,
                )
            except Exception:  # noqa: BLE001 - personal ops is optional
                LOGGER.warning(
                    "personal-ops LinkedIn initialization failed; disabled"
                )
    freelancer = None
    if config.freelancer_enabled:
        try:
            from freelancer_monitor import FreelancerMonitor

            freelancer = FreelancerMonitor(
                telegram=telegram,
                chat_id=config.group_id,
                db_path=config.db_path,
                queries=config.freelancer_queries,
                keywords=config.freelancer_keywords,
                exclude=config.freelancer_exclude,
                max_bids=config.freelancer_max_bids,
                min_fixed_usd=config.freelancer_min_fixed_usd,
                min_hourly_usd=config.freelancer_min_hourly_usd,
                max_age_days=config.freelancer_max_age_days,
                limit=config.freelancer_limit,
                interval_seconds=config.freelancer_interval_seconds,
                blocked_ids=config.freelancer_blocked_ids,
                bidder_id=config.freelancer_bidder_id,
                tracked=config.freelancer_tracked,
                timeout=config.freelancer_timeout,
            )
        except Exception:  # noqa: BLE001 - alerts are optional
            LOGGER.warning("freelancer monitor initialization failed; disabled")
    return (
        store,
        telegram,
        llm,
        ops,
        memory,
        profile,
        gateway,
        session_bridge,
        orchestrator,
        media,
        vision,
        personal_client,
        freelancer,
    )


def run_loop(
    *,
    handler: BotHandler,
    telegram: Any,
    store: Any,
    state: HealthState,
    stop: threading.Event,
) -> str:
    """Poll until ``stop`` is set.  Returns a safe terminal reason."""
    offset = None
    try:
        offset = store.get_offset()
    except Exception:  # noqa: BLE001 - fresh start is fine
        offset = None
    backoff = 2.0
    while not stop.is_set():
        state.polling = True
        try:
            updates = telegram.get_updates(offset)
        except TelegramError as exc:
            state.polling = False
            if exc.kind == "auth":
                state.fatal = "telegram_auth"
                LOGGER.error("telegram authentication failed; stopping")
                return "telegram_auth"
            if exc.kind == "conflict":
                LOGGER.warning("telegram poll conflict (another instance?); retrying")
                stop.wait(10.0)
                continue
            wait = exc.retry_after if exc.retry_after is not None else backoff
            LOGGER.warning("telegram poll failed kind=%s; retrying", exc.kind)
            stop.wait(min(max(wait, 1.0), 30.0))
            backoff = min(backoff * 2, 30.0)
            continue
        except Exception:  # noqa: BLE001 - never log URLs/tokens
            state.polling = False
            LOGGER.warning("telegram poll failed kind=unexpected; retrying")
            stop.wait(backoff)
            backoff = min(backoff * 2, 30.0)
            continue

        state.polling = False
        state.last_poll_ok_at = time.time()
        backoff = 2.0
        for update in updates:
            if stop.is_set():
                break
            try:
                handler.handle_update(update)
            except Exception:  # noqa: BLE001 - one bad update must not kill polling
                LOGGER.warning("update handling failed")
            state.last_update_at = time.time()
            offset = next_offset([update], offset)
            try:
                if offset is not None:
                    store.set_offset(offset)
            except Exception:  # noqa: BLE001
                LOGGER.warning("offset persist failed")
        try:
            handler.maybe_run_digest()
        except Exception:  # noqa: BLE001 - digest must never kill polling
            LOGGER.warning("opportunity digest failed")
        try:
            handler.maybe_run_autopilot()
        except Exception:  # noqa: BLE001 - autopilot must never kill polling
            LOGGER.warning("autopilot failed")
        try:
            handler.maybe_run_freelancer()
        except Exception:  # noqa: BLE001 - alerts must never kill polling
            LOGGER.warning("freelancer monitor failed")
    return "stopped"


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Assistant Telegram bot")
    parser.add_argument(
        "--check",
        action="store_true",
        help="validate configuration and exit without network I/O",
    )
    args = parser.parse_args(argv)

    # Keep SQLite/WAL files private even if the volume has a permissive umask.
    try:
        os.umask(0o077)
    except OSError:
        pass

    config = Config.from_env()
    configure_logging(config.log_level)
    problems = config.validate()
    if problems:
        LOGGER.error("invalid configuration: %s", ", ".join(problems))
        return 2

    if args.check or config.dry_run:
        LOGGER.info("configuration ok (dry-run): %s", config.safe_summary())
        return 0

    # Best-effort front resolution (no-op without BOT_FRONT, ≤2s gateway
    # timeout inside clients); a failure here must never block boot.
    try:
        config = resolve_front(config)
    except Exception:  # noqa: BLE001 - resolve_front is already best-effort
        LOGGER.warning("front resolution failed; continuing with local defaults")

    try:
        (
            store,
            telegram,
            llm,
            ops,
            memory,
            profile,
            gateway,
            session_bridge,
            orchestrator,
            media,
            vision,
            personal_client,
            freelancer,
        ) = _build_runtime(config)
    except Exception:  # noqa: BLE001 - path/permission details are not secrets
        LOGGER.error("runtime initialization failed")
        return 1

    stop = threading.Event()
    state = HealthState()
    server = None
    try:
        try:
            username = config.bot_username or telegram.get_me()
        except TelegramError as exc:
            LOGGER.error("getMe failed kind=%s", exc.kind)
            return 1
        opportunities = None
        try:
            from opportunities import OpportunityStore

            opportunities = OpportunityStore(
                config.db_path if config.front in ("", "infra") else ":memory:"
            )
            seed = os.environ.get("PERSONAL_OPS_APPLIED_SEED", "")
            try:
                parsed_labels = json.loads(
                    os.environ.get("PERSONAL_OPS_APPLIED_LABELS", "{}") or "{}"
                )
                labels = parsed_labels if isinstance(parsed_labels, Mapping) else {}
            except Exception:  # noqa: BLE001 - labels are best-effort
                labels = {}
            seeded = 0
            for url in seed.replace(",", " ").split():
                if opportunities.mark_applied(url):
                    seeded += 1
                label = (
                    labels.get(url)
                    or labels.get(url.rstrip("/"))
                    or labels.get(url.rstrip("/") + "/")
                )
                if isinstance(label, Mapping):
                    opportunities.upsert(
                        url,
                        title=label.get("title", ""),
                        company=label.get("company", ""),
                        channel=label.get("channel", ""),
                        status="applied",
                        source="operator",
                    )
            if seeded:
                LOGGER.info(
                    "opportunity store seeded with %d previously applied job(s)",
                    seeded,
                )
        except Exception:  # noqa: BLE001 - inbox is best-effort
            LOGGER.warning(
                "opportunity store initialization failed; continuing without it"
            )
        handler = BotHandler(
            config=config,
            telegram=telegram,
            llm=llm,
            store=store,
            ops=ops,
            bot_username=username,
            memory=memory,
            profile=profile,
            opportunities=opportunities,
            orchestrator=orchestrator,
            media=media,
            personal_client=personal_client,
            freelancer_monitor=freelancer,
        )
        notifier = None
        if config.notify_enabled:
            notifier = Notifier(
                token=config.notify_token,
                chat_id=config.group_id,
                send=telegram.send_text,
                max_chars=config.notify_max_chars,
                dedupe_seconds=config.notify_dedupe_seconds,
                rate_limit=config.notify_rate_limit,
                rate_window_seconds=config.notify_rate_window_seconds,
            )
        try:
            started = start_health_server(config.health_port, state, notifier)
            if started is not None:
                server = started[0]
                LOGGER.info("health endpoint listening on :%d", config.health_port)
        except OSError:
            LOGGER.warning("health endpoint could not bind; continuing without HTTP health")

        def _shutdown(signum: int, _frame: Any) -> None:
            LOGGER.info("shutdown requested signal=%d", signum)
            state.stopping = True
            stop.set()

        signal.signal(signal.SIGTERM, _shutdown)
        signal.signal(signal.SIGINT, _shutdown)

        LOGGER.info("bot starting: %s", config.safe_summary())
        reason = run_loop(
            handler=handler,
            telegram=telegram,
            store=store,
            state=state,
            stop=stop,
        )
        LOGGER.info("bot stopped reason=%s", reason)
        return 1 if reason == "telegram_auth" else 0
    finally:
        state.stopping = True
        stop_health_server(server)
        for component in (
            telegram,
            llm,
            ops,
            memory,
            gateway,
            session_bridge,
            vision,
            personal_client,
            freelancer,
            store,
        ):
            if component is None:
                continue
            try:
                component.close()
            except Exception:  # noqa: BLE001
                pass
        _close_pg_pool()


if __name__ == "__main__":
    raise SystemExit(main())
