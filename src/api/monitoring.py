"""
Monitoring API Routes

This module implements the API endpoints for real-time monitoring,
metrics collection, and alerting for cloud resources.
"""

from typing import List, Optional, Dict, Any
from datetime import datetime, timedelta
from enum import Enum

from fastapi import APIRouter, Depends, HTTPException, status, Request, Query
from pydantic import BaseModel
import structlog

from src.api.auth import get_current_user
from src.database.models import User, Resource
from src.database.connection import get_db_session, log_audit_event
from src.cloud_providers.aws_provider import AWSProvider
from src.cloud_providers.gcp_provider import GCPProvider
from src.cloud_providers.azure_provider import AzureProvider
from src.security.middleware import permission_checker

logger = structlog.get_logger(__name__)

# Create router
monitoring_router = APIRouter()

# Cloud provider instances
providers = {
    "aws": AWSProvider(),
    "gcp": GCPProvider(),
    "azure": AzureProvider()
}


class MetricType(str, Enum):
    CPU_UTILIZATION = "cpu_utilization"
    MEMORY_UTILIZATION = "memory_utilization"
    DISK_UTILIZATION = "disk_utilization"
    NETWORK_IN = "network_in"
    NETWORK_OUT = "network_out"
    REQUEST_COUNT = "request_count"
    ERROR_RATE = "error_rate"
    RESPONSE_TIME = "response_time"
    CUSTOM = "custom"


class AlertSeverity(str, Enum):
    CRITICAL = "critical"
    WARNING = "warning"
    INFO = "info"


# Pydantic models
class MetricDataPoint(BaseModel):
    timestamp: str
    value: float
    unit: str
    dimensions: Dict[str, str]


class MetricResponse(BaseModel):
    metric_name: str
    metric_type: str
    resource_id: str
    data_points: List[MetricDataPoint]
    start_time: str
    end_time: str
    aggregation: str


class AlertRule(BaseModel):
    name: str
    description: Optional[str] = None
    resource_id: str
    metric_type: str
    threshold: float
    comparison: str  # greater_than, less_than, equal_to
    duration_minutes: int
    severity: AlertSeverity
    enabled: bool = True
    notification_channels: List[str] = []


class AlertResponse(BaseModel):
    id: str
    name: str
    description: Optional[str] = None
    resource_id: str
    metric_type: str
    threshold: float
    comparison: str
    duration_minutes: int
    severity: str
    enabled: bool
    notification_channels: List[str]
    created_at: str
    updated_at: str
    last_triggered: Optional[str] = None
    trigger_count: int = 0

    class Config:
        from_attributes = True


class AlertEvent(BaseModel):
    id: str
    alert_rule_id: str
    resource_id: str
    metric_type: str
    current_value: float
    threshold: float
    severity: str
    message: str
    triggered_at: str
    resolved_at: Optional[str] = None
    status: str  # triggered, resolved, acknowledged


class HealthCheckResponse(BaseModel):
    resource_id: str
    status: str  # healthy, unhealthy, unknown
    checks: List[Dict[str, Any]]
    last_check: str
    uptime_percentage: Optional[float] = None


@monitoring_router.get("/metrics/{resource_id}", response_model=List[MetricResponse])
@permission_checker.require_permission("read:monitoring")
async def get_resource_metrics(
    request: Request,
    resource_id: str,
    metric_types: Optional[List[str]] = Query(None, description="Specific metrics to retrieve"),
    start_time: Optional[str] = Query(None, description="Start time (ISO format)"),
    end_time: Optional[str] = Query(None, description="End time (ISO format)"),
    aggregation: str = Query("average", description="Aggregation method"),
    resolution: int = Query(300, description="Resolution in seconds"),
    current_user: User = Depends(get_current_user)
):
    """
    Get metrics for a specific resource.
    """
    try:
        logger.info(
            "Getting resource metrics",
            user_id=current_user.id,
            resource_id=resource_id,
            metric_types=metric_types
        )
        
        # Get resource from database
        async with get_db_session() as session:
            from sqlalchemy import select
            
            result = await session.execute(
                select(Resource).where(Resource.id == resource_id)
            )
            resource = result.scalar_one_or_none()
            
            if not resource:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Resource not found"
                )
        
        # Set default time range if not provided
        if not end_time:
            end_time = datetime.utcnow().isoformat()
        if not start_time:
            start_time = (datetime.utcnow() - timedelta(hours=1)).isoformat()
        
        # Get cloud provider
        cloud_provider = providers.get(resource.provider)
        if not cloud_provider:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Provider {resource.provider} not available"
            )
        
        if not cloud_provider.is_initialized:
            await cloud_provider.initialize()
        
        # Get metrics from cloud provider
        try:
            metrics_data = await cloud_provider.get_resource_metrics(
                resource_id=resource_id,
                metric_types=metric_types,
                start_time=start_time,
                end_time=end_time,
                aggregation=aggregation,
                resolution=resolution,
                region=resource.region
            )
            
            # Convert to response format
            metric_responses = []
            for metric_name, metric_data in metrics_data.items():
                data_points = []
                for data_point in metric_data.get("data_points", []):
                    data_points.append(MetricDataPoint(
                        timestamp=data_point["timestamp"],
                        value=data_point["value"],
                        unit=data_point.get("unit", ""),
                        dimensions=data_point.get("dimensions", {})
                    ))
                
                metric_response = MetricResponse(
                    metric_name=metric_name,
                    metric_type=metric_data.get("type", "custom"),
                    resource_id=resource_id,
                    data_points=data_points,
                    start_time=start_time,
                    end_time=end_time,
                    aggregation=aggregation
                )
                metric_responses.append(metric_response)
            
            return metric_responses
            
        except Exception as e:
            logger.error("Failed to get metrics from cloud provider", error=str(e))
            # Return empty metrics if provider fails
            return []
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to get resource metrics", resource_id=resource_id, error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get resource metrics"
        )


@monitoring_router.get("/health/{resource_id}", response_model=HealthCheckResponse)
@permission_checker.require_permission("read:monitoring")
async def get_resource_health(
    request: Request,
    resource_id: str,
    current_user: User = Depends(get_current_user)
):
    """
    Get health status for a specific resource.
    """
    try:
        # Get resource from database
        async with get_db_session() as session:
            from sqlalchemy import select
            
            result = await session.execute(
                select(Resource).where(Resource.id == resource_id)
            )
            resource = result.scalar_one_or_none()
            
            if not resource:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Resource not found"
                )
        
        # Get cloud provider
        cloud_provider = providers.get(resource.provider)
        if not cloud_provider:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Provider {resource.provider} not available"
            )
        
        if not cloud_provider.is_initialized:
            await cloud_provider.initialize()
        
        # Get health status from cloud provider
        health_data = await cloud_provider.get_resource_health(
            resource_id=resource_id,
            region=resource.region
        )
        
        return HealthCheckResponse(
            resource_id=resource_id,
            status=health_data.get("status", "unknown"),
            checks=health_data.get("checks", []),
            last_check=health_data.get("last_check", datetime.utcnow().isoformat()),
            uptime_percentage=health_data.get("uptime_percentage")
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to get resource health", resource_id=resource_id, error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get resource health"
        )


@monitoring_router.get("/dashboard", response_model=Dict[str, Any])
@permission_checker.require_permission("read:monitoring")
async def get_monitoring_dashboard(
    request: Request,
    current_user: User = Depends(get_current_user)
):
    """
    Get aggregated monitoring dashboard data.
    """
    try:
        logger.info("Getting monitoring dashboard", user_id=current_user.id)
        
        # Get all user's resources
        async with get_db_session() as session:
            from sqlalchemy import select
            
            result = await session.execute(
                select(Resource)
            )
            resources = result.scalars().all()
        
        dashboard_data = {
            "total_resources": len(resources),
            "resources_by_provider": {},
            "resources_by_status": {},
            "recent_deployments": [],
            "active_alerts": [],
            "resource_health": {},
            "system_metrics": {}
        }
        
        # Aggregate resource statistics
        for resource in resources:
            # Count by provider
            provider = resource.provider
            dashboard_data["resources_by_provider"][provider] = \
                dashboard_data["resources_by_provider"].get(provider, 0) + 1
            
            # Count by status
            status = resource.status
            dashboard_data["resources_by_status"][status] = \
                dashboard_data["resources_by_status"].get(status, 0) + 1
        
        # Get recent deployments
        async with get_db_session() as session:
            from sqlalchemy import select
            from src.database.models import Deployment
            
            recent_deployments_query = select(Deployment).order_by(
                Deployment.created_at.desc()
            ).limit(5)
            
            result = await session.execute(recent_deployments_query)
            recent_deployments = result.scalars().all()
            
            for deployment in recent_deployments:
                dashboard_data["recent_deployments"].append({
                    "id": deployment.id,
                    "name": deployment.name,
                    "status": deployment.status,
                    "provider": deployment.provider,
                    "created_at": deployment.created_at.isoformat()
                })
        
        # Get resource health summary (sample a few resources)
        sample_resources = resources[:10]  # Sample first 10 resources
        for resource in sample_resources:
            try:
                cloud_provider = providers.get(resource.provider)
                if cloud_provider and cloud_provider.is_initialized:
                    health_data = await cloud_provider.get_resource_health(
                        resource_id=resource.id,
                        region=resource.region
                    )
                    dashboard_data["resource_health"][resource.id] = {
                        "status": health_data.get("status", "unknown"),
                        "name": resource.name,
                        "provider": resource.provider
                    }
            except Exception as e:
                logger.warning(f"Failed to get health for resource {resource.id}", error=str(e))
                dashboard_data["resource_health"][resource.id] = {
                    "status": "unknown",
                    "name": resource.name,
                    "provider": resource.provider
                }
        
        # Add system-level metrics
        dashboard_data["system_metrics"] = {
            "healthy_resources": len([
                r for r in dashboard_data["resource_health"].values() 
                if r["status"] == "healthy"
            ]),
            "unhealthy_resources": len([
                r for r in dashboard_data["resource_health"].values() 
                if r["status"] == "unhealthy"
            ]),
            "last_updated": datetime.utcnow().isoformat()
        }
        
        return dashboard_data
        
    except Exception as e:
        logger.error("Failed to get monitoring dashboard", user_id=current_user.id, error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get monitoring dashboard"
        )


@monitoring_router.post("/alerts", response_model=AlertResponse)
@permission_checker.require_permission("write:monitoring")
async def create_alert_rule(
    request: Request,
    alert_data: AlertRule,
    current_user: User = Depends(get_current_user)
):
    """
    Create a new alert rule.
    """
    try:
        logger.info(
            "Creating alert rule",
            user_id=current_user.id,
            name=alert_data.name,
            resource_id=alert_data.resource_id
        )
        
        # Verify resource exists
        async with get_db_session() as session:
            from sqlalchemy import select
            
            result = await session.execute(
                select(Resource).where(Resource.id == alert_data.resource_id)
            )
            resource = result.scalar_one_or_none()
            
            if not resource:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Resource not found"
                )
        
        # Create alert rule in database (we'll add Alert model in next iteration)
        # For now, return a mock response
        alert_id = f"alert_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}"
        
        # Log audit event
        await log_audit_event(
            action="create_alert_rule",
            result="success",
            user_id=current_user.id,
            resource_id=alert_data.resource_id,
            metadata={
                "alert_name": alert_data.name,
                "metric_type": alert_data.metric_type,
                "threshold": alert_data.threshold
            },
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent")
        )
        
        return AlertResponse(
            id=alert_id,
            name=alert_data.name,
            description=alert_data.description,
            resource_id=alert_data.resource_id,
            metric_type=alert_data.metric_type,
            threshold=alert_data.threshold,
            comparison=alert_data.comparison,
            duration_minutes=alert_data.duration_minutes,
            severity=alert_data.severity,
            enabled=alert_data.enabled,
            notification_channels=alert_data.notification_channels,
            created_at=datetime.utcnow().isoformat(),
            updated_at=datetime.utcnow().isoformat(),
            trigger_count=0
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to create alert rule", user_id=current_user.id, error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create alert rule"
        )


@monitoring_router.get("/alerts", response_model=List[AlertResponse])
@permission_checker.require_permission("read:monitoring")
async def list_alert_rules(
    request: Request,
    resource_id: Optional[str] = Query(None, description="Filter by resource ID"),
    enabled_only: bool = Query(False, description="Show only enabled alerts"),
    current_user: User = Depends(get_current_user)
):
    """
    List alert rules with optional filtering.
    """
    try:
        # For now, return empty list (we'll implement proper alert storage later)
        return []
        
    except Exception as e:
        logger.error("Failed to list alert rules", user_id=current_user.id, error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list alert rules"
        )


@monitoring_router.get("/events", response_model=List[AlertEvent])
@permission_checker.require_permission("read:monitoring")
async def list_alert_events(
    request: Request,
    resource_id: Optional[str] = Query(None, description="Filter by resource ID"),
    severity: Optional[str] = Query(None, description="Filter by severity"),
    status: Optional[str] = Query(None, description="Filter by status"),
    limit: int = Query(50, ge=1, le=500, description="Maximum number of events"),
    current_user: User = Depends(get_current_user)
):
    """
    List recent alert events.
    """
    try:
        # For now, return empty list (we'll implement proper event storage later)
        return []
        
    except Exception as e:
        logger.error("Failed to list alert events", user_id=current_user.id, error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list alert events"
        )


@monitoring_router.get("/providers/{provider}/status")
@permission_checker.require_permission("read:monitoring")
async def get_provider_status(
    request: Request,
    provider: str,
    current_user: User = Depends(get_current_user)
):
    """
    Get status and health of a cloud provider connection.
    """
    try:
        if provider not in providers:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported provider: {provider}"
            )
        
        cloud_provider = providers[provider]
        
        # Check provider status
        status_data = {
            "provider": provider,
            "initialized": cloud_provider.is_initialized,
            "last_check": datetime.utcnow().isoformat(),
            "status": "unknown",
            "regions": [],
            "services": {},
            "errors": []
        }
        
        try:
            if not cloud_provider.is_initialized:
                await cloud_provider.initialize()
            
            # Get provider-specific status
            provider_status = await cloud_provider.get_provider_status()
            status_data.update(provider_status)
            status_data["status"] = "healthy"
            
        except Exception as e:
            status_data["status"] = "unhealthy"
            status_data["errors"].append(str(e))
            logger.warning(f"Provider {provider} health check failed", error=str(e))
        
        return status_data
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to get provider status", provider=provider, error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get provider status"
        )


@monitoring_router.get("/regions/{provider}", response_model=List[Dict[str, Any]])
@permission_checker.require_permission("read:monitoring")
async def list_provider_regions(
    request: Request,
    provider: str,
    current_user: User = Depends(get_current_user)
):
    """
    List available regions for a cloud provider.
    """
    try:
        if provider not in providers:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported provider: {provider}"
            )
        
        cloud_provider = providers[provider]
        if not cloud_provider.is_initialized:
            await cloud_provider.initialize()
        
        regions = await cloud_provider.list_regions()
        
        return [
            {
                "name": region["name"],
                "display_name": region.get("display_name", region["name"]),
                "available": region.get("available", True),
                "services": region.get("services", [])
            }
            for region in regions
        ]
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to list provider regions", provider=provider, error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list provider regions"
        )
