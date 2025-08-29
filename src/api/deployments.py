"""
Deployments API Routes

This module implements the API endpoints for managing deployment workflows,
tracking deployment status, and handling deployment history.
"""

from typing import List, Optional, Dict, Any
from datetime import datetime, timedelta
from enum import Enum

from fastapi import APIRouter, Depends, HTTPException, status, Request, Query
from pydantic import BaseModel
import structlog

from src.api.auth import get_current_user
from src.database.models import User, Deployment, Resource
from src.database.connection import get_db_session, log_audit_event
from src.cloud_providers.aws_provider import AWSProvider
from src.cloud_providers.gcp_provider import GCPProvider
from src.cloud_providers.azure_provider import AzureProvider
from src.security.middleware import permission_checker

logger = structlog.get_logger(__name__)

# Create router
deployments_router = APIRouter()

# Cloud provider instances
providers = {
    "aws": AWSProvider(),
    "gcp": GCPProvider(),
    "azure": AzureProvider()
}


class DeploymentStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"


# Pydantic models
class DeploymentCreate(BaseModel):
    name: str
    description: Optional[str] = None
    provider: str
    region: str
    template_type: str  # terraform, cloudformation, arm, etc.
    template_content: str
    parameters: Optional[Dict[str, Any]] = None
    tags: Optional[Dict[str, str]] = None
    timeout_minutes: Optional[int] = 60


class DeploymentResponse(BaseModel):
    id: str
    name: str
    description: Optional[str] = None
    status: str
    provider: str
    region: str
    template_type: str
    parameters: Dict[str, Any]
    outputs: Dict[str, Any]
    resources_created: List[str]
    tags: Dict[str, str]
    created_at: str
    updated_at: str
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    error_message: Optional[str] = None
    timeout_minutes: int
    created_by: str

    class Config:
        from_attributes = True


class DeploymentStatusResponse(BaseModel):
    deployment_id: str
    status: str
    progress_percentage: Optional[int] = None
    current_step: Optional[str] = None
    resources_created: List[str]
    outputs: Dict[str, Any]
    error_message: Optional[str] = None
    last_updated: str


class DeploymentOperation(BaseModel):
    operation: str  # cancel, retry, destroy
    reason: Optional[str] = None


class DeploymentTemplate(BaseModel):
    name: str
    description: str
    provider: str
    template_type: str
    template_content: str
    parameters_schema: Dict[str, Any]
    tags: Optional[Dict[str, str]] = None


@deployments_router.get("/", response_model=List[DeploymentResponse])
@permission_checker.require_permission("read:deployments")
async def list_deployments(
    request: Request,
    status_filter: Optional[str] = Query(None, description="Filter by deployment status"),
    provider: Optional[str] = Query(None, description="Filter by cloud provider"),
    limit: int = Query(50, ge=1, le=500, description="Maximum number of deployments to return"),
    offset: int = Query(0, ge=0, description="Number of deployments to skip"),
    days_back: int = Query(30, ge=1, le=365, description="Number of days to look back"),
    current_user: User = Depends(get_current_user)
):
    """
    List deployments with optional filtering and pagination.
    """
    try:
        logger.info(
            "Listing deployments",
            user_id=current_user.id,
            status_filter=status_filter,
            provider=provider,
            days_back=days_back
        )
        
        async with get_db_session() as session:
            from sqlalchemy import select, and_
            
            # Build query
            query = select(Deployment)
            
            # Apply filters
            filters = []
            
            if status_filter:
                filters.append(Deployment.status == status_filter)
            
            if provider:
                filters.append(Deployment.provider == provider)
            
            # Date filter
            cutoff_date = datetime.utcnow() - timedelta(days=days_back)
            filters.append(Deployment.created_at >= cutoff_date)
            
            if filters:
                query = query.where(and_(*filters))
            
            # Order by creation time descending
            query = query.order_by(Deployment.created_at.desc())
            
            # Apply pagination
            query = query.offset(offset).limit(limit)
            
            result = await session.execute(query)
            deployments = result.scalars().all()
        
        # Convert to response format
        deployment_responses = []
        for deployment in deployments:
            deployment_response = DeploymentResponse(
                id=deployment.id,
                name=deployment.name,
                description=deployment.description,
                status=deployment.status,
                provider=deployment.provider,
                region=deployment.region,
                template_type=deployment.template_type,
                parameters=deployment.parameters,
                outputs=deployment.outputs,
                resources_created=deployment.resources_created,
                tags=deployment.tags,
                created_at=deployment.created_at.isoformat(),
                updated_at=deployment.updated_at.isoformat(),
                started_at=deployment.started_at.isoformat() if deployment.started_at else None,
                completed_at=deployment.completed_at.isoformat() if deployment.completed_at else None,
                error_message=deployment.error_message,
                timeout_minutes=deployment.timeout_minutes,
                created_by=str(deployment.created_by)
            )
            deployment_responses.append(deployment_response)
        
        # Log audit event
        await log_audit_event(
            action="list_deployments",
            result="success",
            user_id=current_user.id,
            metadata={
                "status_filter": status_filter,
                "provider": provider,
                "total_found": len(deployment_responses)
            },
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent")
        )
        
        return deployment_responses
        
    except Exception as e:
        logger.error("Failed to list deployments", user_id=current_user.id, error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list deployments"
        )


@deployments_router.post("/", response_model=DeploymentResponse)
@permission_checker.require_permission("create:deployments")
async def create_deployment(
    request: Request,
    deployment_data: DeploymentCreate,
    current_user: User = Depends(get_current_user)
):
    """
    Create and start a new deployment.
    """
    try:
        logger.info(
            "Creating deployment",
            user_id=current_user.id,
            name=deployment_data.name,
            provider=deployment_data.provider,
            template_type=deployment_data.template_type
        )
        
        # Validate provider
        if deployment_data.provider not in providers:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported provider: {deployment_data.provider}"
            )
        
        # Create deployment record
        async with get_db_session() as session:
            new_deployment = Deployment(
                name=deployment_data.name,
                description=deployment_data.description,
                status=DeploymentStatus.PENDING,
                provider=deployment_data.provider,
                region=deployment_data.region,
                template_type=deployment_data.template_type,
                template_content=deployment_data.template_content,
                parameters=deployment_data.parameters or {},
                outputs={},
                resources_created=[],
                tags=deployment_data.tags or {},
                timeout_minutes=deployment_data.timeout_minutes or 60,
                created_by=current_user.id
            )
            
            session.add(new_deployment)
            await session.commit()
            await session.refresh(new_deployment)
        
        # Start deployment asynchronously
        try:
            cloud_provider = providers[deployment_data.provider]
            if not cloud_provider.is_initialized:
                await cloud_provider.initialize()
            
            # Update status to running
            async with get_db_session() as session:
                from sqlalchemy import select
                
                result = await session.execute(
                    select(Deployment).where(Deployment.id == new_deployment.id)
                )
                deployment = result.scalar_one()
                deployment.start_deployment()
                await session.commit()
            
            # Execute deployment (this would typically be done asynchronously)
            deployment_result = await cloud_provider.deploy_template(
                template_type=deployment_data.template_type,
                template_content=deployment_data.template_content,
                parameters=deployment_data.parameters or {},
                region=deployment_data.region,
                deployment_name=deployment_data.name
            )
            
            # Update deployment with results
            async with get_db_session() as session:
                from sqlalchemy import select
                
                result = await session.execute(
                    select(Deployment).where(Deployment.id == new_deployment.id)
                )
                deployment = result.scalar_one()
                
                if deployment_result.success:
                    deployment.complete_deployment(
                        outputs=deployment_result.outputs,
                        resources_created=deployment_result.resource_ids
                    )
                else:
                    deployment.fail_deployment(deployment_result.error or "Unknown error")
                
                await session.commit()
                await session.refresh(deployment)
            
        except Exception as deploy_error:
            logger.error(
                "Deployment execution failed",
                deployment_id=new_deployment.id,
                error=str(deploy_error)
            )
            
            # Update deployment status to failed
            async with get_db_session() as session:
                from sqlalchemy import select
                
                result = await session.execute(
                    select(Deployment).where(Deployment.id == new_deployment.id)
                )
                deployment = result.scalar_one()
                deployment.fail_deployment(str(deploy_error))
                await session.commit()
                await session.refresh(deployment)
        
        # Get final deployment state
        async with get_db_session() as session:
            from sqlalchemy import select
            
            result = await session.execute(
                select(Deployment).where(Deployment.id == new_deployment.id)
            )
            final_deployment = result.scalar_one()
        
        # Log audit event
        await log_audit_event(
            action="create_deployment",
            result="success",
            user_id=current_user.id,
            deployment_id=final_deployment.id,
            provider=deployment_data.provider,
            metadata={
                "name": deployment_data.name,
                "template_type": deployment_data.template_type,
                "final_status": final_deployment.status
            },
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent")
        )
        
        return DeploymentResponse(
            id=final_deployment.id,
            name=final_deployment.name,
            description=final_deployment.description,
            status=final_deployment.status,
            provider=final_deployment.provider,
            region=final_deployment.region,
            template_type=final_deployment.template_type,
            parameters=final_deployment.parameters,
            outputs=final_deployment.outputs,
            resources_created=final_deployment.resources_created,
            tags=final_deployment.tags,
            created_at=final_deployment.created_at.isoformat(),
            updated_at=final_deployment.updated_at.isoformat(),
            started_at=final_deployment.started_at.isoformat() if final_deployment.started_at else None,
            completed_at=final_deployment.completed_at.isoformat() if final_deployment.completed_at else None,
            error_message=final_deployment.error_message,
            timeout_minutes=final_deployment.timeout_minutes,
            created_by=str(final_deployment.created_by)
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to create deployment", user_id=current_user.id, error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to create deployment: {str(e)}"
        )


@deployments_router.get("/{deployment_id}", response_model=DeploymentResponse)
@permission_checker.require_permission("read:deployments")
async def get_deployment(
    request: Request,
    deployment_id: str,
    current_user: User = Depends(get_current_user)
):
    """
    Get detailed information about a specific deployment.
    """
    try:
        async with get_db_session() as session:
            from sqlalchemy import select
            
            result = await session.execute(
                select(Deployment).where(Deployment.id == deployment_id)
            )
            deployment = result.scalar_one_or_none()
            
            if not deployment:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Deployment not found"
                )
        
        return DeploymentResponse(
            id=deployment.id,
            name=deployment.name,
            description=deployment.description,
            status=deployment.status,
            provider=deployment.provider,
            region=deployment.region,
            template_type=deployment.template_type,
            parameters=deployment.parameters,
            outputs=deployment.outputs,
            resources_created=deployment.resources_created,
            tags=deployment.tags,
            created_at=deployment.created_at.isoformat(),
            updated_at=deployment.updated_at.isoformat(),
            started_at=deployment.started_at.isoformat() if deployment.started_at else None,
            completed_at=deployment.completed_at.isoformat() if deployment.completed_at else None,
            error_message=deployment.error_message,
            timeout_minutes=deployment.timeout_minutes,
            created_by=str(deployment.created_by)
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to get deployment", deployment_id=deployment_id, error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get deployment"
        )


@deployments_router.get("/{deployment_id}/status", response_model=DeploymentStatusResponse)
@permission_checker.require_permission("read:deployments")
async def get_deployment_status(
    request: Request,
    deployment_id: str,
    current_user: User = Depends(get_current_user)
):
    """
    Get real-time status of a deployment.
    """
    try:
        async with get_db_session() as session:
            from sqlalchemy import select
            
            result = await session.execute(
                select(Deployment).where(Deployment.id == deployment_id)
            )
            deployment = result.scalar_one_or_none()
            
            if not deployment:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Deployment not found"
                )
        
        # Get real-time status from cloud provider if deployment is running
        if deployment.status in [DeploymentStatus.PENDING, DeploymentStatus.RUNNING]:
            try:
                cloud_provider = providers.get(deployment.provider)
                if cloud_provider and cloud_provider.is_initialized:
                    # Get deployment status from cloud provider
                    cloud_status = await cloud_provider.get_deployment_status(
                        deployment_id=deployment_id,
                        region=deployment.region
                    )
                    
                    # Update database if status changed
                    if cloud_status.get("status") != deployment.status:
                        async with get_db_session() as session:
                            from sqlalchemy import select
                            
                            result = await session.execute(
                                select(Deployment).where(Deployment.id == deployment_id)
                            )
                            db_deployment = result.scalar_one()
                            
                            if cloud_status.get("status") == "success":
                                db_deployment.complete_deployment(
                                    outputs=cloud_status.get("outputs", {}),
                                    resources_created=cloud_status.get("resources", [])
                                )
                            elif cloud_status.get("status") == "failed":
                                db_deployment.fail_deployment(
                                    cloud_status.get("error", "Unknown error")
                                )
                            else:
                                db_deployment.status = cloud_status.get("status")
                            
                            await session.commit()
                            
                            # Refresh deployment object
                            deployment = db_deployment
                            
            except Exception as e:
                logger.warning(
                    "Failed to get real-time deployment status",
                    deployment_id=deployment_id,
                    error=str(e)
                )
        
        # Calculate progress percentage
        progress_percentage = None
        if deployment.status == DeploymentStatus.PENDING:
            progress_percentage = 0
        elif deployment.status == DeploymentStatus.RUNNING:
            progress_percentage = 50  # Could be calculated based on resources created
        elif deployment.status in [DeploymentStatus.SUCCESS, DeploymentStatus.FAILED, DeploymentStatus.CANCELLED]:
            progress_percentage = 100
        
        return DeploymentStatusResponse(
            deployment_id=deployment_id,
            status=deployment.status,
            progress_percentage=progress_percentage,
            current_step=f"Deployment {deployment.status}",
            resources_created=deployment.resources_created,
            outputs=deployment.outputs,
            error_message=deployment.error_message,
            last_updated=deployment.updated_at.isoformat()
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to get deployment status", deployment_id=deployment_id, error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get deployment status"
        )


@deployments_router.post("/{deployment_id}/operations")
@permission_checker.require_permission("write:deployments")
async def execute_deployment_operation(
    request: Request,
    deployment_id: str,
    operation_data: DeploymentOperation,
    current_user: User = Depends(get_current_user)
):
    """
    Execute deployment operations (cancel, retry, destroy).
    """
    try:
        logger.info(
            "Executing deployment operation",
            user_id=current_user.id,
            deployment_id=deployment_id,
            operation=operation_data.operation
        )
        
        # Get deployment
        async with get_db_session() as session:
            from sqlalchemy import select
            
            result = await session.execute(
                select(Deployment).where(Deployment.id == deployment_id)
            )
            deployment = result.scalar_one_or_none()
            
            if not deployment:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Deployment not found"
                )
        
        # Get cloud provider
        cloud_provider = providers.get(deployment.provider)
        if not cloud_provider:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Provider {deployment.provider} not available"
            )
        
        if not cloud_provider.is_initialized:
            await cloud_provider.initialize()
        
        # Execute operation
        if operation_data.operation == "cancel":
            if deployment.status not in [DeploymentStatus.PENDING, DeploymentStatus.RUNNING]:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Can only cancel pending or running deployments"
                )
            
            # Cancel deployment in cloud provider
            await cloud_provider.cancel_deployment(
                deployment_id=deployment_id,
                region=deployment.region
            )
            
            # Update database
            async with get_db_session() as session:
                from sqlalchemy import select
                
                result = await session.execute(
                    select(Deployment).where(Deployment.id == deployment_id)
                )
                db_deployment = result.scalar_one()
                db_deployment.cancel_deployment(operation_data.reason or "Manual cancellation")
                await session.commit()
            
            operation_result = "Deployment cancelled successfully"
            
        elif operation_data.operation == "retry":
            if deployment.status != DeploymentStatus.FAILED:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Can only retry failed deployments"
                )
            
            # Reset deployment status
            async with get_db_session() as session:
                from sqlalchemy import select
                
                result = await session.execute(
                    select(Deployment).where(Deployment.id == deployment_id)
                )
                db_deployment = result.scalar_one()
                db_deployment.start_deployment()  # Reset to running
                await session.commit()
            
            # Retry deployment (this would typically be done asynchronously)
            try:
                deployment_result = await cloud_provider.deploy_template(
                    template_type=deployment.template_type,
                    template_content=deployment.template_content,
                    parameters=deployment.parameters,
                    region=deployment.region,
                    deployment_name=deployment.name
                )
                
                # Update with results
                async with get_db_session() as session:
                    from sqlalchemy import select
                    
                    result = await session.execute(
                        select(Deployment).where(Deployment.id == deployment_id)
                    )
                    db_deployment = result.scalar_one()
                    
                    if deployment_result.success:
                        db_deployment.complete_deployment(
                            outputs=deployment_result.outputs,
                            resources_created=deployment_result.resource_ids
                        )
                    else:
                        db_deployment.fail_deployment(deployment_result.error or "Retry failed")
                    
                    await session.commit()
                
                operation_result = "Deployment retry initiated"
                
            except Exception as retry_error:
                async with get_db_session() as session:
                    from sqlalchemy import select
                    
                    result = await session.execute(
                        select(Deployment).where(Deployment.id == deployment_id)
                    )
                    db_deployment = result.scalar_one()
                    db_deployment.fail_deployment(f"Retry failed: {str(retry_error)}")
                    await session.commit()
                
                operation_result = f"Deployment retry failed: {str(retry_error)}"
            
        elif operation_data.operation == "destroy":
            if deployment.status != DeploymentStatus.SUCCESS:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Can only destroy successful deployments"
                )
            
            # Destroy deployment resources
            await cloud_provider.destroy_deployment(
                deployment_id=deployment_id,
                region=deployment.region
            )
            
            # Update database - mark as destroyed but keep record
            async with get_db_session() as session:
                from sqlalchemy import select
                
                result = await session.execute(
                    select(Deployment).where(Deployment.id == deployment_id)
                )
                db_deployment = result.scalar_one()
                db_deployment.status = "destroyed"
                db_deployment.outputs = {}
                db_deployment.resources_created = []
                await session.commit()
            
            operation_result = "Deployment destroyed successfully"
            
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported operation: {operation_data.operation}"
            )
        
        # Log audit event
        await log_audit_event(
            action=f"deployment_{operation_data.operation}",
            result="success",
            user_id=current_user.id,
            deployment_id=deployment_id,
            provider=deployment.provider,
            metadata={
                "operation": operation_data.operation,
                "reason": operation_data.reason
            },
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent")
        )
        
        return {
            "message": operation_result,
            "deployment_id": deployment_id,
            "operation": operation_data.operation
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            "Failed to execute deployment operation",
            deployment_id=deployment_id,
            operation=operation_data.operation,
            error=str(e)
        )
        
        # Log failed operation
        await log_audit_event(
            action=f"deployment_{operation_data.operation}",
            result="error",
            user_id=current_user.id,
            deployment_id=deployment_id,
            metadata={
                "operation": operation_data.operation,
                "error": str(e)
            },
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent")
        )
        
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to {operation_data.operation} deployment: {str(e)}"
        )


@deployments_router.get("/{deployment_id}/logs")
@permission_checker.require_permission("read:deployments")
async def get_deployment_logs(
    request: Request,
    deployment_id: str,
    limit: int = Query(100, ge=1, le=1000, description="Maximum number of log entries"),
    current_user: User = Depends(get_current_user)
):
    """
    Get deployment logs and events.
    """
    try:
        # Get deployment
        async with get_db_session() as session:
            from sqlalchemy import select
            
            result = await session.execute(
                select(Deployment).where(Deployment.id == deployment_id)
            )
            deployment = result.scalar_one_or_none()
            
            if not deployment:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Deployment not found"
                )
        
        # Get logs from cloud provider if available
        logs = []
        try:
            cloud_provider = providers.get(deployment.provider)
            if cloud_provider and cloud_provider.is_initialized:
                cloud_logs = await cloud_provider.get_deployment_logs(
                    deployment_id=deployment_id,
                    region=deployment.region,
                    limit=limit
                )
                logs.extend(cloud_logs)
        except Exception as e:
            logger.warning(
                "Failed to get deployment logs from cloud provider",
                deployment_id=deployment_id,
                error=str(e)
            )
        
        # Add deployment events from audit log
        async with get_db_session() as session:
            from sqlalchemy import select, and_
            from src.database.models import AuditLog
            
            audit_query = select(AuditLog).where(
                and_(
                    AuditLog.deployment_id == deployment_id,
                    AuditLog.action.like("deployment_%")
                )
            ).order_by(AuditLog.timestamp.desc()).limit(limit)
            
            result = await session.execute(audit_query)
            audit_logs = result.scalars().all()
            
            for audit_log in audit_logs:
                logs.append({
                    "timestamp": audit_log.timestamp.isoformat(),
                    "level": "INFO" if audit_log.result == "success" else "ERROR",
                    "message": f"Deployment {audit_log.action}: {audit_log.result}",
                    "source": "audit",
                    "metadata": audit_log.metadata
                })
        
        # Sort logs by timestamp
        logs.sort(key=lambda x: x.get("timestamp", ""), reverse=True)
        
        return {
            "deployment_id": deployment_id,
            "logs": logs[:limit],
            "total_entries": len(logs)
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to get deployment logs", deployment_id=deployment_id, error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get deployment logs"
        )
