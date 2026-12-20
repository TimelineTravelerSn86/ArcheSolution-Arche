"""arche.ext.database: a sqlite database that plugs into the engine.

Owns one connection, transactions and a small migration runner. Other modules register their
schema with ``register_migrations`` and store through ``DatabaseProtocol``; none of them import
sqlite details beyond the connection they are handed.
"""

from arche.ext.database._meta import NAME, VERSION
from arche.ext.database.api import DatabaseApi
from arche.ext.database.errors import (
    DatabaseBusyError,
    DatabaseError,
    DatabaseNotStartedError,
    MigrationError,
)
from arche.ext.database.models import AppliedMigration, Migration, split_statements
from arche.ext.database.properties import DatabaseConfig
from arche.ext.database.protocols import DatabaseProtocol, DatabaseSettings
from arche.ext.database.service import DatabaseService

__version__ = VERSION

__all__ = [
    "NAME",
    "AppliedMigration",
    "DatabaseApi",
    "DatabaseBusyError",
    "DatabaseConfig",
    "DatabaseError",
    "DatabaseNotStartedError",
    "DatabaseProtocol",
    "DatabaseService",
    "DatabaseSettings",
    "Migration",
    "MigrationError",
    "split_statements",
]
