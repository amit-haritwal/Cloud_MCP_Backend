"""
API Router Configuration

This module configures and initializes all API routers for the Cloud MCP Control Platform.
"""

from fastapi import APIRouter

from .auth import auth_router
from .resources import resources_router
from .deployments import deployments_router
from .monitoring import monitoring_router

# Create main API router
api_router = APIRouter()

# Include all sub-routers with appropriate prefixes and tags
api_router.include_router(
    auth_router,
    prefix="/auth",
    tags=["Authentication"],
    responses={
        401: {"description": "Authentication failed"},
        403: {"description": "Insufficient permissions"}
    }
)

api_router.include_router(
    resources_router,
    prefix="/resources",
    tags=["Resources"],
    responses={
        401: {"description": "Authentication required"},
        403: {"description": "Insufficient permissions"},
        404: {"description": "Resource not found"}
    }
)

api_router.include_router(
    deployments_router,
    prefix="/deployments",
    tags=["Deployments"],
    responses={
        401: {"description": "Authentication required"},
        403: {"description": "Insufficient permissions"},
        404: {"description": "Deployment not found"}
    }
)

api_router.include_router(
    monitoring_router,
    prefix="/monitoring",
    tags=["Monitoring"],
    responses={
        401: {"description": "Authentication required"},
        403: {"description": "Insufficient permissions"},
        404: {"description": "Resource not found"}
    }
)

# Health check endpoint
@api_router.get("/health", tags=["Health"])
async def health_check():
    """
    Simple health check endpoint for load balancers and monitoring.
    """
    return {
        "status": "healthy",
        "service": "cloud-mcp-control-platform",
        "version": "1.0.0"
    }

# API information endpoint
@api_router.get("/info", tags=["Information"])
async def api_info():
    """
    Get API version and supported features.
    """
    return {
        "name": "Cloud MCP Control Platform API",
        "version": "1.0.0",
        "description": "Multi-cloud resource management platform with MCP protocol support",
        "supported_providers": ["aws", "gcp", "azure"],
        "features": {
            "authentication": "JWT with RBAC",
            "mcp_protocol": "1.0.0",
            "real_time_monitoring": True,
            "multi_cloud_support": True,
            "deployment_automation": True,
            "audit_logging": True
        },
        "endpoints": {
            "auth": "/api/auth",
            "resources": "/api/resources",
            "deployments": "/api/deployments",
            "monitoring": "/api/monitoring",
            "mcp": "/mcp"
        }
    }
