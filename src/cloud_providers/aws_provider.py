"""
AWS Cloud Provider Implementation

This module implements the AWS cloud provider interface using boto3,
supporting EC2, S3, Lambda, and other AWS services.
"""

import asyncio
from typing import Any, Dict, List, Optional
from datetime import datetime, timedelta
import json

import boto3
import structlog
from botocore.exceptions import ClientError, NoCredentialsError

from .base_provider import CloudProvider, CloudResource, DeploymentResult, LifecycleResult
from src.config import settings

logger = structlog.get_logger(__name__)


class AWSProvider(CloudProvider):
    """AWS cloud provider implementation using boto3."""
    
    def __init__(self):
        super().__init__("aws")
        self.session = None
        self.ec2_client = None
        self.s3_client = None
        self.lambda_client = None
        self.cloudformation_client = None
        self.cost_explorer_client = None
        self.region = settings.AWS_REGION
    
    async def initialize(self, credentials: Optional[Dict[str, Any]] = None):
        """Initialize AWS clients with credentials."""
        try:
            if credentials:
                self.session = boto3.Session(
                    aws_access_key_id=credentials.get("access_key_id"),
                    aws_secret_access_key=credentials.get("secret_access_key"),
                    aws_session_token=credentials.get("session_token"),
                    region_name=credentials.get("region", self.region)
                )
            else:
                # Use default credentials (environment, IAM role, etc.)
                self.session = boto3.Session(region_name=self.region)
            
            # Initialize service clients
            self.ec2_client = self.session.client("ec2")
            self.s3_client = self.session.client("s3")
            self.lambda_client = self.session.client("lambda")
            self.cloudformation_client = self.session.client("cloudformation")
            self.cost_explorer_client = self.session.client("ce", region_name="us-east-1")  # Cost Explorer is only in us-east-1
            
            # Test connection
            await self._test_connection()
            
            self.is_initialized = True
            self.logger.info("AWS provider initialized successfully")
            
        except Exception as e:
            self.logger.error("Failed to initialize AWS provider", error=str(e))
            raise
    
    async def _test_connection(self):
        """Test AWS connection by making a simple API call."""
        try:
            # Test EC2 connection
            response = await asyncio.get_event_loop().run_in_executor(
                None, self.ec2_client.describe_regions
            )
            self.logger.debug("AWS connection test successful", regions_count=len(response["Regions"]))
        except Exception as e:
            self.logger.error("AWS connection test failed", error=str(e))
            raise
    
    async def list_resources(
        self,
        region: Optional[str] = None,
        resource_type: Optional[str] = None,
        filters: Optional[Dict[str, Any]] = None
    ) -> List[CloudResource]:
        """List AWS resources with filtering."""
        try:
            target_region = self._normalize_region(region) or self.region
            resources = []
            
            if not resource_type or resource_type == "instances":
                instances = await self._list_ec2_instances(target_region, filters)
                resources.extend(instances)
            
            if not resource_type or resource_type == "storage":
                buckets = await self._list_s3_buckets(filters)
                resources.extend(buckets)
            
            if not resource_type or resource_type == "functions":
                functions = await self._list_lambda_functions(target_region, filters)
                resources.extend(functions)
            
            self.logger.info(
                "Listed AWS resources",
                region=target_region,
                resource_type=resource_type,
                count=len(resources)
            )
            
            return resources
            
        except Exception as e:
            self._handle_provider_error(e, "list_resources")
    
    async def _list_ec2_instances(self, region: str, filters: Optional[Dict[str, Any]] = None) -> List[CloudResource]:
        """List EC2 instances in a specific region."""
        try:
            ec2_client = self.session.client("ec2", region_name=region)
            
            # Build AWS filters from our filters
            aws_filters = []
            if filters:
                for key, value in filters.items():
                    if key == "state":
                        aws_filters.append({"Name": "instance-state-name", "Values": [value]})
                    elif key == "instance_type":
                        aws_filters.append({"Name": "instance-type", "Values": [value]})
            
            response = await asyncio.get_event_loop().run_in_executor(
                None, 
                lambda: ec2_client.describe_instances(Filters=aws_filters) if aws_filters else ec2_client.describe_instances()
            )
            
            instances = []
            for reservation in response["Reservations"]:
                for instance in reservation["Instances"]:
                    resource = CloudResource(
                        id=instance["InstanceId"],
                        name=self._get_instance_name(instance),
                        type="ec2_instance",
                        status=instance["State"]["Name"],
                        region=region,
                        provider="aws",
                        created_at=instance.get("LaunchTime"),
                        metadata={
                            "instance_type": instance.get("InstanceType"),
                            "vpc_id": instance.get("VpcId"),
                            "subnet_id": instance.get("SubnetId"),
                            "public_ip": instance.get("PublicIpAddress"),
                            "private_ip": instance.get("PrivateIpAddress"),
                            "platform": instance.get("Platform"),
                            "architecture": instance.get("Architecture"),
                        },
                        tags=self._extract_tags(instance.get("Tags", []))
                    )
                    instances.append(resource)
            
            return instances
            
        except Exception as e:
            self.logger.error("Failed to list EC2 instances", region=region, error=str(e))
            raise
    
    async def _list_s3_buckets(self, filters: Optional[Dict[str, Any]] = None) -> List[CloudResource]:
        """List S3 buckets."""
        try:
            response = await asyncio.get_event_loop().run_in_executor(
                None, self.s3_client.list_buckets
            )
            
            buckets = []
            for bucket in response["Buckets"]:
                # Get bucket region
                try:
                    location_response = await asyncio.get_event_loop().run_in_executor(
                        None, self.s3_client.get_bucket_location, bucket["Name"]
                    )
                    bucket_region = location_response.get("LocationConstraint") or "us-east-1"
                except Exception:
                    bucket_region = "unknown"
                
                # Apply filters
                if filters:
                    if "region" in filters and bucket_region != filters["region"]:
                        continue
                
                resource = CloudResource(
                    id=bucket["Name"],
                    name=bucket["Name"],
                    type="s3_bucket",
                    status="active",
                    region=bucket_region,
                    provider="aws",
                    created_at=bucket["CreationDate"],
                    metadata={
                        "bucket_type": "standard"
                    }
                )
                buckets.append(resource)
            
            return buckets
            
        except Exception as e:
            self.logger.error("Failed to list S3 buckets", error=str(e))
            raise
    
    async def _list_lambda_functions(self, region: str, filters: Optional[Dict[str, Any]] = None) -> List[CloudResource]:
        """List Lambda functions in a specific region."""
        try:
            lambda_client = self.session.client("lambda", region_name=region)
            
            response = await asyncio.get_event_loop().run_in_executor(
                None, lambda_client.list_functions
            )
            
            functions = []
            for function in response["Functions"]:
                # Apply filters
                if filters:
                    if "runtime" in filters and function.get("Runtime") != filters["runtime"]:
                        continue
                
                resource = CloudResource(
                    id=function["FunctionName"],
                    name=function["FunctionName"],
                    type="lambda_function",
                    status=function["State"],
                    region=region,
                    provider="aws",
                    created_at=datetime.fromisoformat(function["LastModified"].replace("Z", "+00:00")),
                    metadata={
                        "runtime": function.get("Runtime"),
                        "handler": function.get("Handler"),
                        "memory_size": function.get("MemorySize"),
                        "timeout": function.get("Timeout"),
                        "code_size": function.get("CodeSize"),
                        "role": function.get("Role"),
                    }
                )
                functions.append(resource)
            
            return functions
            
        except Exception as e:
            self.logger.error("Failed to list Lambda functions", region=region, error=str(e))
            raise
    
    async def deploy_resource(
        self,
        resource_type: str,
        config: Dict[str, Any],
        region: Optional[str] = None,
        name: Optional[str] = None
    ) -> DeploymentResult:
        """Deploy a new AWS resource."""
        try:
            target_region = self._normalize_region(region) or self.region
            
            if resource_type == "ec2_instance":
                return await self._deploy_ec2_instance(config, target_region, name)
            elif resource_type == "s3_bucket":
                return await self._deploy_s3_bucket(config, name)
            elif resource_type == "lambda_function":
                return await self._deploy_lambda_function(config, target_region, name)
            else:
                raise ValueError(f"Unsupported resource type: {resource_type}")
                
        except Exception as e:
            self._handle_provider_error(e, "deploy_resource")
    
    async def _deploy_ec2_instance(self, config: Dict[str, Any], region: str, name: Optional[str]) -> DeploymentResult:
        """Deploy an EC2 instance."""
        try:
            ec2_client = self.session.client("ec2", region_name=region)
            
            # Build instance configuration
            run_params = {
                "ImageId": config["image_id"],
                "InstanceType": config.get("instance_type", "t3.micro"),
                "MinCount": 1,
                "MaxCount": 1,
            }
            
            if "key_name" in config:
                run_params["KeyName"] = config["key_name"]
            
            if "security_groups" in config:
                run_params["SecurityGroups"] = config["security_groups"]
            
            if "subnet_id" in config:
                run_params["SubnetId"] = config["subnet_id"]
            
            # Add tags
            tag_specifications = []
            if name:
                tag_specifications.append({
                    "ResourceType": "instance",
                    "Tags": [{"Key": "Name", "Value": name}]
                })
            
            if tag_specifications:
                run_params["TagSpecifications"] = tag_specifications
            
            response = await asyncio.get_event_loop().run_in_executor(
                None, lambda: ec2_client.run_instances(**run_params)
            )
            
            instance_id = response["Instances"][0]["InstanceId"]
            
            return DeploymentResult(
                deployment_id=f"ec2-deploy-{instance_id}",
                resource_id=instance_id,
                status="pending",
                message=f"EC2 instance {instance_id} deployment initiated",
                outputs={"instance_id": instance_id, "region": region}
            )
            
        except Exception as e:
            self.logger.error("Failed to deploy EC2 instance", error=str(e))
            raise
    
    async def _deploy_s3_bucket(self, config: Dict[str, Any], name: Optional[str]) -> DeploymentResult:
        """Deploy an S3 bucket."""
        try:
            bucket_name = name or config["bucket_name"]
            
            create_params = {"Bucket": bucket_name}
            
            # Add region configuration
            region = config.get("region", self.region)
            if region != "us-east-1":
                create_params["CreateBucketConfiguration"] = {"LocationConstraint": region}
            
            response = await asyncio.get_event_loop().run_in_executor(
                None, lambda: self.s3_client.create_bucket(**create_params)
            )
            
            return DeploymentResult(
                deployment_id=f"s3-deploy-{bucket_name}",
                resource_id=bucket_name,
                status="completed",
                message=f"S3 bucket {bucket_name} created successfully",
                outputs={"bucket_name": bucket_name, "region": region}
            )
            
        except Exception as e:
            self.logger.error("Failed to deploy S3 bucket", error=str(e))
            raise
    
    async def _deploy_lambda_function(self, config: Dict[str, Any], region: str, name: Optional[str]) -> DeploymentResult:
        """Deploy a Lambda function."""
        try:
            lambda_client = self.session.client("lambda", region_name=region)
            function_name = name or config["function_name"]
            
            create_params = {
                "FunctionName": function_name,
                "Runtime": config["runtime"],
                "Role": config["role"],
                "Handler": config["handler"],
                "Code": config["code"],
            }
            
            if "description" in config:
                create_params["Description"] = config["description"]
            
            if "timeout" in config:
                create_params["Timeout"] = config["timeout"]
            
            if "memory_size" in config:
                create_params["MemorySize"] = config["memory_size"]
            
            response = await asyncio.get_event_loop().run_in_executor(
                None, lambda: lambda_client.create_function(**create_params)
            )
            
            return DeploymentResult(
                deployment_id=f"lambda-deploy-{function_name}",
                resource_id=function_name,
                status="completed",
                message=f"Lambda function {function_name} created successfully",
                outputs={
                    "function_name": function_name,
                    "function_arn": response["FunctionArn"],
                    "region": region
                }
            )
            
        except Exception as e:
            self.logger.error("Failed to deploy Lambda function", error=str(e))
            raise
    
    async def manage_lifecycle(
        self,
        resource_id: str,
        action: str,
        region: Optional[str] = None
    ) -> LifecycleResult:
        """Manage AWS resource lifecycle."""
        try:
            target_region = self._normalize_region(region) or self.region
            
            # Determine resource type from ID pattern
            if resource_id.startswith("i-"):
                return await self._manage_ec2_lifecycle(resource_id, action, target_region)
            elif resource_id.startswith("lambda-") or not resource_id.startswith(("i-", "vol-")):
                return await self._manage_lambda_lifecycle(resource_id, action, target_region)
            else:
                raise ValueError(f"Unknown resource type for ID: {resource_id}")
                
        except Exception as e:
            self._handle_provider_error(e, "manage_lifecycle")
    
    async def _manage_ec2_lifecycle(self, instance_id: str, action: str, region: str) -> LifecycleResult:
        """Manage EC2 instance lifecycle."""
        try:
            ec2_client = self.session.client("ec2", region_name=region)
            
            if action == "start":
                response = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: ec2_client.start_instances(InstanceIds=[instance_id])
                )
                status = "starting"
            elif action == "stop":
                response = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: ec2_client.stop_instances(InstanceIds=[instance_id])
                )
                status = "stopping"
            elif action == "restart":
                response = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: ec2_client.reboot_instances(InstanceIds=[instance_id])
                )
                status = "rebooting"
            elif action == "delete":
                response = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: ec2_client.terminate_instances(InstanceIds=[instance_id])
                )
                status = "terminating"
            else:
                raise ValueError(f"Unsupported action: {action}")
            
            return LifecycleResult(
                status=status,
                message=f"EC2 instance {instance_id} {action} initiated",
                resource_id=instance_id,
                action=action,
                metadata={"region": region}
            )
            
        except Exception as e:
            self.logger.error("Failed to manage EC2 lifecycle", instance_id=instance_id, action=action, error=str(e))
            raise
    
    async def _manage_lambda_lifecycle(self, function_name: str, action: str, region: str) -> LifecycleResult:
        """Manage Lambda function lifecycle."""
        try:
            lambda_client = self.session.client("lambda", region_name=region)
            
            if action == "delete":
                response = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: lambda_client.delete_function(FunctionName=function_name)
                )
                status = "deleted"
                message = f"Lambda function {function_name} deleted successfully"
            else:
                raise ValueError(f"Unsupported action for Lambda: {action}")
            
            return LifecycleResult(
                status=status,
                message=message,
                resource_id=function_name,
                action=action,
                metadata={"region": region}
            )
            
        except Exception as e:
            self.logger.error("Failed to manage Lambda lifecycle", function_name=function_name, action=action, error=str(e))
            raise
    
    async def get_resource_status(
        self,
        resource_id: str,
        region: Optional[str] = None,
        include_metrics: bool = False
    ) -> Dict[str, Any]:
        """Get detailed AWS resource status."""
        try:
            target_region = self._normalize_region(region) or self.region
            
            if resource_id.startswith("i-"):
                return await self._get_ec2_status(resource_id, target_region, include_metrics)
            elif not resource_id.startswith(("i-", "vol-")):
                return await self._get_lambda_status(resource_id, target_region, include_metrics)
            else:
                raise ValueError(f"Unknown resource type for ID: {resource_id}")
                
        except Exception as e:
            self._handle_provider_error(e, "get_resource_status")
    
    async def _get_ec2_status(self, instance_id: str, region: str, include_metrics: bool) -> Dict[str, Any]:
        """Get EC2 instance status."""
        try:
            ec2_client = self.session.client("ec2", region_name=region)
            
            response = await asyncio.get_event_loop().run_in_executor(
                None, lambda: ec2_client.describe_instances(InstanceIds=[instance_id])
            )
            
            instance = response["Reservations"][0]["Instances"][0]
            
            status = {
                "resource_id": instance_id,
                "state": instance["State"]["Name"],
                "instance_type": instance.get("InstanceType"),
                "launch_time": instance.get("LaunchTime").isoformat() if instance.get("LaunchTime") else None,
                "public_ip": instance.get("PublicIpAddress"),
                "private_ip": instance.get("PrivateIpAddress"),
                "vpc_id": instance.get("VpcId"),
                "subnet_id": instance.get("SubnetId"),
                "region": region,
            }
            
            if include_metrics:
                # Add CloudWatch metrics (simplified)
                status["metrics"] = {
                    "cpu_utilization": "Available via CloudWatch",
                    "network_in": "Available via CloudWatch",
                    "network_out": "Available via CloudWatch"
                }
            
            return status
            
        except Exception as e:
            self.logger.error("Failed to get EC2 status", instance_id=instance_id, error=str(e))
            raise
    
    async def _get_lambda_status(self, function_name: str, region: str, include_metrics: bool) -> Dict[str, Any]:
        """Get Lambda function status."""
        try:
            lambda_client = self.session.client("lambda", region_name=region)
            
            response = await asyncio.get_event_loop().run_in_executor(
                None, lambda: lambda_client.get_function(FunctionName=function_name)
            )
            
            function_config = response["Configuration"]
            
            status = {
                "resource_id": function_name,
                "state": function_config["State"],
                "runtime": function_config.get("Runtime"),
                "handler": function_config.get("Handler"),
                "memory_size": function_config.get("MemorySize"),
                "timeout": function_config.get("Timeout"),
                "last_modified": function_config.get("LastModified"),
                "version": function_config.get("Version"),
                "region": region,
            }
            
            if include_metrics:
                status["metrics"] = {
                    "invocations": "Available via CloudWatch",
                    "duration": "Available via CloudWatch",
                    "errors": "Available via CloudWatch"
                }
            
            return status
            
        except Exception as e:
            self.logger.error("Failed to get Lambda status", function_name=function_name, error=str(e))
            raise
    
    async def execute_template(
        self,
        template: str,
        parameters: Dict[str, Any],
        stack_name: str,
        region: Optional[str] = None
    ) -> DeploymentResult:
        """Execute CloudFormation template."""
        try:
            target_region = self._normalize_region(region) or self.region
            cf_client = self.session.client("cloudformation", region_name=target_region)
            
            # Prepare parameters for CloudFormation
            cf_parameters = [
                {"ParameterKey": key, "ParameterValue": str(value)}
                for key, value in parameters.items()
            ]
            
            # Create stack
            response = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: cf_client.create_stack(
                    StackName=stack_name,
                    TemplateBody=template if template.startswith("{") else template,
                    Parameters=cf_parameters,
                    Capabilities=["CAPABILITY_IAM", "CAPABILITY_NAMED_IAM"]
                )
            )
            
            return DeploymentResult(
                deployment_id=response["StackId"],
                resource_id=stack_name,
                status="pending",
                message=f"CloudFormation stack {stack_name} creation initiated",
                outputs={"stack_id": response["StackId"], "region": target_region}
            )
            
        except Exception as e:
            self.logger.error("Failed to execute CloudFormation template", stack_name=stack_name, error=str(e))
            raise
    
    async def get_cost_analysis(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        group_by: str = "service"
    ) -> Dict[str, Any]:
        """Get AWS cost analysis using Cost Explorer."""
        try:
            # Default to last 30 days if no dates provided
            if not end_date:
                end_date = datetime.now().strftime("%Y-%m-%d")
            if not start_date:
                start_date = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
            
            # Map our group_by to AWS dimensions
            dimension_map = {
                "service": "SERVICE",
                "region": "REGION",
                "resource_type": "USAGE_TYPE"
            }
            
            dimension = dimension_map.get(group_by, "SERVICE")
            
            response = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: self.cost_explorer_client.get_cost_and_usage(
                    TimePeriod={
                        "Start": start_date,
                        "End": end_date
                    },
                    Granularity="DAILY",
                    Metrics=["BlendedCost"],
                    GroupBy=[{"Type": "DIMENSION", "Key": dimension}]
                )
            )
            
            return {
                "period": {"start": start_date, "end": end_date},
                "group_by": group_by,
                "currency": "USD",
                "results": response["ResultsByTime"],
                "total": sum(
                    float(result["Total"]["BlendedCost"]["Amount"])
                    for result in response["ResultsByTime"]
                )
            }
            
        except Exception as e:
            self.logger.error("Failed to get cost analysis", error=str(e))
            raise
    
    def _get_instance_name(self, instance: Dict[str, Any]) -> str:
        """Extract instance name from tags."""
        tags = instance.get("Tags", [])
        for tag in tags:
            if tag["Key"] == "Name":
                return tag["Value"]
        return instance["InstanceId"]
    
    def _extract_tags(self, aws_tags: List[Dict[str, str]]) -> Dict[str, str]:
        """Convert AWS tags format to standard dictionary."""
        return {tag["Key"]: tag["Value"] for tag in aws_tags}
