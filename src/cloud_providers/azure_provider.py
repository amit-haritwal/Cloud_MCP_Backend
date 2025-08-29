"""
Microsoft Azure Provider Implementation

This module implements the Azure cloud provider interface using azure-mgmt SDK,
supporting Virtual Machines, Storage, Azure Functions, and other Azure services.
"""

import asyncio
from typing import Any, Dict, List, Optional
from datetime import datetime, timedelta
import json

import structlog
from azure.identity import DefaultAzureCredential, ClientSecretCredential
from azure.mgmt.compute import ComputeManagementClient
from azure.mgmt.storage import StorageManagementClient
from azure.mgmt.resource import ResourceManagementClient
from azure.mgmt.web import WebSiteManagementClient
from azure.core.exceptions import ResourceNotFoundError, ClientAuthenticationError

from .base_provider import CloudProvider, CloudResource, DeploymentResult, LifecycleResult
from src.config import settings

logger = structlog.get_logger(__name__)


class AzureProvider(CloudProvider):
    """Microsoft Azure provider implementation using azure-mgmt SDK."""
    
    def __init__(self):
        super().__init__("azure")
        self.subscription_id = settings.AZURE_SUBSCRIPTION_ID
        self.credential = None
        self.compute_client = None
        self.storage_client = None
        self.resource_client = None
        self.web_client = None
        self.default_location = "East US"
    
    async def initialize(self, credentials: Optional[Dict[str, Any]] = None):
        """Initialize Azure clients with credentials."""
        try:
            if credentials:
                if all(key in credentials for key in ["client_id", "client_secret", "tenant_id"]):
                    # Use service principal credentials
                    self.credential = ClientSecretCredential(
                        tenant_id=credentials["tenant_id"],
                        client_id=credentials["client_id"],
                        client_secret=credentials["client_secret"]
                    )
                else:
                    # Use default credential
                    self.credential = DefaultAzureCredential()
                
                self.subscription_id = credentials.get("subscription_id", self.subscription_id)
            else:
                # Use default credentials (environment, managed identity, etc.)
                self.credential = DefaultAzureCredential()
            
            # Initialize service clients
            self.compute_client = ComputeManagementClient(self.credential, self.subscription_id)
            self.storage_client = StorageManagementClient(self.credential, self.subscription_id)
            self.resource_client = ResourceManagementClient(self.credential, self.subscription_id)
            self.web_client = WebSiteManagementClient(self.credential, self.subscription_id)
            
            # Test connection
            await self._test_connection()
            
            self.is_initialized = True
            self.logger.info("Azure provider initialized successfully", subscription_id=self.subscription_id)
            
        except Exception as e:
            self.logger.error("Failed to initialize Azure provider", error=str(e))
            raise
    
    async def _test_connection(self):
        """Test Azure connection by making a simple API call."""
        try:
            # Test connection by listing resource groups
            resource_groups = await asyncio.get_event_loop().run_in_executor(
                None, lambda: list(self.resource_client.resource_groups.list())
            )
            self.logger.debug("Azure connection test successful", resource_groups_count=len(resource_groups))
        except Exception as e:
            self.logger.error("Azure connection test failed", error=str(e))
            raise
    
    async def list_resources(
        self,
        region: Optional[str] = None,
        resource_type: Optional[str] = None,
        filters: Optional[Dict[str, Any]] = None
    ) -> List[CloudResource]:
        """List Azure resources with filtering."""
        try:
            target_location = self._normalize_region(region) or self.default_location
            resources = []
            
            if not resource_type or resource_type == "instances":
                vms = await self._list_virtual_machines(target_location, filters)
                resources.extend(vms)
            
            if not resource_type or resource_type == "storage":
                storage_accounts = await self._list_storage_accounts(target_location, filters)
                resources.extend(storage_accounts)
            
            if not resource_type or resource_type == "functions":
                function_apps = await self._list_function_apps(target_location, filters)
                resources.extend(function_apps)
            
            self.logger.info(
                "Listed Azure resources",
                location=target_location,
                resource_type=resource_type,
                count=len(resources)
            )
            
            return resources
            
        except Exception as e:
            self._handle_provider_error(e, "list_resources")
    
    async def _list_virtual_machines(self, location: str, filters: Optional[Dict[str, Any]] = None) -> List[CloudResource]:
        """List Azure Virtual Machines in a specific location."""
        try:
            vms = await asyncio.get_event_loop().run_in_executor(
                None, lambda: list(self.compute_client.virtual_machines.list_all())
            )
            
            virtual_machines = []
            for vm in vms:
                # Filter by location
                if location.lower() != vm.location.lower():
                    continue
                
                # Apply additional filters
                if filters:
                    if "power_state" in filters:
                        # Would need to check VM status separately
                        pass
                    if "vm_size" in filters and vm.hardware_profile.vm_size != filters["vm_size"]:
                        continue
                
                resource = CloudResource(
                    id=vm.vm_id or vm.name,
                    name=vm.name,
                    type="virtual_machine",
                    status="running",  # Would need separate call to get actual status
                    region=vm.location,
                    provider="azure",
                    metadata={
                        "resource_group": self._extract_resource_group(vm.id),
                        "vm_size": vm.hardware_profile.vm_size,
                        "os_type": vm.storage_profile.os_disk.os_type.value if vm.storage_profile.os_disk.os_type else None,
                        "computer_name": vm.os_profile.computer_name if vm.os_profile else None,
                        "admin_username": vm.os_profile.admin_username if vm.os_profile else None,
                    },
                    tags=vm.tags or {}
                )
                virtual_machines.append(resource)
            
            return virtual_machines
            
        except Exception as e:
            self.logger.error("Failed to list Virtual Machines", location=location, error=str(e))
            raise
    
    async def _list_storage_accounts(self, location: str, filters: Optional[Dict[str, Any]] = None) -> List[CloudResource]:
        """List Azure Storage Accounts in a specific location."""
        try:
            storage_accounts = await asyncio.get_event_loop().run_in_executor(
                None, lambda: list(self.storage_client.storage_accounts.list())
            )
            
            accounts = []
            for account in storage_accounts:
                # Filter by location
                if location.lower() != account.location.lower():
                    continue
                
                # Apply additional filters
                if filters:
                    if "sku" in filters and account.sku.name != filters["sku"]:
                        continue
                    if "kind" in filters and account.kind.value != filters["kind"]:
                        continue
                
                resource = CloudResource(
                    id=account.id,
                    name=account.name,
                    type="storage_account",
                    status=account.status_of_primary.value if account.status_of_primary else "available",
                    region=account.location,
                    provider="azure",
                    created_at=account.creation_time,
                    metadata={
                        "resource_group": self._extract_resource_group(account.id),
                        "sku": account.sku.name,
                        "kind": account.kind.value if account.kind else None,
                        "access_tier": account.access_tier.value if account.access_tier else None,
                        "https_only": account.enable_https_traffic_only,
                    },
                    tags=account.tags or {}
                )
                accounts.append(resource)
            
            return accounts
            
        except Exception as e:
            self.logger.error("Failed to list Storage Accounts", location=location, error=str(e))
            raise
    
    async def _list_function_apps(self, location: str, filters: Optional[Dict[str, Any]] = None) -> List[CloudResource]:
        """List Azure Function Apps in a specific location."""
        try:
            function_apps = await asyncio.get_event_loop().run_in_executor(
                None, lambda: list(self.web_client.web_apps.list())
            )
            
            apps = []
            for app in function_apps:
                # Filter by location and kind (function apps)
                if location.lower() != app.location.lower():
                    continue
                if app.kind and "functionapp" not in app.kind.lower():
                    continue
                
                # Apply additional filters
                if filters:
                    if "runtime" in filters:
                        # Would need to check app settings for runtime
                        pass
                
                resource = CloudResource(
                    id=app.id,
                    name=app.name,
                    type="function_app",
                    status=app.state,
                    region=app.location,
                    provider="azure",
                    metadata={
                        "resource_group": self._extract_resource_group(app.id),
                        "kind": app.kind,
                        "default_host_name": app.default_host_name,
                        "enabled": app.enabled,
                        "app_service_plan": self._extract_resource_name(app.server_farm_id) if app.server_farm_id else None,
                    },
                    tags=app.tags or {}
                )
                apps.append(resource)
            
            return apps
            
        except Exception as e:
            self.logger.error("Failed to list Function Apps", location=location, error=str(e))
            raise
    
    async def deploy_resource(
        self,
        resource_type: str,
        config: Dict[str, Any],
        region: Optional[str] = None,
        name: Optional[str] = None
    ) -> DeploymentResult:
        """Deploy a new Azure resource."""
        try:
            target_location = self._normalize_region(region) or self.default_location
            
            if resource_type == "virtual_machine":
                return await self._deploy_virtual_machine(config, target_location, name)
            elif resource_type == "storage_account":
                return await self._deploy_storage_account(config, target_location, name)
            elif resource_type == "function_app":
                return await self._deploy_function_app(config, target_location, name)
            else:
                raise ValueError(f"Unsupported resource type: {resource_type}")
                
        except Exception as e:
            self._handle_provider_error(e, "deploy_resource")
    
    async def _deploy_virtual_machine(self, config: Dict[str, Any], location: str, name: Optional[str]) -> DeploymentResult:
        """Deploy an Azure Virtual Machine."""
        try:
            vm_name = name or config["vm_name"]
            resource_group = config["resource_group"]
            
            # Build VM configuration
            vm_params = {
                "location": location,
                "hardware_profile": {
                    "vm_size": config.get("vm_size", "Standard_B2s")
                },
                "storage_profile": {
                    "image_reference": {
                        "publisher": config.get("publisher", "Canonical"),
                        "offer": config.get("offer", "UbuntuServer"),
                        "sku": config.get("sku", "18.04-LTS"),
                        "version": config.get("version", "latest")
                    },
                    "os_disk": {
                        "name": f"{vm_name}-osdisk",
                        "create_option": "FromImage"
                    }
                },
                "os_profile": {
                    "computer_name": vm_name,
                    "admin_username": config["admin_username"],
                    "admin_password": config.get("admin_password")
                },
                "network_profile": {
                    "network_interfaces": [
                        {
                            "id": config["network_interface_id"]
                        }
                    ]
                }
            }
            
            if config.get("tags"):
                vm_params["tags"] = config["tags"]
            
            # Start deployment
            operation = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: self.compute_client.virtual_machines.begin_create_or_update(
                    resource_group, vm_name, vm_params
                )
            )
            
            return DeploymentResult(
                deployment_id=f"vm-deploy-{vm_name}",
                resource_id=vm_name,
                status="pending",
                message=f"Virtual Machine {vm_name} deployment initiated",
                outputs={"vm_name": vm_name, "resource_group": resource_group, "location": location}
            )
            
        except Exception as e:
            self.logger.error("Failed to deploy Virtual Machine", error=str(e))
            raise
    
    async def _deploy_storage_account(self, config: Dict[str, Any], location: str, name: Optional[str]) -> DeploymentResult:
        """Deploy an Azure Storage Account."""
        try:
            account_name = name or config["account_name"]
            resource_group = config["resource_group"]
            
            storage_params = {
                "sku": {"name": config.get("sku", "Standard_LRS")},
                "kind": config.get("kind", "StorageV2"),
                "location": location,
                "access_tier": config.get("access_tier", "Hot"),
                "enable_https_traffic_only": config.get("https_only", True)
            }
            
            if config.get("tags"):
                storage_params["tags"] = config["tags"]
            
            operation = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: self.storage_client.storage_accounts.begin_create(
                    resource_group, account_name, storage_params
                )
            )
            
            return DeploymentResult(
                deployment_id=f"storage-deploy-{account_name}",
                resource_id=account_name,
                status="pending",
                message=f"Storage Account {account_name} deployment initiated",
                outputs={"account_name": account_name, "resource_group": resource_group, "location": location}
            )
            
        except Exception as e:
            self.logger.error("Failed to deploy Storage Account", error=str(e))
            raise
    
    async def _deploy_function_app(self, config: Dict[str, Any], location: str, name: Optional[str]) -> DeploymentResult:
        """Deploy an Azure Function App."""
        try:
            app_name = name or config["app_name"]
            resource_group = config["resource_group"]
            
            app_params = {
                "location": location,
                "kind": "functionapp",
                "server_farm_id": config["app_service_plan_id"],
                "site_config": {
                    "app_settings": config.get("app_settings", [])
                }
            }
            
            if config.get("tags"):
                app_params["tags"] = config["tags"]
            
            operation = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: self.web_client.web_apps.begin_create_or_update(
                    resource_group, app_name, app_params
                )
            )
            
            return DeploymentResult(
                deployment_id=f"function-deploy-{app_name}",
                resource_id=app_name,
                status="pending",
                message=f"Function App {app_name} deployment initiated",
                outputs={"app_name": app_name, "resource_group": resource_group, "location": location}
            )
            
        except Exception as e:
            self.logger.error("Failed to deploy Function App", error=str(e))
            raise
    
    async def manage_lifecycle(
        self,
        resource_id: str,
        action: str,
        region: Optional[str] = None
    ) -> LifecycleResult:
        """Manage Azure resource lifecycle."""
        try:
            # For VMs, we need to extract resource group from resource_id or find it
            if action in ["start", "stop", "restart", "delete"]:
                return await self._manage_vm_lifecycle(resource_id, action, region)
            else:
                raise ValueError(f"Unsupported action: {action}")
                
        except Exception as e:
            self._handle_provider_error(e, "manage_lifecycle")
    
    async def _manage_vm_lifecycle(self, vm_name: str, action: str, region: Optional[str]) -> LifecycleResult:
        """Manage Virtual Machine lifecycle."""
        try:
            # Find the VM and its resource group
            resource_group = await self._find_vm_resource_group(vm_name)
            
            if action == "start":
                operation = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: self.compute_client.virtual_machines.begin_start(resource_group, vm_name)
                )
                status = "starting"
            elif action == "stop":
                operation = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: self.compute_client.virtual_machines.begin_power_off(resource_group, vm_name)
                )
                status = "stopping"
            elif action == "restart":
                operation = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: self.compute_client.virtual_machines.begin_restart(resource_group, vm_name)
                )
                status = "restarting"
            elif action == "delete":
                operation = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: self.compute_client.virtual_machines.begin_delete(resource_group, vm_name)
                )
                status = "deleting"
            else:
                raise ValueError(f"Unsupported action: {action}")
            
            return LifecycleResult(
                status=status,
                message=f"Virtual Machine {vm_name} {action} initiated",
                resource_id=vm_name,
                action=action,
                metadata={"resource_group": resource_group}
            )
            
        except Exception as e:
            self.logger.error("Failed to manage VM lifecycle", vm_name=vm_name, action=action, error=str(e))
            raise
    
    async def get_resource_status(
        self,
        resource_id: str,
        region: Optional[str] = None,
        include_metrics: bool = False
    ) -> Dict[str, Any]:
        """Get detailed Azure resource status."""
        try:
            # For now, assume it's a VM
            return await self._get_vm_status(resource_id, include_metrics)
                
        except Exception as e:
            self._handle_provider_error(e, "get_resource_status")
    
    async def _get_vm_status(self, vm_name: str, include_metrics: bool) -> Dict[str, Any]:
        """Get Virtual Machine status."""
        try:
            resource_group = await self._find_vm_resource_group(vm_name)
            
            vm = await asyncio.get_event_loop().run_in_executor(
                None, lambda: self.compute_client.virtual_machines.get(resource_group, vm_name)
            )
            
            # Get VM instance view for power state
            instance_view = await asyncio.get_event_loop().run_in_executor(
                None, lambda: self.compute_client.virtual_machines.instance_view(resource_group, vm_name)
            )
            
            power_state = "unknown"
            if instance_view.statuses:
                for status in instance_view.statuses:
                    if status.code.startswith("PowerState/"):
                        power_state = status.code.replace("PowerState/", "")
                        break
            
            status = {
                "resource_id": vm_name,
                "power_state": power_state,
                "provisioning_state": vm.provisioning_state,
                "vm_size": vm.hardware_profile.vm_size,
                "location": vm.location,
                "resource_group": resource_group,
                "os_type": vm.storage_profile.os_disk.os_type.value if vm.storage_profile.os_disk.os_type else None,
            }
            
            if include_metrics:
                status["metrics"] = {
                    "cpu_percentage": "Available via Azure Monitor",
                    "network_in": "Available via Azure Monitor",
                    "network_out": "Available via Azure Monitor"
                }
            
            return status
            
        except Exception as e:
            self.logger.error("Failed to get VM status", vm_name=vm_name, error=str(e))
            raise
    
    async def execute_template(
        self,
        template: str,
        parameters: Dict[str, Any],
        stack_name: str,
        region: Optional[str] = None
    ) -> DeploymentResult:
        """Execute Azure Resource Manager (ARM) template."""
        try:
            resource_group = parameters.get("resource_group", "default-rg")
            target_location = self._normalize_region(region) or self.default_location
            
            # ARM template deployment parameters
            deployment_params = {
                "properties": {
                    "template": json.loads(template) if isinstance(template, str) else template,
                    "parameters": {key: {"value": value} for key, value in parameters.items()},
                    "mode": "Incremental"
                }
            }
            
            operation = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: self.resource_client.deployments.begin_create_or_update(
                    resource_group, stack_name, deployment_params
                )
            )
            
            return DeploymentResult(
                deployment_id=stack_name,
                resource_id=stack_name,
                status="pending",
                message=f"ARM template deployment {stack_name} initiated",
                outputs={"deployment_name": stack_name, "resource_group": resource_group}
            )
            
        except Exception as e:
            self.logger.error("Failed to execute ARM template", stack_name=stack_name, error=str(e))
            raise
    
    async def get_cost_analysis(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        group_by: str = "service"
    ) -> Dict[str, Any]:
        """Get Azure cost analysis using Cost Management API."""
        try:
            # This would require implementing Cost Management client
            # For now, return a placeholder
            if not end_date:
                end_date = datetime.now().strftime("%Y-%m-%d")
            if not start_date:
                start_date = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
            
            return {
                "period": {"start": start_date, "end": end_date},
                "group_by": group_by,
                "currency": "USD",
                "results": [],
                "total": 0.0,
                "note": "Cost analysis requires Azure Cost Management API implementation"
            }
            
        except Exception as e:
            self.logger.error("Failed to get cost analysis", error=str(e))
            raise
    
    async def _find_vm_resource_group(self, vm_name: str) -> str:
        """Find the resource group of a Virtual Machine."""
        try:
            vms = await asyncio.get_event_loop().run_in_executor(
                None, lambda: list(self.compute_client.virtual_machines.list_all())
            )
            
            for vm in vms:
                if vm.name == vm_name:
                    return self._extract_resource_group(vm.id)
            
            raise ValueError(f"Virtual Machine {vm_name} not found")
            
        except Exception as e:
            self.logger.error("Failed to find VM resource group", vm_name=vm_name, error=str(e))
            raise
    
    def _extract_resource_group(self, resource_id: str) -> str:
        """Extract resource group name from Azure resource ID."""
        parts = resource_id.split("/")
        try:
            rg_index = parts.index("resourceGroups")
            return parts[rg_index + 1]
        except (ValueError, IndexError):
            return "unknown"
    
    def _extract_resource_name(self, resource_id: str) -> str:
        """Extract resource name from Azure resource ID."""
        return resource_id.split("/")[-1] if resource_id else "unknown"
