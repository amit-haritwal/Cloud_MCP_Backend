"""
Cloud MCP Control Platform - Main Application Entry Point

This module serves as the main entry point for the Cloud MCP Control Platform,
implementing both MCP protocol support and REST API endpoints for cloud resource management.
"""

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from typing import List

import structlog
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from prometheus_client import make_asgi_app
import uvicorn

from src.api.auth import auth_router
from src.api.resources import resources_router
from src.api.deployments import deployments_router
from src.api.monitoring import monitoring_router
from src.mcp_server import CloudMCPServer
from src.database.connection import init_database
from src.security.middleware import SecurityMiddleware
from src.config import settings

# Configure structured logging
structlog.configure(
    processors=[
        structlog.stdlib.filter_by_level,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.UnicodeDecoder(),
        structlog.processors.JSONRenderer()
    ],
    context_class=dict,
    logger_factory=structlog.stdlib.LoggerFactory(),
    wrapper_class=structlog.stdlib.BoundLogger,
    cache_logger_on_first_use=True,
)

logger = structlog.get_logger()

# Global MCP server instance
mcp_server: CloudMCPServer = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan manager for startup and shutdown events."""
    global mcp_server
    
    # Startup
    logger.info("Starting Cloud MCP Control Platform")
    
    # Initialize database
    await init_database()
    logger.info("Database initialized")
    
    # Initialize MCP server
    mcp_server = CloudMCPServer()
    await mcp_server.initialize()
    logger.info("MCP server initialized")
    
    # Start MCP server in background
    mcp_task = asyncio.create_task(mcp_server.start_server())
    logger.info("MCP server started", port=settings.MCP_PORT)
    
    yield
    
    # Shutdown
    logger.info("Shutting down Cloud MCP Control Platform")
    
    if mcp_server:
        await mcp_server.shutdown()
        mcp_task.cancel()
        try:
            await mcp_task
        except asyncio.CancelledError:
            pass
    
    logger.info("Shutdown complete")


# Create FastAPI application
app = FastAPI(
    title="Cloud MCP Control Platform",
    description="Unified cloud resource management through MCP protocol and REST API",
    version="1.0.0",
    docs_url="/api/docs" if settings.DEBUG else None,
    redoc_url="/api/redoc" if settings.DEBUG else None,
    lifespan=lifespan
)

# Add security middleware
app.add_middleware(SecurityMiddleware)

# Add CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

# Add trusted host middleware for production
if not settings.DEBUG:
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=settings.ALLOWED_HOSTS
    )

# Include API routers
app.include_router(auth_router, prefix="/api/v1/auth", tags=["authentication"])
app.include_router(resources_router, prefix="/api/v1/resources", tags=["resources"])
app.include_router(deployments_router, prefix="/api/v1/deployments", tags=["deployments"])
app.include_router(monitoring_router, prefix="/api/v1/monitoring", tags=["monitoring"])

# Add Prometheus metrics endpoint
metrics_app = make_asgi_app()
app.mount("/metrics", metrics_app)


@app.get("/")
async def root():
    """Root endpoint providing basic API information."""
    return {
        "name": "Cloud MCP Control Platform",
        "version": "1.0.0",
        "status": "operational",
        "mcp_port": settings.MCP_PORT,
        "docs": "/api/docs" if settings.DEBUG else None
    }


@app.get("/health")
async def health_check():
    """Health check endpoint for load balancers and monitoring."""
    global mcp_server
    
    health_status = {
        "status": "healthy",
        "timestamp": structlog.processors.TimeStamper(fmt="iso")._stamper(),
        "services": {
            "api": "healthy",
            "mcp_server": "healthy" if mcp_server and mcp_server.is_running else "unhealthy",
            "database": "healthy"  # TODO: Add database health check
        }
    }
    
    # Check if any service is unhealthy
    if any(status == "unhealthy" for status in health_status["services"].values()):
        health_status["status"] = "unhealthy"
        raise HTTPException(status_code=503, detail=health_status)
    
    return health_status


@app.get("/api/v1/mcp/status")
async def mcp_status():
    """Get MCP server status and connection information."""
    global mcp_server
    
    if not mcp_server:
        raise HTTPException(status_code=503, detail="MCP server not initialized")
    
    return {
        "running": mcp_server.is_running,
        "port": settings.MCP_PORT,
        "active_connections": mcp_server.get_connection_count(),
        "registered_tools": len(mcp_server.get_available_tools()),
        "supported_providers": ["aws", "gcp", "azure"]
    }


if __name__ == "__main__":
    # Configure logging for development
    logging.basicConfig(
        level=logging.INFO if settings.DEBUG else logging.WARNING,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
    )
    
    # Run the application
    uvicorn.run(
        "main:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=settings.DEBUG,
        workers=1 if settings.DEBUG else settings.WORKERS,
        log_level="info" if settings.DEBUG else "warning"
    )
