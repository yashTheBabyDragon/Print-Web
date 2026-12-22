"""Wave 1 infrastructure tests: GZipMiddleware, Nginx/Docker config, Postgres pool & migrations, CLI health."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from starlette.middleware.gzip import GZipMiddleware

from app import cli, database, main
from app.config import settings
from app.models import SystemSettings
from app.services import fdm_monster

REPO_ROOT = Path(__file__).resolve().parents[2]


def _setup_isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, dev_seed: bool = False):
    test_data_dir = tmp_path / "data"
    test_db_path = test_data_dir / "wave1_infra.db"

    monkeypatch.setattr(settings, "data_dir", test_data_dir)
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{test_db_path.as_posix()}")
    monkeypatch.setattr(settings, "dev_seed", dev_seed)
    monkeypatch.setattr(settings, "admin_password", "")
    monkeypatch.setattr(settings, "jwt_secret", "test-production-jwt-secret-key-001")
    monkeypatch.setattr(settings, "slicer_mode_override", "mock" if dev_seed else None)

    test_engine = database._build_engine(settings.effective_database_url)
    test_session_local = database.sessionmaker(autocommit=False, autoflush=False, bind=test_engine)

    monkeypatch.setattr(database, "engine", test_engine)
    monkeypatch.setattr(database, "SessionLocal", test_session_local)
    monkeypatch.setattr(main, "SessionLocal", test_session_local)
    fdm_monster._MOCK_JOBS.clear()
    return test_engine


def test_gzip_middleware_configured_and_compresses_large_responses(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    gzip_entries = [m for m in main.app.user_middleware if m.cls is GZipMiddleware]
    assert len(gzip_entries) == 1
    assert gzip_entries[0].kwargs.get("minimum_size") == 1024

    test_engine = _setup_isolated_db(tmp_path, monkeypatch, dev_seed=False)
    try:
        with TestClient(main.app) as client:
            r_large = client.get("/openapi.json", headers={"Accept-Encoding": "gzip"})
            assert r_large.status_code == 200
            assert r_large.headers.get("content-encoding") == "gzip"

            r_small = client.get("/api/health", headers={"Accept-Encoding": "gzip"})
            assert r_small.status_code == 200
            assert r_small.headers.get("content-encoding") is None
    finally:
        test_engine.dispose()


def test_frontend_dockerfile_nginx_directives():
    content = (REPO_ROOT / "frontend" / "Dockerfile").read_text(encoding="utf-8")

    # Upstream keepalive before server {}
    assert "upstream backend_api" in content
    assert "server backend:8000;" in content
    assert "keepalive 32;" in content
    assert content.index("upstream backend_api") < content.index("server {")

    # Gzip settings (including text/javascript for nginx 1.27 + gzip_proxied any)
    for directive in (
        "gzip on;",
        "gzip_proxied any;",
        "gzip_vary on;",
        "gzip_comp_level 4;",
        "gzip_min_length 1024;",
        "text/javascript",
        "application/javascript",
        "application/json",
    ):
        assert directive in content

    # Classroom NAT auth rate limit
    assert "rate=120r/m;" in content
    assert "burst=60 nodelay;" in content

    # Proxy keepalive headers and unbuffered upload/download blocks
    assert content.count("proxy_pass http://backend_api;") >= 6
    assert content.count("proxy_set_header Connection \"\";") >= 6
    assert "location /api/jobs/upload" in content
    assert "location ~ ^/api/jobs/[0-9]+/parts$" in content
    assert content.count("proxy_request_buffering off;") >= 2
    assert content.count("client_body_buffer_size 1m;") >= 2
    assert "location ~ ^/api/jobs/[0-9]+/(gcode|stl|mesh)$" in content
    assert "location ~ ^/api/jobs/[0-9]+/parts/[0-9]+/mesh$" in content
    assert content.count("proxy_buffering off;") >= 2

    # Cache-Control + preserved security headers in /assets/ and /
    assets_block = content.split("location /assets/ {")[1].split("location / {")[0]
    assert "expires 1y;" in assets_block
    assert 'add_header Cache-Control "public, immutable";' in assets_block
    assert "X-Content-Type-Options" in assets_block
    assert "Content-Security-Policy" in assets_block

    root_block = content.split("location / {")[1].split("COPY --from=builder")[0]
    assert 'add_header Cache-Control "no-cache";' in root_block
    assert "X-Content-Type-Options" in root_block
    assert "Content-Security-Policy" in root_block


def test_docker_compose_and_env_examples_tuning():
    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    for snippet in (
        "shm_size: ${POSTGRES_SHM_SIZE:-512m}",
        "shared_buffers=${POSTGRES_SHARED_BUFFERS:-512MB}",
        "effective_cache_size=${POSTGRES_EFFECTIVE_CACHE_SIZE:-1536MB}",
        "work_mem=${POSTGRES_WORK_MEM:-8MB}",
        "random_page_cost=${POSTGRES_RANDOM_PAGE_COST:-1.1}",
        "effective_io_concurrency=${POSTGRES_IO_CONCURRENCY:-200}",
        "max_connections=${POSTGRES_MAX_CONNECTIONS:-150}",
        "init: true",
        "shm_size: ${BACKEND_SHM_SIZE:-512m}",
        "/tmp:size=${BACKEND_TMPFS_SIZE:-1g},mode=1777",
        "stop_grace_period: 60s",
        'max-size: "20m"',
        'max-file: "5"',
    ):
        assert snippet in compose

    assert compose.count("driver: json-file") == 4

    for env_path in (
        REPO_ROOT / ".env.example",
        REPO_ROOT / "deploy" / ".env.production.example",
    ):
        env_text = env_path.read_text(encoding="utf-8")
        for var_name in (
            "POSTGRES_SHM_SIZE",
            "POSTGRES_SHARED_BUFFERS",
            "POSTGRES_EFFECTIVE_CACHE_SIZE",
            "POSTGRES_WORK_MEM",
            "POSTGRES_RANDOM_PAGE_COST",
            "POSTGRES_IO_CONCURRENCY",
            "POSTGRES_MAX_CONNECTIONS",
            "BACKEND_SHM_SIZE",
            "BACKEND_TMPFS_SIZE",
        ):
            assert var_name in env_text


def test_postgres_build_engine_pool_and_connect_args(monkeypatch: pytest.MonkeyPatch):
    captured: dict = {}

    def fake_create_engine(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    monkeypatch.setattr(database, "create_engine", fake_create_engine)
    pg_url = "postgresql+psycopg2://printweb:secret@postgres:5432/printweb"
    database._build_engine(pg_url)

    assert captured["url"] == pg_url
    assert captured["kwargs"] == {
        "pool_size": 20,
        "max_overflow": 20,
        "pool_recycle": 1800,
        "pool_timeout": 10,
        "pool_pre_ping": True,
        "connect_args": {"connect_timeout": 5, "options": "-c statement_timeout=30000"},
    }


def _make_fake_pg_engine(existing_cols: list[tuple[str, str]], needs_backfill_row):
    executed_sql: list[str] = []

    class _FakeResult:
        def __init__(self, rows):
            self._rows = rows

        def all(self):
            return self._rows

        def first(self):
            return self._rows[0] if self._rows else None

    class _FakeConn:
        def execute(self, stmt):
            sql = str(stmt)
            executed_sql.append(sql)
            if "information_schema.columns" in sql:
                return _FakeResult(existing_cols)
            if "SELECT 1 FROM users" in sql:
                return _FakeResult([needs_backfill_row] if needs_backfill_row else [])
            return _FakeResult([])

    class _FakeEngine:
        dialect = SimpleNamespace(name="postgresql")

        @contextmanager
        def begin(self):
            yield _FakeConn()

    return _FakeEngine(), executed_sql


_PG_BED_CHECK_COLS: list[tuple[str, str]] = [
    ("system_settings", "bed_check_enabled"),
    ("system_settings", "bed_check_url"),
    ("system_settings", "bed_check_fail_closed"),
    ("system_settings", "bed_check_poll_interval_seconds"),
    ("printers", "bed_check_enabled"),
    ("printers", "camera_snapshot_url"),
    ("printers", "camera_auth_type"),
    ("printers", "camera_auth_username"),
    ("printers", "camera_auth_secret"),
    ("printers", "camera_auth_header_name"),
    ("printers", "bed_check_roi_json"),
    ("printers", "bed_check_exclusion_zones_json"),
    ("printers", "bed_check_sensitivity"),
    ("printers", "bed_check_bed_type"),
    ("printers", "bed_check_reference_image_path"),
    ("printers", "bed_check_status"),
    ("printers", "bed_check_confidence"),
    ("printers", "bed_check_obstruction_score"),
    ("printers", "bed_check_last_checked_at"),
    ("printers", "bed_check_last_error"),
]


def test_migrate_common_columns_postgres_steady_state_no_ddl():
    all_cols = [
        ("print_jobs", "slice_error"),
        ("print_jobs", "preview_stl_path"),
        ("print_job_parts", "preview_stl_path"),
        ("system_settings", "setup_completed"),
        ("system_settings", "setup_token_hash"),
        ("system_settings", "setup_token_expires_at"),
        ("system_settings", "max_concurrent_slices"),
        ("system_settings", "remote_slicing_mode"),
        ("printers", "is_manual"),
        ("users", "hierarchy_rank"),
        *_PG_BED_CHECK_COLS,
    ]
    eng, executed = _make_fake_pg_engine(all_cols, needs_backfill_row=None)
    database._migrate_common_columns(eng)

    assert any("information_schema.columns" in s for s in executed)
    assert any("SELECT 1 FROM users" in s for s in executed)
    assert not any("ALTER TABLE" in s for s in executed)
    assert not any("UPDATE users" in s for s in executed)


def test_migrate_common_columns_postgres_missing_hierarchy_rank_runs_alter_and_backfill():
    partial_cols = [
        ("print_jobs", "slice_error"),
        ("print_jobs", "preview_stl_path"),
        ("print_job_parts", "preview_stl_path"),
        ("system_settings", "setup_completed"),
        ("system_settings", "setup_token_hash"),
        ("system_settings", "setup_token_expires_at"),
        ("system_settings", "max_concurrent_slices"),
        ("system_settings", "remote_slicing_mode"),
        ("printers", "is_manual"),
        *_PG_BED_CHECK_COLS,
    ]
    eng, executed = _make_fake_pg_engine(partial_cols, needs_backfill_row=None)
    database._migrate_common_columns(eng)

    alter_stmts = [s for s in executed if "ALTER TABLE" in s]
    assert len(alter_stmts) == 1
    assert "ALTER TABLE users ADD COLUMN IF NOT EXISTS hierarchy_rank" in alter_stmts[0]
    assert sum(1 for s in executed if "UPDATE users SET hierarchy_rank" in s) == 2


def test_check_health_does_not_call_init_db_and_is_read_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    test_engine = _setup_isolated_db(tmp_path, monkeypatch, dev_seed=False)
    try:
        database.init_db()

        def forbid_init_db():
            raise AssertionError("_cmd_check_health must not call database.init_db()")

        monkeypatch.setattr(database, "init_db", forbid_init_db)
        monkeypatch.setattr(
            cli,
            "probe_orca_cli",
            lambda _path=None: (True, "/usr/bin/orca-slicer", "2.3.0", "ready"),
        )

        async def fake_fdm_list(self):
            return []

        monkeypatch.setattr(cli.LiveFdmMonsterAdapter, "list_printers", fake_fdm_list)

        rc = cli.main(["check-health"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "Database: OK (admins=0, dev_seed=False)" in out

        # Verify SystemSettings was not implicitly inserted by health check
        with database.SessionLocal() as db:
            count = db.scalar(select(func.count(SystemSettings.id)))
            assert count == 0
    finally:
        test_engine.dispose()
