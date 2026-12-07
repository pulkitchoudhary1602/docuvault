from logging.config import fileConfig

from sqlalchemy import create_engine, pool

import app.models  # noqa: F401  (registers the models on Base.metadata)
from alembic import context
from app.core.config import settings
from app.db.base import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

# The search tests set this, to migrate their own database instead.
database_url = config.attributes.get("database_url", settings.DATABASE_URL)

# In the database but not in the models, because they only work in Postgres.
UNMAPPED = {
    ("column", "search_vector"),
    ("index", "ix_document_pages_search_vector"),
    ("index", "ix_documents_filename_trgm"),
}


def include_object(object, name, type_, reflected, compare_to):
    """Stop autogenerate from dropping the things in UNMAPPED."""
    return not (reflected and compare_to is None and (type_, name) in UNMAPPED)


def run_migrations_offline() -> None:
    """Print the migration SQL without connecting to a database (--sql)."""
    context.configure(
        url=database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        include_object=include_object,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Connect to the database and run the migrations."""
    connectable = create_engine(database_url, poolclass=pool.NullPool)

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            include_object=include_object,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
