"""
Database Connection and Session Management

This module handles database connections, session management,
and database initialization for the Cloud MCP Control Platform.
"""

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker
from sqlalchemy.orm import declarative_base
from sqlalchemy import select, update, delete
import structlog

from src.config import settings
from src.database.models import Base

logger = structlog.get_logger(__name__)

# Create async engine
engine = create_async_engine(
    settings.database_url_async,
    echo=settings.DEBUG,
    pool_size=settings.DATABASE_POOL_SIZE,
    max_overflow=settings.DATABASE_MAX_OVERFLOW,
    pool_pre_ping=True,  # Validate connections before use
    pool_recycle=3600,   # Recycle connections every hour
)

# Create async session factory
AsyncSessionLocal = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)


async def init_database():
    """Initialize the database and create all tables."""
    try:
        logger.info("Initializing database")
        
        # Create all tables
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        
        logger.info("Database initialization completed")
        
    except Exception as e:
        logger.error("Failed to initialize database", error=str(e))
        raise


async def close_database():
    """Close database connections."""
    try:
        logger.info("Closing database connections")
        await engine.dispose()
        logger.info("Database connections closed")
    except Exception as e:
        logger.error("Failed to close database connections", error=str(e))


@asynccontextmanager
async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    """
    Get an async database session.
    
    This is an async context manager that provides a database session
    and ensures proper cleanup even if an exception occurs.
    
    Usage:
        async with get_db_session() as session:
            # Use session here
            result = await session.execute(...)
            await session.commit()
    """
    session = AsyncSessionLocal()
    try:
        yield session
    except Exception as e:
        await session.rollback()
        logger.error("Database session error", error=str(e))
        raise
    finally:
        await session.close()


async def get_db():
    """
    Dependency function for FastAPI to get database session.
    
    This function is used as a dependency in FastAPI route handlers
    to provide a database session.
    """
    async with get_db_session() as session:
        yield session


class DatabaseManager:
    """
    Database manager class for advanced database operations.
    
    This class provides higher-level database operations and utilities
    for managing database connections and transactions.
    """
    
    def __init__(self):
        self.engine = engine
        self.session_factory = AsyncSessionLocal
    
    async def health_check(self) -> bool:
        """
        Check database health by executing a simple query.
        
        Returns:
            bool: True if database is healthy, False otherwise
        """
        try:
            async with get_db_session() as session:
                result = await session.execute("SELECT 1")
                return result.scalar() == 1
        except Exception as e:
            logger.error("Database health check failed", error=str(e))
            return False
    
    async def get_connection_count(self) -> int:
        """
        Get the current number of active database connections.
        
        Returns:
            int: Number of active connections
        """
        try:
            return self.engine.pool.checkedout()
        except Exception as e:
            logger.error("Failed to get connection count", error=str(e))
            return -1
    
    async def reset_connection_pool(self):
        """Reset the database connection pool."""
        try:
            logger.info("Resetting database connection pool")
            await self.engine.dispose()
            logger.info("Database connection pool reset completed")
        except Exception as e:
            logger.error("Failed to reset connection pool", error=str(e))
            raise
    
    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[AsyncSession, None]:
        """
        Get a database session with automatic transaction management.
        
        This context manager automatically handles transaction commit/rollback
        and is useful for operations that need transactional guarantees.
        
        Usage:
            async with db_manager.transaction() as session:
                # All operations in this block are in a transaction
                await session.execute(...)
                # Transaction is automatically committed if no exception
                # or rolled back if an exception occurs
        """
        async with get_db_session() as session:
            try:
                yield session
                await session.commit()
            except Exception as e:
                await session.rollback()
                logger.error("Transaction rolled back", error=str(e))
                raise
    
    async def execute_raw_sql(self, sql: str, parameters: dict = None) -> any:
        """
        Execute raw SQL query.
        
        Args:
            sql: SQL query string
            parameters: Query parameters
            
        Returns:
            Query result
        """
        try:
            async with get_db_session() as session:
                result = await session.execute(sql, parameters or {})
                await session.commit()
                return result
        except Exception as e:
            logger.error("Failed to execute raw SQL", sql=sql, error=str(e))
            raise
    
    async def bulk_insert(self, model_class, data_list: list):
        """
        Perform bulk insert operation.
        
        Args:
            model_class: SQLAlchemy model class
            data_list: List of dictionaries containing data to insert
        """
        try:
            async with get_db_session() as session:
                session.add_all([model_class(**data) for data in data_list])
                await session.commit()
                logger.info(f"Bulk inserted {len(data_list)} records", model=model_class.__name__)
        except Exception as e:
            logger.error("Bulk insert failed", model=model_class.__name__, error=str(e))
            raise
    
    async def bulk_update(self, model_class, data_list: list, update_fields: list):
        """
        Perform bulk update operation.
        
        Args:
            model_class: SQLAlchemy model class
            data_list: List of dictionaries containing data to update
            update_fields: List of field names to update
        """
        try:
            async with get_db_session() as session:
                for data in data_list:
                    stmt = (
                        update(model_class)
                        .where(model_class.id == data['id'])
                        .values({field: data[field] for field in update_fields if field in data})
                    )
                    await session.execute(stmt)
                await session.commit()
                logger.info(f"Bulk updated {len(data_list)} records", model=model_class.__name__)
        except Exception as e:
            logger.error("Bulk update failed", model=model_class.__name__, error=str(e))
            raise
    
    async def cleanup_old_records(self, model_class, date_field: str, days_old: int):
        """
        Clean up old records from a table.
        
        Args:
            model_class: SQLAlchemy model class
            date_field: Name of the date field to filter on
            days_old: Number of days old to consider for cleanup
        """
        try:
            from datetime import datetime, timedelta
            cutoff_date = datetime.utcnow() - timedelta(days=days_old)
            
            async with get_db_session() as session:
                stmt = (
                    delete(model_class)
                    .where(getattr(model_class, date_field) < cutoff_date)
                )
                result = await session.execute(stmt)
                await session.commit()
                
                logger.info(
                    "Cleaned up old records",
                    model=model_class.__name__,
                    deleted_count=result.rowcount,
                    cutoff_date=cutoff_date
                )
                
        except Exception as e:
            logger.error("Cleanup failed", model=model_class.__name__, error=str(e))
            raise


# Global database manager instance
db_manager = DatabaseManager()


# Utility functions for common database operations
async def create_user_if_not_exists(username: str, email: str, password_hash: str, roles: list = None):
    """Create a user if it doesn't already exist."""
    from src.database.models import User
    
    try:
        async with get_db_session() as session:
            # Check if user exists
            result = await session.execute(
                select(User).where(User.username == username)
            )
            existing_user = result.scalar_one_or_none()
            
            if not existing_user:
                new_user = User(
                    username=username,
                    email=email,
                    password_hash=password_hash,
                    roles=roles or ["user"]
                )
                session.add(new_user)
                await session.commit()
                logger.info("Created new user", username=username)
                return new_user
            else:
                logger.info("User already exists", username=username)
                return existing_user
                
    except Exception as e:
        logger.error("Failed to create user", username=username, error=str(e))
        raise


async def get_user_by_username(username: str):
    """Get user by username."""
    from src.database.models import User
    
    try:
        async with get_db_session() as session:
            result = await session.execute(
                select(User).where(User.username == username)
            )
            return result.scalar_one_or_none()
    except Exception as e:
        logger.error("Failed to get user", username=username, error=str(e))
        raise


async def log_audit_event(
    action: str,
    result: str,
    user_id: int = None,
    resource_id: str = None,
    resource_type: str = None,
    provider: str = None,
    metadata: dict = None,
    ip_address: str = None,
    user_agent: str = None
):
    """Log an audit event to the database."""
    from src.database.models import AuditLog
    
    try:
        async with get_db_session() as session:
            audit_log = AuditLog.create_log(
                action=action,
                result=result,
                user_id=user_id,
                resource_id=resource_id,
                resource_type=resource_type,
                provider=provider,
                metadata=metadata,
                ip_address=ip_address,
                user_agent=user_agent
            )
            session.add(audit_log)
            await session.commit()
    except Exception as e:
        logger.error("Failed to log audit event", action=action, error=str(e))
        # Don't raise here to avoid breaking the main operation
