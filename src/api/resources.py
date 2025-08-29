"""
Resources API Routes

This module implements the API endpoints for cloud resource management,
including listing, creating, and managing cloud resources.
"""

from typing import List, Optional, Dict, Any
from datetime import datetime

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
resources_router = APIRouter()

# Cloud provider instances
providers = {
    "aws": AWSProvider(),
    "gcp": GCPProvider(),
    "azure": AzureProvider()
}


# Pydantic models
class ResourceFilter(BaseModel):
    provider: Optional[str] = None
    region: Optional[str] = None
    resource_type: Optional[str] = None
    status: Optional[str] = None
    tags: Optional[Dict[str, str]] = None


class ResourceResponse(BaseModel):
    id: str
    name: str
    provider: str
    resource_type: str
    region: str
    status: str
    config: Dict[str, Any]
    metadata: Dict[str, Any]
    tags: Dict[str, str]
    created_at: str
    updated_at: str
    last_checked: Optional[str] = None

    class Config:
        from_attributes = True


class ResourceCreate(BaseModel):
    provider: str
    resource_type: str
    region: str
    name: str
    config: Dict[str, Any]
    tags: Optional[Dict[str, str]] = None


class ResourceUpdate(BaseModel):
    name: Optional[str] = None
    tags: Optional[Dict[str, str]] = None
    config: Optional[Dict[str, Any]] = None


class LifecycleAction(BaseModel):
    action: str  # start, stop, restart, delete
    region: Optional[str] = None


class ResourceStatusResponse(BaseModel):
    resource_id: str
    status: str
    details: Dict[str, Any]
    last_updated: str


@resources_router.get("/", response_model=List[ResourceResponse])
@permission_checker.require_permission("read:resources")
async def list_resources(
    request: Request,
    provider: Optional[str] = Query(None, description="Filter by cloud provider"),
    region: Optional[str] = Query(None, description="Filter by region"),
    resource_type: Optional[str] = Query(None, description="Filter by resource type"),
    status: Optional[str] = Query(None, description="Filter by status"),
    limit: int = Query(100, ge=1, le=1000, description="Maximum number of resources to return"),
    offset: int = Query(0, ge=0, description="Number of resources to skip"),
    current_user: User = Depends(get_current_user)
):
    """
    List cloud resources with optional filtering.
    
    This endpoint provides a unified view of resources across all configured
    cloud providers with support for filtering and pagination.
    """
    try:
        logger.info(
            "Listing resources",
            user_id=current_user.id,
            provider=provider,
            region=region,
            resource_type=resource_type,
            status=status
        )
        
        # Build filters
        filters = {}
        if status:
            filters["status"] = status
        
        all_resources = []
        
        # If provider is specified, query only that provider
        if provider:
            if provider not in providers:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Unsupported provider: {provider}"
                )
            
            cloud_provider = providers[provider]
            if not cloud_provider.is_initialized:
                await cloud_provider.initialize()
            
            cloud_resources = await cloud_provider.list_resources(
                region=region,
                resource_type=resource_type,
                filters=filters
            )
            
            # Convert to database format
            for cloud_resource in cloud_resources:
                resource_dict = {
                    "id": cloud_resource.id,
                    "name": cloud_resource.name,
                    "provider": cloud_resource.provider,
                    "resource_type": cloud_resource.type,
                    "region": cloud_resource.region,
                    "status": cloud_resource.status,
                    "config": cloud_resource.metadata,
                    "metadata": cloud_resource.metadata,
                    "tags": cloud_resource.tags,
                    "created_at": cloud_resource.created_at.isoformat() if cloud_resource.created_at else datetime.utcnow().isoformat(),
                    "updated_at": cloud_resource.updated_at.isoformat() if cloud_resource.updated_at else datetime.utcnow().isoformat(),
                    "last_checked": datetime.utcnow().isoformat()
                }
                all_resources.append(resource_dict)
        else:
            # Query all providers
            for provider_name, cloud_provider in providers.items():
                try:
                    if not cloud_provider.is_initialized:
                        await cloud_provider.initialize()
                    
                    cloud_resources = await cloud_provider.list_resources(
                        region=region,
                        resource_type=resource_type,
                        filters=filters
                    )
                    
                    # Convert to database format
                    for cloud_resource in cloud_resources:
                        resource_dict = {
                            "id": cloud_resource.id,
                            "name": cloud_resource.name,
                            "provider": cloud_resource.provider,
                            "resource_type": cloud_resource.type,
                            "region": cloud_resource.region,
                            "status": cloud_resource.status,
                            "config": cloud_resource.metadata,
                            "metadata": cloud_resource.metadata,
                            "tags": cloud_resource.tags,
                            "created_at": cloud_resource.created_at.isoformat() if cloud_resource.created_at else datetime.utcnow().isoformat(),
                            "updated_at": cloud_resource.updated_at.isoformat() if cloud_resource.updated_at else datetime.utcnow().isoformat(),
                            "last_checked": datetime.utcnow().isoformat()
                        }
                        all_resources.append(resource_dict)
                        
                except Exception as e:
                    logger.warning(f"Failed to list resources from {provider_name}", error=str(e))
                    continue
        
        # Apply pagination
        total_resources = len(all_resources)
        paginated_resources = all_resources[offset:offset + limit]
        
        # Log audit event
        await log_audit_event(
            action="list_resources",
            result="success",
            user_id=current_user.id,
            metadata={
                "provider": provider,
                "region": region,
                "resource_type": resource_type,
                "total_found": total_resources,
                "returned": len(paginated_resources)
            },
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent")
        )
        
        return [ResourceResponse(**resource) for resource in paginated_resources]
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to list resources", user_id=current_user.id, error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list resources"
        )


@resources_router.post("/", response_model=ResourceResponse)
@permission_checker.require_permission("deploy:resources")
async def deploy_resource(
    request: Request,
    resource_data: ResourceCreate,
    current_user: User = Depends(get_current_user)
):
    """
    Deploy a new cloud resource.
    
    This endpoint initiates the deployment of a new resource in the specified
    cloud provider using the provided configuration.
    """
    try:
        logger.info(
            "Deploying resource",
            user_id=current_user.id,
            provider=resource_data.provider,
            resource_type=resource_data.resource_type,
            name=resource_data.name
        )
        
        # Validate provider
        if resource_data.provider not in providers:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported provider: {resource_data.provider}"
            )
        
        # Get cloud provider
        cloud_provider = providers[resource_data.provider]
        if not cloud_provider.is_initialized:
            await cloud_provider.initialize()
        
        # Deploy resource
        deployment_result = await cloud_provider.deploy_resource(
            resource_type=resource_data.resource_type,
            config=resource_data.config,
            region=resource_data.region,
            name=resource_data.name
        )
        
        # Create resource record in database
        async with get_db_session() as session:
            new_resource = Resource(
                id=deployment_result.resource_id or deployment_result.deployment_id,
                name=resource_data.name,
                provider=resource_data.provider,
                resource_type=resource_data.resource_type,
                region=resource_data.region,
                status=deployment_result.status,
                config=resource_data.config,
                metadata=deployment_result.outputs,
                tags=resource_data.tags or {},
                created_by=current_user.id
            )
            
            session.add(new_resource)
            await session.commit()
            await session.refresh(new_resource)
        
        # Log audit event
        await log_audit_event(
            action="deploy_resource",
            result="success",
            user_id=current_user.id,
            resource_id=new_resource.id,
            resource_type=resource_data.resource_type,
            provider=resource_data.provider,
            metadata={
                "deployment_id": deployment_result.deployment_id,
                "name": resource_data.name,
                "region": resource_data.region
            },
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent")
        )
        
        logger.info(
            "Resource deployed successfully",
            user_id=current_user.id,
            resource_id=new_resource.id,
            deployment_id=deployment_result.deployment_id
        )
        
        return ResourceResponse(
            id=new_resource.id,
            name=new_resource.name,
            provider=new_resource.provider,
            resource_type=new_resource.resource_type,
            region=new_resource.region,
            status=new_resource.status,
            config=new_resource.config,
            metadata=new_resource.metadata,
            tags=new_resource.tags,
            created_at=new_resource.created_at.isoformat(),
            updated_at=new_resource.updated_at.isoformat()
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to deploy resource", user_id=current_user.id, error=str(e))
        
        # Log failed deployment
        await log_audit_event(
            action="deploy_resource",
            result="error",
            user_id=current_user.id,
            resource_type=resource_data.resource_type,
            provider=resource_data.provider,
            metadata={
                "name": resource_data.name,
                "error": str(e)
            },
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent")
        )
        
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to deploy resource: {str(e)}"
        )


@resources_router.get("/{resource_id}", response_model=ResourceResponse)
@permission_checker.require_permission("read:resources")
async def get_resource(
    request: Request,
    resource_id: str,
    current_user: User = Depends(get_current_user)
):
    """
    Get detailed information about a specific resource.
    """
    try:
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
        
        return ResourceResponse(
            id=resource.id,
            name=resource.name,
            provider=resource.provider,
            resource_type=resource.resource_type,
            region=resource.region,
            status=resource.status,
            config=resource.config,
            metadata=resource.metadata,
            tags=resource.tags,
            created_at=resource.created_at.isoformat(),
            updated_at=resource.updated_at.isoformat(),
            last_checked=resource.last_checked.isoformat() if resource.last_checked else None
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to get resource", resource_id=resource_id, error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get resource"
        )


@resources_router.post("/{resource_id}/lifecycle")
@permission_checker.require_permission("write:resources")
async def manage_resource_lifecycle(
    request: Request,
    resource_id: str,
    action_data: LifecycleAction,
    current_user: User = Depends(get_current_user)
):
    """
    Manage resource lifecycle (start, stop, restart, delete).
    """
    try:
        logger.info(
            "Managing resource lifecycle",
            user_id=current_user.id,
            resource_id=resource_id,
            action=action_data.action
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
        
        # Get cloud provider
        cloud_provider = providers.get(resource.provider)
        if not cloud_provider:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported provider: {resource.provider}"
            )
        
        if not cloud_provider.is_initialized:
            await cloud_provider.initialize()
        
        # Execute lifecycle action
        lifecycle_result = await cloud_provider.manage_lifecycle(
            resource_id=resource_id,
            action=action_data.action,
            region=action_data.region or resource.region
        )
        
        # Update resource status in database
        async with get_db_session() as session:
            from sqlalchemy import select
            
            result = await session.execute(
                select(Resource).where(Resource.id == resource_id)
            )
            db_resource = result.scalar_one()
            db_resource.update_status(lifecycle_result.status)
            await session.commit()
        
        # Log audit event
        await log_audit_event(
            action=f"lifecycle_{action_data.action}",
            result="success",
            user_id=current_user.id,
            resource_id=resource_id,
            resource_type=resource.resource_type,
            provider=resource.provider,
            metadata={
                "action": action_data.action,
                "new_status": lifecycle_result.status,
                "message": lifecycle_result.message
            },
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent")
        )
        
        logger.info(
            "Resource lifecycle managed successfully",
            user_id=current_user.id,
            resource_id=resource_id,
            action=action_data.action,
            new_status=lifecycle_result.status
        )
        
        return {
            "message": lifecycle_result.message,
            "status": lifecycle_result.status,
            "action": action_data.action,
            "resource_id": resource_id
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            "Failed to manage resource lifecycle",
            user_id=current_user.id,
            resource_id=resource_id,
            action=action_data.action,
            error=str(e)
        )
        
        # Log failed action
        await log_audit_event(
            action=f"lifecycle_{action_data.action}",
            result="error",
            user_id=current_user.id,
            resource_id=resource_id,
            metadata={
                "action": action_data.action,
                "error": str(e)
            },
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent")
        )
        
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to {action_data.action} resource: {str(e)}"
        )


@resources_router.get("/{resource_id}/status", response_model=ResourceStatusResponse)
@permission_checker.require_permission("read:resources")
async def get_resource_status(
    request: Request,
    resource_id: str,
    include_metrics: bool = Query(False, description="Include performance metrics"),
    current_user: User = Depends(get_current_user)
):
    """
    Get real-time status and metrics for a resource.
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
                detail=f"Unsupported provider: {resource.provider}"
            )
        
        if not cloud_provider.is_initialized:
            await cloud_provider.initialize()
        
        # Get resource status from cloud provider
        status_details = await cloud_provider.get_resource_status(
            resource_id=resource_id,
            region=resource.region,
            include_metrics=include_metrics
        )
        
        # Update resource in database with latest status
        async with get_db_session() as session:
            from sqlalchemy import select
            
            result = await session.execute(
                select(Resource).where(Resource.id == resource_id)
            )
            db_resource = result.scalar_one()
            if "status" in status_details:
                db_resource.update_status(status_details["status"])
            db_resource.metadata.update(status_details)
            await session.commit()
        
        return ResourceStatusResponse(
            resource_id=resource_id,
            status=status_details.get("status", "unknown"),
            details=status_details,
            last_updated=datetime.utcnow().isoformat()
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to get resource status", resource_id=resource_id, error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get resource status"
        )


@resources_router.put("/{resource_id}", response_model=ResourceResponse)
@permission_checker.require_permission("write:resources")
async def update_resource(
    request: Request,
    resource_id: str,
    update_data: ResourceUpdate,
    current_user: User = Depends(get_current_user)
):
    """
    Update resource metadata (name, tags, config).
    """
    try:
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
            
            # Update fields
            if update_data.name is not None:
                resource.name = update_data.name
            
            if update_data.tags is not None:
                resource.tags = update_data.tags
            
            if update_data.config is not None:
                resource.config.update(update_data.config)
            
            await session.commit()
            await session.refresh(resource)
        
        # Log audit event
        await log_audit_event(
            action="update_resource",
            result="success",
            user_id=current_user.id,
            resource_id=resource_id,
            resource_type=resource.resource_type,
            provider=resource.provider,
            metadata={
                "updated_fields": {
                    "name": update_data.name,
                    "tags": update_data.tags,
                    "config_updated": update_data.config is not None
                }
            },
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent")
        )
        
        return ResourceResponse(
            id=resource.id,
            name=resource.name,
            provider=resource.provider,
            resource_type=resource.resource_type,
            region=resource.region,
            status=resource.status,
            config=resource.config,
            metadata=resource.metadata,
            tags=resource.tags,
            created_at=resource.created_at.isoformat(),
            updated_at=resource.updated_at.isoformat(),
            last_checked=resource.last_checked.isoformat() if resource.last_checked else None
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to update resource", resource_id=resource_id, error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update resource"
        )


@resources_router.delete("/{resource_id}")
@permission_checker.require_permission("delete:resources")
async def delete_resource(
    request: Request,
    resource_id: str,
    force: bool = Query(False, description="Force delete even if cloud deletion fails"),
    current_user: User = Depends(get_current_user)
):
    """
    Delete a resource from both cloud provider and database.
    """
    try:
        logger.info(
            "Deleting resource",
            user_id=current_user.id,
            resource_id=resource_id,
            force=force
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
        
        # Try to delete from cloud provider
        cloud_deletion_success = False
        cloud_error = None
        
        try:
            cloud_provider = providers.get(resource.provider)
            if cloud_provider and cloud_provider.is_initialized:
                lifecycle_result = await cloud_provider.manage_lifecycle(
                    resource_id=resource_id,
                    action="delete",
                    region=resource.region
                )
                cloud_deletion_success = True
                logger.info("Resource deleted from cloud", resource_id=resource_id)
            else:
                cloud_error = f"Provider {resource.provider} not available"
        except Exception as e:
            cloud_error = str(e)
            logger.warning("Failed to delete resource from cloud", resource_id=resource_id, error=str(e))
        
        # Delete from database if cloud deletion succeeded or force is True
        if cloud_deletion_success or force:
            async with get_db_session() as session:
                from sqlalchemy import select
                
                result = await session.execute(
                    select(Resource).where(Resource.id == resource_id)
                )
                db_resource = result.scalar_one()
                await session.delete(db_resource)
                await session.commit()
                
                logger.info("Resource deleted from database", resource_id=resource_id)
        elif not force:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Failed to delete resource from cloud: {cloud_error}. Use force=true to delete from database anyway."
            )
        
        # Log audit event
        await log_audit_event(
            action="delete_resource",
            result="success" if cloud_deletion_success else "partial",
            user_id=current_user.id,
            resource_id=resource_id,
            resource_type=resource.resource_type,
            provider=resource.provider,
            metadata={
                "cloud_deletion_success": cloud_deletion_success,
                "cloud_error": cloud_error,
                "force": force
            },
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent")
        )
        
        return {
            "message": "Resource deleted successfully",
            "resource_id": resource_id,
            "cloud_deletion_success": cloud_deletion_success,
            "cloud_error": cloud_error if not cloud_deletion_success else None
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to delete resource", resource_id=resource_id, error=str(e))
        
        # Log failed deletion
        await log_audit_event(
            action="delete_resource",
            result="error",
            user_id=current_user.id,
            resource_id=resource_id,
            metadata={"error": str(e)},
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent")
        )
        
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to delete resource: {str(e)}"
        )
