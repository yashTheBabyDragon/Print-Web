"""SQLAlchemy database engine, session factory, and initialization."""

from __future__ import annotations

from collections.abc import Generator

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings


class Base(DeclarativeBase):
    """Base declarative class for all ORM models."""


def _build_engine(database_url: str):
    is_sqlite = database_url.startswith("sqlite")
    if is_sqlite:
        eng = create_engine(
            database_url,
            connect_args={"check_same_thread": False},
            pool_pre_ping=True,
        )

        @event.listens_for(eng, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.close()

        return eng

    return create_engine(
        database_url,
        pool_size=20,
        max_overflow=20,
        pool_recycle=1800,
        pool_timeout=10,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 5, "options": "-c statement_timeout=30000"},
    )


settings.ensure_directories()
engine = _build_engine(settings.effective_database_url)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def get_db() -> Generator[Session, None, None]:
    """Yield a database session per request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _migrate_sqlite_schema(eng) -> None:
    """Idempotently add new columns to existing SQLite tables."""
    with eng.begin() as conn:
        user_cols = {row[1] for row in conn.execute(text("PRAGMA table_info(users)"))}
        if user_cols:
            if "approval_status" not in user_cols:
                conn.execute(
                    text("ALTER TABLE users ADD COLUMN approval_status VARCHAR(20) NOT NULL DEFAULT 'approved'")
                )
            if "requested_teacher_id" not in user_cols:
                conn.execute(
                    text("ALTER TABLE users ADD COLUMN requested_teacher_id INTEGER REFERENCES users(id) ON DELETE SET NULL")
                )
            if "notify_browser" not in user_cols:
                conn.execute(
                    text("ALTER TABLE users ADD COLUMN notify_browser BOOLEAN NOT NULL DEFAULT 0")
                )
            if "notify_webhook_url" not in user_cols:
                conn.execute(
                    text("ALTER TABLE users ADD COLUMN notify_webhook_url VARCHAR(500)")
                )
            if "permissions_json" not in user_cols:
                conn.execute(
                    text("ALTER TABLE users ADD COLUMN permissions_json TEXT")
                )
            if "budget_reset_at" not in user_cols:
                conn.execute(
                    text("ALTER TABLE users ADD COLUMN budget_reset_at DATETIME")
                )
            if "token_version" not in user_cols:
                conn.execute(
                    text("ALTER TABLE users ADD COLUMN token_version INTEGER NOT NULL DEFAULT 0")
                )

        job_cols = {row[1] for row in conn.execute(text("PRAGMA table_info(print_jobs)"))}
        if job_cols:
            if "teacher_id" not in job_cols:
                conn.execute(
                    text("ALTER TABLE print_jobs ADD COLUMN teacher_id INTEGER REFERENCES users(id) ON DELETE SET NULL")
                )
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_print_jobs_teacher_id ON print_jobs (teacher_id)"))

        settings_cols = {row[1] for row in conn.execute(text("PRAGMA table_info(system_settings)"))}
        if settings_cols:
            if "filament_api_enabled" not in settings_cols:
                conn.execute(
                    text("ALTER TABLE system_settings ADD COLUMN filament_api_enabled BOOLEAN NOT NULL DEFAULT 0")
                )
            if "filament_api_url" not in settings_cols:
                conn.execute(
                    text(
                        "ALTER TABLE system_settings ADD COLUMN filament_api_url VARCHAR(255) NOT NULL DEFAULT 'http://filament-api:8000'"
                    )
                )

        printer_cols = {row[1] for row in conn.execute(text("PRAGMA table_info(printers)"))}
        if printer_cols:
            if "filament_api_printer_id" not in printer_cols:
                conn.execute(
                    text("ALTER TABLE printers ADD COLUMN filament_api_printer_id VARCHAR(120)")
                )

        class_cols = {row[1] for row in conn.execute(text("PRAGMA table_info(teacher_classes)"))}
        if class_cols:
            if "description" not in class_cols:
                conn.execute(text("ALTER TABLE teacher_classes ADD COLUMN description TEXT"))
            if "default_max_active_grams" not in class_cols:
                conn.execute(text("ALTER TABLE teacher_classes ADD COLUMN default_max_active_grams FLOAT"))
            if "default_max_print_minutes" not in class_cols:
                conn.execute(text("ALTER TABLE teacher_classes ADD COLUMN default_max_print_minutes INTEGER"))


def _migrate_common_columns(eng) -> None:
    """Idempotently add new columns on SQLite and PostgreSQL for existing installations."""
    dialect = eng.dialect.name
    with eng.begin() as conn:
        if dialect == "sqlite":
            job_cols = {row[1] for row in conn.execute(text("PRAGMA table_info(print_jobs)"))}
            if job_cols:
                if "slice_error" not in job_cols:
                    conn.execute(text("ALTER TABLE print_jobs ADD COLUMN slice_error TEXT"))
                if "preview_stl_path" not in job_cols:
                    conn.execute(text("ALTER TABLE print_jobs ADD COLUMN preview_stl_path VARCHAR(500)"))

            part_cols = {row[1] for row in conn.execute(text("PRAGMA table_info(print_job_parts)"))}
            if part_cols:
                if "preview_stl_path" not in part_cols:
                    conn.execute(text("ALTER TABLE print_job_parts ADD COLUMN preview_stl_path VARCHAR(500)"))
                conn.execute(text("CREATE INDEX IF NOT EXISTS ix_print_job_parts_job_id ON print_job_parts (job_id)"))

            settings_cols = {row[1] for row in conn.execute(text("PRAGMA table_info(system_settings)"))}
            if settings_cols:
                if "setup_completed" not in settings_cols:
                    conn.execute(
                        text("ALTER TABLE system_settings ADD COLUMN setup_completed BOOLEAN NOT NULL DEFAULT 0")
                    )
                if "setup_token_hash" not in settings_cols:
                    conn.execute(text("ALTER TABLE system_settings ADD COLUMN setup_token_hash VARCHAR(128)"))
                if "setup_token_expires_at" not in settings_cols:
                    conn.execute(text("ALTER TABLE system_settings ADD COLUMN setup_token_expires_at DATETIME"))
                if "max_concurrent_slices" not in settings_cols:
                    conn.execute(
                        text("ALTER TABLE system_settings ADD COLUMN max_concurrent_slices INTEGER NOT NULL DEFAULT 2")
                    )
                if "remote_slicing_mode" not in settings_cols:
                    conn.execute(
                        text("ALTER TABLE system_settings ADD COLUMN remote_slicing_mode VARCHAR(32) NOT NULL DEFAULT 'local'")
                    )
                if "bed_check_enabled" not in settings_cols:
                    conn.execute(
                        text("ALTER TABLE system_settings ADD COLUMN bed_check_enabled BOOLEAN NOT NULL DEFAULT 0")
                    )
                if "bed_check_url" not in settings_cols:
                    conn.execute(
                        text("ALTER TABLE system_settings ADD COLUMN bed_check_url VARCHAR(255) NOT NULL DEFAULT 'http://bedcheck-cv:8000'")
                    )
                if "bed_check_fail_closed" not in settings_cols:
                    conn.execute(
                        text("ALTER TABLE system_settings ADD COLUMN bed_check_fail_closed BOOLEAN NOT NULL DEFAULT 1")
                    )
                if "bed_check_poll_interval_seconds" not in settings_cols:
                    conn.execute(
                        text("ALTER TABLE system_settings ADD COLUMN bed_check_poll_interval_seconds INTEGER NOT NULL DEFAULT 60")
                    )

            printer_cols = {row[1] for row in conn.execute(text("PRAGMA table_info(printers)"))}
            if printer_cols:
                if "is_manual" not in printer_cols:
                    conn.execute(text("ALTER TABLE printers ADD COLUMN is_manual BOOLEAN NOT NULL DEFAULT 0"))
                if "bed_check_enabled" not in printer_cols:
                    conn.execute(text("ALTER TABLE printers ADD COLUMN bed_check_enabled BOOLEAN NOT NULL DEFAULT 0"))
                if "camera_snapshot_url" not in printer_cols:
                    conn.execute(text("ALTER TABLE printers ADD COLUMN camera_snapshot_url VARCHAR(500)"))
                if "camera_auth_type" not in printer_cols:
                    conn.execute(text("ALTER TABLE printers ADD COLUMN camera_auth_type VARCHAR(24) NOT NULL DEFAULT 'none'"))
                if "camera_auth_username" not in printer_cols:
                    conn.execute(text("ALTER TABLE printers ADD COLUMN camera_auth_username VARCHAR(120)"))
                if "camera_auth_secret" not in printer_cols:
                    conn.execute(text("ALTER TABLE printers ADD COLUMN camera_auth_secret VARCHAR(500)"))
                if "camera_auth_header_name" not in printer_cols:
                    conn.execute(text("ALTER TABLE printers ADD COLUMN camera_auth_header_name VARCHAR(120)"))
                if "bed_check_roi_json" not in printer_cols:
                    conn.execute(text("ALTER TABLE printers ADD COLUMN bed_check_roi_json TEXT"))
                if "bed_check_exclusion_zones_json" not in printer_cols:
                    conn.execute(text("ALTER TABLE printers ADD COLUMN bed_check_exclusion_zones_json TEXT"))
                if "bed_check_sensitivity" not in printer_cols:
                    conn.execute(text("ALTER TABLE printers ADD COLUMN bed_check_sensitivity FLOAT NOT NULL DEFAULT 0.5"))
                if "bed_check_bed_type" not in printer_cols:
                    conn.execute(text("ALTER TABLE printers ADD COLUMN bed_check_bed_type VARCHAR(24) NOT NULL DEFAULT 'auto'"))
                if "bed_check_reference_image_path" not in printer_cols:
                    conn.execute(text("ALTER TABLE printers ADD COLUMN bed_check_reference_image_path VARCHAR(500)"))
                if "bed_check_status" not in printer_cols:
                    conn.execute(text("ALTER TABLE printers ADD COLUMN bed_check_status VARCHAR(24) NOT NULL DEFAULT 'unknown'"))
                if "bed_check_confidence" not in printer_cols:
                    conn.execute(text("ALTER TABLE printers ADD COLUMN bed_check_confidence FLOAT"))
                if "bed_check_obstruction_score" not in printer_cols:
                    conn.execute(text("ALTER TABLE printers ADD COLUMN bed_check_obstruction_score FLOAT"))
                if "bed_check_last_checked_at" not in printer_cols:
                    conn.execute(text("ALTER TABLE printers ADD COLUMN bed_check_last_checked_at DATETIME"))
                if "bed_check_last_error" not in printer_cols:
                    conn.execute(text("ALTER TABLE printers ADD COLUMN bed_check_last_error TEXT"))

            user_cols_common = {row[1] for row in conn.execute(text("PRAGMA table_info(users)"))}
            if user_cols_common and "hierarchy_rank" not in user_cols_common:
                conn.execute(text("ALTER TABLE users ADD COLUMN hierarchy_rank INTEGER NOT NULL DEFAULT 50"))
            if user_cols_common:
                conn.execute(text("UPDATE users SET hierarchy_rank = 100 WHERE role = 'admin' AND hierarchy_rank != 100"))
                conn.execute(text("UPDATE users SET hierarchy_rank = 0 WHERE role = 'student' AND hierarchy_rank = 50"))
        elif dialect == "postgresql":
            existing_cols = {
                (row[0], row[1])
                for row in conn.execute(
                    text(
                        "SELECT table_name, column_name "
                        "FROM information_schema.columns "
                        "WHERE table_schema = current_schema()"
                    )
                ).all()
            }
            pg_columns = (
                ("print_jobs", "slice_error", "TEXT"),
                ("print_jobs", "preview_stl_path", "VARCHAR(500)"),
                ("print_job_parts", "preview_stl_path", "VARCHAR(500)"),
                ("system_settings", "setup_completed", "BOOLEAN NOT NULL DEFAULT FALSE"),
                ("system_settings", "setup_token_hash", "VARCHAR(128)"),
                ("system_settings", "setup_token_expires_at", "TIMESTAMPTZ"),
                ("system_settings", "max_concurrent_slices", "INTEGER NOT NULL DEFAULT 2"),
                ("system_settings", "remote_slicing_mode", "VARCHAR(32) NOT NULL DEFAULT 'local'"),
                ("system_settings", "bed_check_enabled", "BOOLEAN NOT NULL DEFAULT FALSE"),
                ("system_settings", "bed_check_url", "VARCHAR(255) NOT NULL DEFAULT 'http://bedcheck-cv:8000'"),
                ("system_settings", "bed_check_fail_closed", "BOOLEAN NOT NULL DEFAULT TRUE"),
                ("system_settings", "bed_check_poll_interval_seconds", "INTEGER NOT NULL DEFAULT 60"),
                ("printers", "is_manual", "BOOLEAN NOT NULL DEFAULT FALSE"),
                ("printers", "bed_check_enabled", "BOOLEAN NOT NULL DEFAULT FALSE"),
                ("printers", "camera_snapshot_url", "VARCHAR(500)"),
                ("printers", "camera_auth_type", "VARCHAR(24) NOT NULL DEFAULT 'none'"),
                ("printers", "camera_auth_username", "VARCHAR(120)"),
                ("printers", "camera_auth_secret", "VARCHAR(500)"),
                ("printers", "camera_auth_header_name", "VARCHAR(120)"),
                ("printers", "bed_check_roi_json", "TEXT"),
                ("printers", "bed_check_exclusion_zones_json", "TEXT"),
                ("printers", "bed_check_sensitivity", "DOUBLE PRECISION NOT NULL DEFAULT 0.5"),
                ("printers", "bed_check_bed_type", "VARCHAR(24) NOT NULL DEFAULT 'auto'"),
                ("printers", "bed_check_reference_image_path", "VARCHAR(500)"),
                ("printers", "bed_check_status", "VARCHAR(24) NOT NULL DEFAULT 'unknown'"),
                ("printers", "bed_check_confidence", "DOUBLE PRECISION"),
                ("printers", "bed_check_obstruction_score", "DOUBLE PRECISION"),
                ("printers", "bed_check_last_checked_at", "TIMESTAMPTZ"),
                ("printers", "bed_check_last_error", "TEXT"),
                ("users", "hierarchy_rank", "INTEGER NOT NULL DEFAULT 50"),
            )
            hierarchy_added = False
            for table_name, col_name, col_def in pg_columns:
                if (table_name, col_name) not in existing_cols:
                    conn.execute(
                        text(f"ALTER TABLE {table_name} ADD COLUMN IF NOT EXISTS {col_name} {col_def}")
                    )
                    if table_name == "users" and col_name == "hierarchy_rank":
                        hierarchy_added = True

            needs_backfill = hierarchy_added or (
                conn.execute(
                    text(
                        "SELECT 1 FROM users "
                        "WHERE (role = 'admin' AND hierarchy_rank != 100) "
                        "OR (role = 'student' AND hierarchy_rank = 50) "
                        "LIMIT 1"
                    )
                ).first()
                is not None
            )
            if needs_backfill:
                conn.execute(text("UPDATE users SET hierarchy_rank = 100 WHERE role = 'admin' AND hierarchy_rank != 100"))
                conn.execute(text("UPDATE users SET hierarchy_rank = 0 WHERE role = 'student' AND hierarchy_rank = 50"))


def init_db() -> None:
    """Create all tables if they do not exist and run lightweight schema migrations."""
    import app.models  # noqa: F401

    settings.ensure_directories()
    Base.metadata.create_all(bind=engine)
    if engine.dialect.name == "sqlite":
        _migrate_sqlite_schema(engine)
    _migrate_common_columns(engine)
