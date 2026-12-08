"""Command line entry point: `python -m app.cli sync | stats | ...`."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from redis.asyncio import Redis

from app.config import Settings, get_settings
from app.core.logging import configure_logging
from app.db.models import SyncStatus
from app.db.repository import ApartmentRepository, SyncRunRepository
from app.db.session import create_engine, create_session_factory
from app.exceptions import SourceError
from app.parser.client import DogmaApiClient
from app.parser.service import CatalogCollector
from app.services.catalog_sync import SyncAlreadyRunningError, sync_catalog
from app.services.sync import SyncReport
from app.services.text import normalize_text

logger = logging.getLogger("app.cli")

EXIT_CODES = {SyncStatus.SUCCESS: 0, SyncStatus.PARTIAL: 2, SyncStatus.FAILED: 1}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    sync = commands.add_parser("sync", help="Collect apartments from dogma.ru into PostgreSQL")
    sync.add_argument(
        "--city",
        action="append",
        default=None,
        help="City id or name (repeatable). Default: PARSER_CITY_IDS",
    )
    sync.add_argument("--max-pages", type=int, default=None, help="Pages per city (demo limit)")
    sync.add_argument("--max-lots", type=int, default=None, help="Lots per city (demo limit)")
    sync.add_argument("--page-size", type=int, default=None, help="Override PARSER_PAGE_SIZE")

    commands.add_parser("stats", help="Print database statistics as JSON")
    commands.add_parser(
        "setup-checkpointer", help="Create LangGraph checkpoint tables (idempotent)"
    )
    evaluate = commands.add_parser("eval", help="Offline evaluation of the whole agent system")
    evaluate.add_argument("--limit", type=int, default=None, help="Only the first N cases")
    evaluate.add_argument("--tags", default="", help="Comma-separated tags filter")
    evaluate.add_argument("--no-judge", action="store_true", help="Skip LLM-as-a-Judge")
    evaluate.add_argument("--output", default=None, help="Write a markdown report here")
    compare = commands.add_parser(
        "eval-models", help="Compare candidate models on the search agent"
    )
    compare.add_argument("--models", required=True, help="Comma-separated Ollama model tags")
    compare.add_argument("--limit", type=int, default=None)
    compare.add_argument("--output", default=None)
    return parser


async def _resolve_city_ids(
    raw_values: Sequence[str] | None, settings: Settings, collector: CatalogCollector
) -> list[int]:
    if not raw_values:
        return list(settings.parser_city_ids)
    ids: list[int] = []
    names: list[str] = []
    for value in raw_values:
        if value.strip().isdigit():
            ids.append(int(value))
        else:
            names.append(normalize_text(value))
    for city_id in settings.parser_city_ids:
        if not names:
            break
        try:
            info = await collector.fetch_city_info(city_id)
        except SourceError:
            continue
        if normalize_text(info.name) in names:
            names.remove(normalize_text(info.name))
            ids.append(city_id)
    if names:
        raise SystemExit(
            f"Unknown city: {', '.join(names)} (known ids: {settings.parser_city_ids})"
        )
    return list(dict.fromkeys(ids))


async def run_sync(args: argparse.Namespace, settings: Settings) -> int:
    engine = create_engine(settings)
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    try:
        session_factory = create_session_factory(engine)
        async with DogmaApiClient(settings) as client:
            collector = CatalogCollector(
                client,
                site_url=settings.parser_site_url,
                page_size=settings.parser_page_size,
                concurrency=settings.parser_concurrency,
            )
            city_ids = await _resolve_city_ids(args.city, settings, collector)
        try:
            report, requests_made = await sync_catalog(
                settings,
                engine,
                session_factory,
                redis,
                city_ids=city_ids,
                max_pages=args.max_pages,
                max_lots=args.max_lots,
                page_size=args.page_size,
            )
        except SyncAlreadyRunningError:
            print("Another synchronisation is running, try later.")
            return 3
    finally:
        await redis.aclose()
        await engine.dispose()
    print(_format_report(report, requests_made))
    return EXIT_CODES[report.status]


def _format_report(report: SyncReport, requests_made: int) -> str:
    lines = [
        f"Sync run #{report.run_id}: {report.status.value} ({requests_made} HTTP requests)",
        f"{'city':<26}{'fetched':>9}{'new':>8}{'updated':>9}{'same':>8}{'removed':>9}  complete",
    ]
    for city in report.cities:
        name = city.city or f"id={city.city_id}"
        complete = "yes" if city.complete else "no"
        error = f"  error: {city.error[:120]}" if city.error else ""
        lines.append(
            f"{name:<26}{city.fetched:>9}{city.stats.created:>8}{city.stats.updated:>9}"
            f"{city.stats.unchanged:>8}{city.marked_unavailable:>9}  {complete}{error}"
        )
    lines.append(
        f"{'TOTAL':<26}{report.fetched:>9}{report.created:>8}{report.updated:>9}"
        f"{report.unchanged:>8}{report.marked_unavailable:>9}"
    )
    return "\n".join(lines)


async def run_stats(settings: Settings) -> int:
    engine = create_engine(settings)
    try:
        async with create_session_factory(engine)() as session:
            repository = ApartmentRepository(session)
            by_status = await repository.count_by_status()
            complexes = await repository.list_complexes()
            last_run = await SyncRunRepository(session).latest()
    finally:
        await engine.dispose()
    payload = {
        "apartments_by_status": by_status,
        "complexes": [
            {"name": c.name, "city": c.city, "available": c.available_count} for c in complexes
        ],
        "last_sync": None
        if last_run is None
        else {
            "id": last_run.id,
            "status": last_run.status,
            "started_at": last_run.started_at.isoformat(),
            "finished_at": last_run.finished_at.isoformat() if last_run.finished_at else None,
            "fetched": last_run.fetched,
            "created": last_run.created,
            "updated": last_run.updated,
            "marked_unavailable": last_run.marked_unavailable,
        },
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


async def run_setup_checkpointer(settings: Settings) -> int:
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    async with AsyncPostgresSaver.from_conn_string(settings.sync_database_url) as saver:
        await saver.setup()
    print("LangGraph checkpointer tables are ready")
    return 0


async def run_eval(args: argparse.Namespace, settings: Settings) -> int:
    from app.agents.deps import AgentDeps
    from app.evals.runner import load_dataset, markdown_report, run_system_eval
    from app.llm.router import build_router
    from app.tools import default_registry

    tags = {t.strip() for t in args.tags.split(",") if t.strip()} or None
    cases = load_dataset(tags=tags, limit=args.limit)
    engine = create_engine(settings)
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    router, closables = build_router(settings)
    try:
        deps = AgentDeps.build(
            settings, router, default_registry(), create_session_factory(engine), redis
        )
        eval_id, metrics, results = await run_system_eval(
            deps, cases, use_judge=not args.no_judge, progress=print
        )
    finally:
        for closable in closables:
            await closable.aclose()
        await redis.aclose()
        await engine.dispose()
    models = {role: settings.role_model(role) for role in ("fast", "main", "validator", "judge")}
    report = markdown_report(metrics, results, models)
    print(f"\nEval run {eval_id}\n")
    print(report)
    if args.output:
        await asyncio.to_thread(Path(args.output).write_text, report, encoding="utf-8")
    return 0


async def run_eval_models(args: argparse.Namespace, settings: Settings) -> int:
    from app.agents.deps import AgentDeps
    from app.evals.runner import comparison_report, load_dataset, run_model_comparison
    from app.llm.router import build_router
    from app.tools import default_registry

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    engine = create_engine(settings)
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    session_factory = create_session_factory(engine)
    closables: list[object] = []

    def deps_for(model: str) -> AgentDeps:
        candidate = settings.model_copy(update={"llm_main_model": model})
        router, owned = build_router(candidate)
        closables.extend(owned)
        return AgentDeps.build(candidate, router, default_registry(), session_factory, redis)

    try:
        table = await run_model_comparison(
            deps_for, models, load_dataset(limit=args.limit), progress=print
        )
    finally:
        for closable in closables:
            await closable.aclose()  # type: ignore[attr-defined]
        await redis.aclose()
        await engine.dispose()
    report = comparison_report(table)
    print(report)
    if args.output:
        await asyncio.to_thread(Path(args.output).write_text, report, encoding="utf-8")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = get_settings()
    configure_logging(settings.log_level, service=f"{settings.service_name}-cli")
    if args.command == "sync":
        return asyncio.run(run_sync(args, settings))
    if args.command == "eval":
        return asyncio.run(run_eval(args, settings))
    if args.command == "eval-models":
        return asyncio.run(run_eval_models(args, settings))
    if args.command == "setup-checkpointer":
        return asyncio.run(run_setup_checkpointer(settings))
    return asyncio.run(run_stats(settings))


if __name__ == "__main__":
    sys.exit(main())
