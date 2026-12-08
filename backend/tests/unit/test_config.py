from app.config import Settings


def test_city_ids_parsed_from_comma_separated_string() -> None:
    settings = Settings(parser_city_ids="3, 6,7", _env_file=None)  # type: ignore[arg-type,call-arg]
    assert settings.parser_city_ids == (3, 6, 7)


def test_pricing_parsed_from_json() -> None:
    settings = Settings(
        llm_pricing='{"gpt-4o-mini": {"input": 0.15, "output": 0.6}}',  # type: ignore[arg-type]
        _env_file=None,  # type: ignore[call-arg]
    )
    assert settings.llm_pricing["gpt-4o-mini"]["output"] == 0.6


def test_roles_resolve_models_and_providers() -> None:
    settings = Settings(llm_validator_model="gemma4:e4b-it-qat", _env_file=None)  # type: ignore[call-arg]
    assert settings.role_model("validator") == "gemma4:e4b-it-qat"
    assert settings.role_provider("main") == "ollama"


def test_sync_database_url_for_psycopg() -> None:
    settings = Settings(database_url="postgresql+asyncpg://u:p@h:5432/d", _env_file=None)  # type: ignore[call-arg]
    assert settings.sync_database_url == "postgresql://u:p@h:5432/d"


def test_empty_sync_max_pages_is_none() -> None:
    settings = Settings(sync_max_pages="", _env_file=None)  # type: ignore[arg-type,call-arg]
    assert settings.sync_max_pages is None
