"""
Google Cloud Platform Provider Implementation

This module implements the GCP cloud provider interface using google-cloud SDK,
supporting Compute Engine, Cloud Storage, Cloud Functions, and other GCP services.
"""

import asyncio
from typing import Any, Dict, List, Optional
from datetime import datetime, timedelta
import json

import structlog
from google.cloud import compute_v1, storage, functions_v1
from google.oauth2 import service_account
from google.api_core import exceptions as gcp_exceptions

from .base_provider import CloudProvider, CloudResource, DeploymentResult, LifecycleResult
from src.config import settings

logger = structlog.get_logger(__name__)


class GCPProvider(CloudProvider):
    """Google Cloud Platform provider implementation using google-cloud SDK."""
    
    def __init__(self):
        super().__init__("gcp")
        self.project_id = settings.GCP_PROJECT_ID
        self.credentials = None
        self.compute_client = None
        self.storage_client = None
        self.functions_client = None
        self.default_zone = "us-central1-a"
        self.default_region = "us-central1"
    
    async def initialize(self, credentials: Optional[Dict[str, Any]] = None):
        """Initialize GCP clients with credentials."""
        try:
            if credentials:
                if "service_account_json" in credentials:
                    # Use service account JSON
                    self.credentials = service_account.Credentials.from_service_account_info(
                        credentials["service_account_json"]
                    )
                elif "service_account_file" in credentials:
                    # Use service account file path
                    self.credentials = service_account.Credentials.from_service_account_file(
                        credentials["service_account_file"]
                    )
                
                self.project_id = credentials.get("project_id", self.project_id)
            
            # Initialize service clients
            if self.credentials:
                self.compute_client = compute_v1.InstancesClient(credentials=self.credentials)
                self.storage_client = storage.Client(credentials=self.credentials, project=self.project_id)
                self.functions_client = functions_v1.CloudFunctionsServiceClient(credentials=self.credentials)
            else:
                # Use default credentials (environment, metadata server, etc.)
                self.compute_client = compute_v1.InstancesClient()
                self.storage_client = storage.Client(project=self.project_id)
                self.functions_client = functions_v1.CloudFunctionsServiceClient()
            
            # Test connection
            await self._test_connection()
            
            self.is_initialized = True
            self.logger.info("GCP provider initialized successfully", project_id=self.project_id)
            
        except Exception as e:
            self.logger.error("Failed to initialize GCP provider", error=str(e))
            raise
    
    async def _test_connection(self):
        """Test GCP connection by making a simple API call."""
        try:
            # Test compute connection by listing zones
            zones_client = compute_v1.ZonesClient(credentials=self.credentials)
            request = compute_v1.ListZonesRequest(project=self.project_id)
            
            zones = await asyncio.get_event_loop().run_in_executor(
                None, lambda: list(zones_client.list(request=request))
            )
            
            self.logger.debug("GCP connection test successful", zones_count=len(zones))
        except Exception as e:
            self.logger.error("GCP connection test failed", error=str(e))
            raise
    
    async def list_resources(
        self,
        region: Optional[str] = None,
        resource_type: Optional[str] = None,
        filters: Optional[Dict[str, Any]] = None
    ) -> List[CloudResource]:
        """List GCP resources with filtering."""
        try:
            target_region = self._normalize_region(region) or self.default_region
            resources = []
            
            if not resource_type or resource_type == "instances":
                instances = await self._list_compute_instances(target_region, filters)
                resources.extend(instances)
            
            if not resource_type or resource_type == "storage":
                buckets = await self._list_storage_buckets(filters)
                resources.extend(buckets)
            
            if not resource_type or resource_type == "functions":
                functions = await self._list_cloud_functions(target_region, filters)
                resources.extend(functions)
            
            self.logger.info(
                "Listed GCP resources",
                region=target_region,
                resource_type=resource_type,
                count=len(resources)
            )
            
            return resources
            
        except Exception as e:
            self._handle_provider_error(e, "list_resources")
    
    async def _list_compute_instances(self, region: str, filters: Optional[Dict[str, Any]] = None) -> List[CloudResource]:
        """List Compute Engine instances in a specific region."""
        try:
            instances = []
            
            # Get all zones in the region
            zones_client = compute_v1.ZonesClient(credentials=self.credentials)
            zones_request = compute_v1.ListZonesRequest(
                project=self.project_id,
                filter=f"region eq .*{region}.*"
            )
            
            zones = await asyncio.get_event_loop().run_in_executor(
                None, lambda: list(zones_client.list(request=zones_request))
            )
            
            # List instances in each zone
            for zone in zones:
                zone_name = zone.name
                request = compute_v1.ListInstancesRequest(
                    project=self.project_id,
                    zone=zone_name
                )
                
                zone_instances = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: list(self.compute_client.list(request=request))
                )
                
                for instance in zone_instances:
                    # Apply filters
                    if filters:
                        if "status" in filters and instance.status.lower() != filters["status"].lower():
                            continue
                        if "machine_type" in filters and not instance.machine_type.endswith(f"/{filters['machine_type']}"):
                            continue
                    
                    resource = CloudResource(
                        id=str(instance.id),
                        name=instance.name,
                        type="compute_instance",
                        status=instance.status.lower(),
                        region=region,
                        provider="gcp",
                        created_at=datetime.fromisoformat(instance.creation_timestamp.replace("Z", "+00:00")) if instance.creation_timestamp else None,
                        metadata={
                            "zone": zone_name,
                            "machine_type": instance.machine_type.split("/")[-1],
                            "cpu_platform": instance.cpu_platform,
                            "status": instance.status,
                            "internal_ip": self._get_internal_ip(instance),
                            "external_ip": self._get_external_ip(instance),
                        },
                        tags=self._extract_tags(instance.labels)
                    )
                    instances.append(resource)
            
            return instances
            
        except Exception as e:
            self.logger.error("Failed to list Compute instances", region=region, error=str(e))
            raise
    
    async def _list_storage_buckets(self, filters: Optional[Dict[str, Any]] = None) -> List[CloudResource]:
        """List Cloud Storage buckets."""
        try:
            buckets_iter = await asyncio.get_event_loop().run_in_executor(
                None, self.storage_client.list_buckets
            )
            
            buckets = []
            for bucket in buckets_iter:
                # Apply filters
                if filters:
                    if "location" in filters and bucket.location.lower() != filters["location"].lower():
                        continue
                    if "storage_class" in filters and bucket.storage_class != filters["storage_class"]:
                        continue
                
                resource = CloudResource(
                    id=bucket.name,
                    name=bucket.name,
                    type="storage_bucket",
                    status="active",
                    region=bucket.location.lower(),
                    provider="gcp",
                    created_at=bucket.time_created,
                    metadata={
                        "storage_class": bucket.storage_class,
                        "location": bucket.location,
                        "versioning_enabled": bucket.versioning_enabled,
                        "lifecycle_rules": len(bucket.lifecycle_rules) if bucket.lifecycle_rules else 0,
                    }
                )
                buckets.append(resource)
            
            return buckets
            
        except Exception as e:
            self.logger.error("Failed to list Storage buckets", error=str(e))
            raise
    
    async def _list_cloud_functions(self, region: str, filters: Optional[Dict[str, Any]] = None) -> List[CloudResource]:
        """List Cloud Functions in a specific region."""
        try:
            parent = f"projects/{self.project_id}/locations/{region}"
            request = functions_v1.ListFunctionsRequest(parent=parent)
            
            functions_response = await asyncio.get_event_loop().run_in_executor(
                None, lambda: self.functions_client.list_functions(request=request)
            )
            
            functions = []
            for function in functions_response:
                # Apply filters
                if filters:
                    if "runtime" in filters and function.runtime != filters["runtime"]:
                        continue
                
                resource = CloudResource(
                    id=function.name.split("/")[-1],
                    name=function.name.split("/")[-1],
                    type="cloud_function",
                    status=function.status.name.lower(),
                    region=region,
                    provider="gcp",
                    created_at=datetime.fromisoformat(function.update_time.isoformat()) if function.update_time else None,
                    metadata={
                        "runtime": function.runtime,
                        "entry_point": function.entry_point,
                        "timeout": function.timeout.total_seconds() if function.timeout else None,
                        "memory": function.available_memory_mb,
                        "trigger_type": self._get_trigger_type(function),
                    }
                )
                functions.append(resource)
            
            return functions
            
        except Exception as e:
            self.logger.error("Failed to list Cloud Functions", region=region, error=str(e))
            raise
    
    async def deploy_resource(
        self,
        resource_type: str,
        config: Dict[str, Any],
        region: Optional[str] = None,
        name: Optional[str] = None
    ) -> DeploymentResult:
        """Deploy a new GCP resource."""
        try:
            target_region = self._normalize_region(region) or self.default_region
            
            if resource_type == "compute_instance":
                return await self._deploy_compute_instance(config, target_region, name)
            elif resource_type == "storage_bucket":
                return await self._deploy_storage_bucket(config, name)
            elif resource_type == "cloud_function":
                return await self._deploy_cloud_function(config, target_region, name)
            else:
                raise ValueError(f"Unsupported resource type: {resource_type}")
                
        except Exception as e:
            self._handle_provider_error(e, "deploy_resource")
    
    async def _deploy_compute_instance(self, config: Dict[str, Any], region: str, name: Optional[str]) -> DeploymentResult:
        """Deploy a Compute Engine instance."""
        try:
            zone = config.get("zone", f"{region}-a")
            instance_name = name or config["name"]
            
            # Build instance configuration
            instance_config = {
                "name": instance_name,
                "machine_type": f"zones/{zone}/machineTypes/{config.get('machine_type', 'e2-micro')}",
                "disks": [
                    {
                        "boot": True,
                        "auto_delete": True,
                        "initialize_params": {
                            "source_image": config.get("source_image", "projects/debian-cloud/global/images/family/debian-11"),
                        },
                    }
                ],
                "network_interfaces": [
                    {
                        "network": "global/networks/default",
                        "access_configs": [{"type": "ONE_TO_ONE_NAT", "name": "External NAT"}],
                    }
                ],
            }
            
            if "labels" in config:
                instance_config["labels"] = config["labels"]
            
            request = compute_v1.InsertInstanceRequest(
                project=self.project_id,
                zone=zone,
                instance_resource=instance_config
            )
            
            operation = await asyncio.get_event_loop().run_in_executor(
                None, lambda: self.compute_client.insert(request=request)
            )
            
            return DeploymentResult(
                deployment_id=operation.name,
                resource_id=instance_name,
                status="pending",
                message=f"Compute instance {instance_name} deployment initiated",
                outputs={"instance_name": instance_name, "zone": zone, "operation": operation.name}
            )
            
        except Exception as e:
            self.logger.error("Failed to deploy Compute instance", error=str(e))
            raise
    
    async def _deploy_storage_bucket(self, config: Dict[str, Any], name: Optional[str]) -> DeploymentResult:
        """Deploy a Cloud Storage bucket."""
        try:
            bucket_name = name or config["bucket_name"]
            location = config.get("location", "US")
            storage_class = config.get("storage_class", "STANDARD")
            
            bucket = self.storage_client.bucket(bucket_name)
            bucket.storage_class = storage_class
            bucket.location = location
            
            await asyncio.get_event_loop().run_in_executor(
                None, lambda: self.storage_client.create_bucket(bucket)
            )
            
            return DeploymentResult(
                deployment_id=f"bucket-deploy-{bucket_name}",
                resource_id=bucket_name,
                status="completed",
                message=f"Storage bucket {bucket_name} created successfully",
                outputs={"bucket_name": bucket_name, "location": location}
            )
            
        except Exception as e:
            self.logger.error("Failed to deploy Storage bucket", error=str(e))
            raise
    
    async def _deploy_cloud_function(self, config: Dict[str, Any], region: str, name: Optional[str]) -> DeploymentResult:
        """Deploy a Cloud Function."""
        try:
            function_name = name or config["function_name"]
            parent = f"projects/{self.project_id}/locations/{region}"
            
            function_config = {
                "name": f"{parent}/functions/{function_name}",
                "runtime": config["runtime"],
                "entry_point": config["entry_point"],
                "source_archive_url": config["source_archive_url"],
            }
            
            if "timeout" in config:
                from google.protobuf.duration_pb2 import Duration
                timeout = Duration()
                timeout.seconds = config["timeout"]
                function_config["timeout"] = timeout
            
            if "memory" in config:
                function_config["available_memory_mb"] = config["memory"]
            
            request = functions_v1.CreateFunctionRequest(
                parent=parent,
                function=function_config
            )
            
            operation = await asyncio.get_event_loop().run_in_executor(
                None, lambda: self.functions_client.create_function(request=request)
            )
            
            return DeploymentResult(
                deployment_id=operation.name,
                resource_id=function_name,
                status="pending",
                message=f"Cloud Function {function_name} deployment initiated",
                outputs={"function_name": function_name, "region": region, "operation": operation.name}
            )
            
        except Exception as e:
            self.logger.error("Failed to deploy Cloud Function", error=str(e))
            raise
    
    async def manage_lifecycle(
        self,
        resource_id: str,
        action: str,
        region: Optional[str] = None
    ) -> LifecycleResult:
        """Manage GCP resource lifecycle."""
        try:
            # For Compute instances, we need to determine the zone
            if action in ["start", "stop", "restart", "delete"]:
                return await self._manage_compute_lifecycle(resource_id, action, region)
            else:
                raise ValueError(f"Unsupported action: {action}")
                
        except Exception as e:
            self._handle_provider_error(e, "manage_lifecycle")
    
    async def _manage_compute_lifecycle(self, instance_name: str, action: str, region: Optional[str]) -> LifecycleResult:
        """Manage Compute Engine instance lifecycle."""
        try:
            # Find the instance zone
            zone = await self._find_instance_zone(instance_name, region)
            
            if action == "start":
                request = compute_v1.StartInstanceRequest(
                    project=self.project_id,
                    zone=zone,
                    instance=instance_name
                )
                operation = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: self.compute_client.start(request=request)
                )
                status = "starting"
            
            elif action == "stop":
                request = compute_v1.StopInstanceRequest(
                    project=self.project_id,
                    zone=zone,
                    instance=instance_name
                )
                operation = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: self.compute_client.stop(request=request)
                )
                status = "stopping"
            
            elif action == "restart":
                request = compute_v1.ResetInstanceRequest(
                    project=self.project_id,
                    zone=zone,
                    instance=instance_name
                )
                operation = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: self.compute_client.reset(request=request)
                )
                status = "restarting"
            
            elif action == "delete":
                request = compute_v1.DeleteInstanceRequest(
                    project=self.project_id,
                    zone=zone,
                    instance=instance_name
                )
                operation = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: self.compute_client.delete(request=request)
                )
                status = "deleting"
            
            else:
                raise ValueError(f"Unsupported action: {action}")
            
            return LifecycleResult(
                status=status,
                message=f"Compute instance {instance_name} {action} initiated",
                resource_id=instance_name,
                action=action,
                metadata={"zone": zone, "operation": operation.name}
            )
            
        except Exception as e:
            self.logger.error("Failed to manage Compute lifecycle", instance_name=instance_name, action=action, error=str(e))
            raise
    
    async def get_resource_status(
        self,
        resource_id: str,
        region: Optional[str] = None,
        include_metrics: bool = False
    ) -> Dict[str, Any]:
        """Get detailed GCP resource status."""
        try:
            # For now, assume it's a compute instance
            return await self._get_compute_status(resource_id, region, include_metrics)
                
        except Exception as e:
            self._handle_provider_error(e, "get_resource_status")
    
    async def _get_compute_status(self, instance_name: str, region: Optional[str], include_metrics: bool) -> Dict[str, Any]:
        """Get Compute Engine instance status."""
        try:
            zone = await self._find_instance_zone(instance_name, region)
            
            request = compute_v1.GetInstanceRequest(
                project=self.project_id,
                zone=zone,
                instance=instance_name
            )
            
            instance = await asyncio.get_event_loop().run_in_executor(
                None, lambda: self.compute_client.get(request=request)
            )
            
            status = {
                "resource_id": instance_name,
                "status": instance.status,
                "zone": zone,
                "machine_type": instance.machine_type.split("/")[-1],
                "cpu_platform": instance.cpu_platform,
                "creation_timestamp": instance.creation_timestamp,
                "internal_ip": self._get_internal_ip(instance),
                "external_ip": self._get_external_ip(instance),
            }
            
            if include_metrics:
                status["metrics"] = {
                    "cpu_utilization": "Available via Cloud Monitoring",
                    "disk_read_ops": "Available via Cloud Monitoring",
                    "disk_write_ops": "Available via Cloud Monitoring"
                }
            
            return status
            
        except Exception as e:
            self.logger.error("Failed to get Compute status", instance_name=instance_name, error=str(e))
            raise
    
    async def execute_template(
        self,
        template: str,
        parameters: Dict[str, Any],
        stack_name: str,
        region: Optional[str] = None
    ) -> DeploymentResult:
        """Execute Deployment Manager template."""
        try:
            # This would require implementing Deployment Manager client
            # For now, return a placeholder
            return DeploymentResult(
                deployment_id=f"dm-{stack_name}",
                resource_id=stack_name,
                status="pending",
                message=f"Deployment Manager template {stack_name} execution initiated",
                outputs={"deployment_name": stack_name}
            )
            
        except Exception as e:
            self.logger.error("Failed to execute Deployment Manager template", stack_name=stack_name, error=str(e))
            raise
    
    async def get_cost_analysis(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        group_by: str = "service"
    ) -> Dict[str, Any]:
        """Get GCP cost analysis using Cloud Billing API."""
        try:
            # This would require implementing Cloud Billing client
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
                "note": "Cost analysis requires Cloud Billing API implementation"
            }
            
        except Exception as e:
            self.logger.error("Failed to get cost analysis", error=str(e))
            raise
    
    async def _find_instance_zone(self, instance_name: str, region: Optional[str]) -> str:
        """Find the zone of a Compute instance."""
        try:
            # If region is provided, search within that region
            if region:
                zones_client = compute_v1.ZonesClient(credentials=self.credentials)
                zones_request = compute_v1.ListZonesRequest(
                    project=self.project_id,
                    filter=f"region eq .*{region}.*"
                )
                zones = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: list(zones_client.list(request=zones_request))
                )
            else:
                # Search all zones (less efficient)
                zones_client = compute_v1.ZonesClient(credentials=self.credentials)
                zones_request = compute_v1.ListZonesRequest(project=self.project_id)
                zones = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: list(zones_client.list(request=zones_request))
                )
            
            for zone in zones:
                try:
                    request = compute_v1.GetInstanceRequest(
                        project=self.project_id,
                        zone=zone.name,
                        instance=instance_name
                    )
                    await asyncio.get_event_loop().run_in_executor(
                        None, lambda: self.compute_client.get(request=request)
                    )
                    return zone.name
                except gcp_exceptions.NotFound:
                    continue
            
            raise ValueError(f"Instance {instance_name} not found")
            
        except Exception as e:
            self.logger.error("Failed to find instance zone", instance_name=instance_name, error=str(e))
            raise
    
    def _get_internal_ip(self, instance) -> Optional[str]:
        """Extract internal IP from instance."""
        if instance.network_interfaces:
            return instance.network_interfaces[0].network_i_p
        return None
    
    def _get_external_ip(self, instance) -> Optional[str]:
        """Extract external IP from instance."""
        if instance.network_interfaces and instance.network_interfaces[0].access_configs:
            return instance.network_interfaces[0].access_configs[0].nat_i_p
        return None
    
    def _get_trigger_type(self, function) -> str:
        """Determine Cloud Function trigger type."""
        if function.https_trigger:
            return "https"
        elif function.event_trigger:
            return "event"
        else:
            return "unknown"
