"""
Base Cloud Provider Interface

This module defines the abstract base class for cloud providers,
establishing the interface that all provider implementations must follow.
"""

from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional
from datetime import datetime
from dataclasses import dataclass

import structlog

logger = structlog.get_logger(__name__)


@dataclass
class CloudResource:
    """Represents a cloud resource with standardized attributes."""
    id: str
    name: str
    type: str
    status: str
    region: str
    provider: str
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    metadata: Dict[str, Any] = None
    tags: Dict[str, str] = None
    
    def __post_init__(self):
        if self.metadata is None:
            self.metadata = {}
        if self.tags is None:
            self.tags = {}


@dataclass
class DeploymentResult:
    """Represents the result of a resource deployment operation."""
    deployment_id: str
    resource_id: Optional[str]
    status: str
    message: str
    outputs: Dict[str, Any] = None
    
    def __post_init__(self):
        if self.outputs is None:
            self.outputs = {}


@dataclass
class LifecycleResult:
    """Represents the result of a lifecycle management operation."""
    status: str
    message: str
    resource_id: str
    action: str
    metadata: Dict[str, Any] = None
    
    def __post_init__(self):
        if self.metadata is None:
            self.metadata = {}


class CloudProvider(ABC):
    """
    Abstract base class for cloud providers.
    
    This class defines the interface that all cloud provider implementations
    must follow to ensure consistent behavior across different cloud platforms.
    """
    
    def __init__(self, provider_name: str):
        self.provider_name = provider_name
        self.is_initialized = False
        self.client = None
        self.logger = structlog.get_logger(f"provider.{provider_name}")
    
    @abstractmethod
    async def initialize(self, credentials: Optional[Dict[str, Any]] = None):
        """
        Initialize the cloud provider client.
        
        Args:
            credentials: Optional credentials dictionary. If not provided,
                        should use environment variables or default auth.
        """
        pass
    
    @abstractmethod
    async def list_resources(
        self,
        region: Optional[str] = None,
        resource_type: Optional[str] = None,
        filters: Optional[Dict[str, Any]] = None
    ) -> List[CloudResource]:
        """
        List cloud resources with optional filtering.
        
        Args:
            region: Target region to filter by
            resource_type: Type of resource to list (e.g., 'instances', 'storage')
            filters: Additional filters as key-value pairs
            
        Returns:
            List of CloudResource objects
        """
        pass
    
    @abstractmethod
    async def deploy_resource(
        self,
        resource_type: str,
        config: Dict[str, Any],
        region: Optional[str] = None,
        name: Optional[str] = None
    ) -> DeploymentResult:
        """
        Deploy a new cloud resource.
        
        Args:
            resource_type: Type of resource to deploy
            config: Resource configuration parameters
            region: Target region for deployment
            name: Optional name for the resource
            
        Returns:
            DeploymentResult object with deployment information
        """
        pass
    
    @abstractmethod
    async def manage_lifecycle(
        self,
        resource_id: str,
        action: str,
        region: Optional[str] = None
    ) -> LifecycleResult:
        """
        Manage resource lifecycle operations.
        
        Args:
            resource_id: Unique identifier for the resource
            action: Action to perform ('start', 'stop', 'restart', 'delete')
            region: Resource region
            
        Returns:
            LifecycleResult object with operation status
        """
        pass
    
    @abstractmethod
    async def get_resource_status(
        self,
        resource_id: str,
        region: Optional[str] = None,
        include_metrics: bool = False
    ) -> Dict[str, Any]:
        """
        Get detailed status information for a resource.
        
        Args:
            resource_id: Unique identifier for the resource
            region: Resource region
            include_metrics: Whether to include performance metrics
            
        Returns:
            Dictionary containing resource status and optional metrics
        """
        pass
    
    @abstractmethod
    async def execute_template(
        self,
        template: str,
        parameters: Dict[str, Any],
        stack_name: str,
        region: Optional[str] = None
    ) -> DeploymentResult:
        """
        Execute a deployment template (CloudFormation, ARM, etc.).
        
        Args:
            template: Template content or reference
            parameters: Template parameters
            stack_name: Name for the deployment stack
            region: Target region
            
        Returns:
            DeploymentResult object with deployment information
        """
        pass
    
    @abstractmethod
    async def get_cost_analysis(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        group_by: str = "service"
    ) -> Dict[str, Any]:
        """
        Get cost analysis and billing information.
        
        Args:
            start_date: Start date for analysis (YYYY-MM-DD format)
            end_date: End date for analysis (YYYY-MM-DD format)
            group_by: How to group cost data ('service', 'region', 'resource_type')
            
        Returns:
            Dictionary containing cost analysis data
        """
        pass
    
    async def cleanup(self):
        """
        Clean up provider resources and connections.
        
        This method should be called when shutting down to properly
        clean up any open connections or resources.
        """
        self.logger.info("Cleaning up provider resources")
        self.is_initialized = False
    
    def _validate_action(self, action: str, valid_actions: List[str]) -> bool:
        """
        Validate that an action is supported.
        
        Args:
            action: Action to validate
            valid_actions: List of valid actions
            
        Returns:
            True if action is valid, False otherwise
        """
        return action.lower() in [a.lower() for a in valid_actions]
    
    def _normalize_region(self, region: Optional[str]) -> Optional[str]:
        """
        Normalize region name to provider-specific format.
        
        Args:
            region: Region name to normalize
            
        Returns:
            Normalized region name or None
        """
        if not region:
            return None
        return region.lower().strip()
    
    def _extract_tags(self, provider_tags: Any) -> Dict[str, str]:
        """
        Extract and normalize tags from provider-specific format.
        
        Args:
            provider_tags: Provider-specific tags object
            
        Returns:
            Dictionary of normalized tags
        """
        if not provider_tags:
            return {}
        
        # This is a base implementation - providers should override
        # if they have specific tag formats
        if isinstance(provider_tags, dict):
            return {str(k): str(v) for k, v in provider_tags.items()}
        
        return {}
    
    def _handle_provider_error(self, error: Exception, operation: str) -> None:
        """
        Handle and log provider-specific errors.
        
        Args:
            error: Exception that occurred
            operation: Operation that failed
        """
        self.logger.error(
            "Provider operation failed",
            provider=self.provider_name,
            operation=operation,
            error=str(error),
            error_type=type(error).__name__
        )
        
        # Re-raise the exception for upstream handling
        raise error
