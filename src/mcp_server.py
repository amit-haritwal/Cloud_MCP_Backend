"""
Core MCP Server Implementation for Cloud Resource Management

This module implements the Model Context Protocol (MCP) server that enables
AI agents to interact with cloud resources across multiple providers.
"""

import asyncio
import json
import logging
from typing import Any, Dict, List, Optional, Set
from datetime import datetime

import structlog
from mcp import stdio_server
from mcp.server import Server
from mcp.types import (
    CallToolRequest,
    CallToolResult,
    ListToolsRequest,
    ListToolsResult,
    Tool,
    TextContent,
    ImageContent,
    EmbeddedResource,
)

from src.cloud_providers.aws_provider import AWSProvider
from src.cloud_providers.gcp_provider import GCPProvider
from src.cloud_providers.azure_provider import AzureProvider
from src.cloud_providers.base_provider import CloudProvider
from src.security.auth_manager import AuthManager
from src.database.models import User, AuditLog
from src.database.connection import get_db_session
from src.config import settings

logger = structlog.get_logger(__name__)


class CloudMCPServer:
    """
    MCP Server for cloud resource management across multiple providers.
    
    This server provides tools for listing, deploying, and managing cloud resources
    through the Model Context Protocol, enabling AI agents to perform cloud operations.
    """
    
    def __init__(self):
        self.server = Server("cloud-mcp-control-platform")
        self.providers: Dict[str, CloudProvider] = {}
        self.auth_manager = AuthManager()
        self.is_running = False
        self.active_connections: Set[str] = set()
        
        # Register tool handlers
        self._register_tools()
        
        logger.info("Cloud MCP Server initialized")
    
    async def initialize(self):
        """Initialize cloud providers and server components."""
        try:
            # Initialize cloud providers
            self.providers = {
                "aws": AWSProvider(),
                "gcp": GCPProvider(),
                "azure": AzureProvider()
            }
            
            # Initialize each provider
            for name, provider in self.providers.items():
                try:
                    await provider.initialize()
                    logger.info(f"Initialized {name} provider")
                except Exception as e:
                    logger.error(f"Failed to initialize {name} provider", error=str(e))
            
            logger.info("Cloud MCP Server initialization complete")
            
        except Exception as e:
            logger.error("Failed to initialize Cloud MCP Server", error=str(e))
            raise
    
    def _register_tools(self):
        """Register all available MCP tools."""
        
        @self.server.list_tools()
        async def list_tools() -> ListToolsResult:
            """List all available tools for cloud management."""
            tools = [
                Tool(
                    name="list_resources",
                    description="List cloud resources with optional filters",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "provider": {
                                "type": "string",
                                "enum": ["aws", "gcp", "azure"],
                                "description": "Cloud provider to query"
                            },
                            "region": {
                                "type": "string",
                                "description": "Cloud region to filter by"
                            },
                            "resource_type": {
                                "type": "string",
                                "description": "Type of resource (e.g., 'instances', 'storage', 'functions')"
                            },
                            "filters": {
                                "type": "object",
                                "description": "Additional filters as key-value pairs"
                            }
                        },
                        "required": ["provider"]
                    }
                ),
                
                Tool(
                    name="deploy_resource",
                    description="Deploy a new cloud resource",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "provider": {
                                "type": "string",
                                "enum": ["aws", "gcp", "azure"],
                                "description": "Target cloud provider"
                            },
                            "resource_type": {
                                "type": "string",
                                "description": "Type of resource to deploy"
                            },
                            "config": {
                                "type": "object",
                                "description": "Resource configuration parameters"
                            },
                            "region": {
                                "type": "string",
                                "description": "Target region for deployment"
                            },
                            "name": {
                                "type": "string",
                                "description": "Name for the resource"
                            }
                        },
                        "required": ["provider", "resource_type", "config"]
                    }
                ),
                
                Tool(
                    name="manage_resource_lifecycle",
                    description="Manage resource lifecycle (start, stop, restart, delete)",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "provider": {
                                "type": "string",
                                "enum": ["aws", "gcp", "azure"]
                            },
                            "resource_id": {
                                "type": "string",
                                "description": "Unique resource identifier"
                            },
                            "action": {
                                "type": "string",
                                "enum": ["start", "stop", "restart", "delete"],
                                "description": "Lifecycle action to perform"
                            },
                            "region": {
                                "type": "string",
                                "description": "Resource region"
                            }
                        },
                        "required": ["provider", "resource_id", "action"]
                    }
                ),
                
                Tool(
                    name="get_resource_status",
                    description="Get detailed status and metrics for a specific resource",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "provider": {
                                "type": "string",
                                "enum": ["aws", "gcp", "azure"]
                            },
                            "resource_id": {
                                "type": "string",
                                "description": "Unique resource identifier"
                            },
                            "region": {
                                "type": "string",
                                "description": "Resource region"
                            },
                            "include_metrics": {
                                "type": "boolean",
                                "description": "Include performance metrics",
                                "default": False
                            }
                        },
                        "required": ["provider", "resource_id"]
                    }
                ),
                
                Tool(
                    name="execute_deployment_template",
                    description="Execute a deployment template (CloudFormation, ARM, Deployment Manager)",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "provider": {
                                "type": "string",
                                "enum": ["aws", "gcp", "azure"]
                            },
                            "template": {
                                "type": "string",
                                "description": "Template content or reference"
                            },
                            "parameters": {
                                "type": "object",
                                "description": "Template parameters"
                            },
                            "stack_name": {
                                "type": "string",
                                "description": "Name for the deployment stack"
                            },
                            "region": {
                                "type": "string",
                                "description": "Target region"
                            }
                        },
                        "required": ["provider", "template", "stack_name"]
                    }
                ),
                
                Tool(
                    name="get_cost_analysis",
                    description="Get cost analysis and billing information",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "provider": {
                                "type": "string",
                                "enum": ["aws", "gcp", "azure"]
                            },
                            "start_date": {
                                "type": "string",
                                "format": "date",
                                "description": "Start date for cost analysis (YYYY-MM-DD)"
                            },
                            "end_date": {
                                "type": "string",
                                "format": "date",
                                "description": "End date for cost analysis (YYYY-MM-DD)"
                            },
                            "group_by": {
                                "type": "string",
                                "enum": ["service", "region", "resource_type"],
                                "description": "How to group cost data"
                            }
                        },
                        "required": ["provider"]
                    }
                )
            ]
            
            return ListToolsResult(tools=tools)
        
        @self.server.call_tool()
        async def call_tool(name: str, arguments: Dict[str, Any]) -> CallToolResult:
            """Handle tool execution requests."""
            try:
                # Log the tool call for audit
                await self._log_tool_call(name, arguments)
                
                # Route to appropriate handler
                if name == "list_resources":
                    result = await self._handle_list_resources(arguments)
                elif name == "deploy_resource":
                    result = await self._handle_deploy_resource(arguments)
                elif name == "manage_resource_lifecycle":
                    result = await self._handle_manage_lifecycle(arguments)
                elif name == "get_resource_status":
                    result = await self._handle_get_status(arguments)
                elif name == "execute_deployment_template":
                    result = await self._handle_execute_template(arguments)
                elif name == "get_cost_analysis":
                    result = await self._handle_cost_analysis(arguments)
                else:
                    raise ValueError(f"Unknown tool: {name}")
                
                return CallToolResult(
                    content=[TextContent(type="text", text=json.dumps(result, indent=2))]
                )
                
            except Exception as e:
                logger.error(f"Tool execution failed", tool=name, error=str(e))
                return CallToolResult(
                    content=[TextContent(type="text", text=f"Error: {str(e)}")],
                    isError=True
                )
    
    async def _handle_list_resources(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """Handle list_resources tool call."""
        provider_name = arguments["provider"]
        region = arguments.get("region")
        resource_type = arguments.get("resource_type")
        filters = arguments.get("filters", {})
        
        provider = self.providers.get(provider_name)
        if not provider:
            raise ValueError(f"Provider {provider_name} not available")
        
        resources = await provider.list_resources(
            region=region,
            resource_type=resource_type,
            filters=filters
        )
        
        return {
            "provider": provider_name,
            "region": region,
            "resource_type": resource_type,
            "count": len(resources),
            "resources": resources,
            "timestamp": datetime.utcnow().isoformat()
        }
    
    async def _handle_deploy_resource(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """Handle deploy_resource tool call."""
        provider_name = arguments["provider"]
        resource_type = arguments["resource_type"]
        config = arguments["config"]
        region = arguments.get("region")
        name = arguments.get("name")
        
        provider = self.providers.get(provider_name)
        if not provider:
            raise ValueError(f"Provider {provider_name} not available")
        
        deployment_result = await provider.deploy_resource(
            resource_type=resource_type,
            config=config,
            region=region,
            name=name
        )
        
        return {
            "provider": provider_name,
            "resource_type": resource_type,
            "deployment_id": deployment_result.get("deployment_id"),
            "resource_id": deployment_result.get("resource_id"),
            "status": deployment_result.get("status"),
            "region": region,
            "timestamp": datetime.utcnow().isoformat()
        }
    
    async def _handle_manage_lifecycle(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """Handle manage_resource_lifecycle tool call."""
        provider_name = arguments["provider"]
        resource_id = arguments["resource_id"]
        action = arguments["action"]
        region = arguments.get("region")
        
        provider = self.providers.get(provider_name)
        if not provider:
            raise ValueError(f"Provider {provider_name} not available")
        
        result = await provider.manage_lifecycle(
            resource_id=resource_id,
            action=action,
            region=region
        )
        
        return {
            "provider": provider_name,
            "resource_id": resource_id,
            "action": action,
            "status": result.get("status"),
            "message": result.get("message"),
            "timestamp": datetime.utcnow().isoformat()
        }
    
    async def _handle_get_status(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """Handle get_resource_status tool call."""
        provider_name = arguments["provider"]
        resource_id = arguments["resource_id"]
        region = arguments.get("region")
        include_metrics = arguments.get("include_metrics", False)
        
        provider = self.providers.get(provider_name)
        if not provider:
            raise ValueError(f"Provider {provider_name} not available")
        
        status = await provider.get_resource_status(
            resource_id=resource_id,
            region=region,
            include_metrics=include_metrics
        )
        
        return {
            "provider": provider_name,
            "resource_id": resource_id,
            "status": status,
            "timestamp": datetime.utcnow().isoformat()
        }
    
    async def _handle_execute_template(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """Handle execute_deployment_template tool call."""
        provider_name = arguments["provider"]
        template = arguments["template"]
        parameters = arguments.get("parameters", {})
        stack_name = arguments["stack_name"]
        region = arguments.get("region")
        
        provider = self.providers.get(provider_name)
        if not provider:
            raise ValueError(f"Provider {provider_name} not available")
        
        result = await provider.execute_template(
            template=template,
            parameters=parameters,
            stack_name=stack_name,
            region=region
        )
        
        return {
            "provider": provider_name,
            "stack_name": stack_name,
            "deployment_id": result.get("deployment_id"),
            "status": result.get("status"),
            "outputs": result.get("outputs"),
            "timestamp": datetime.utcnow().isoformat()
        }
    
    async def _handle_cost_analysis(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """Handle get_cost_analysis tool call."""
        provider_name = arguments["provider"]
        start_date = arguments.get("start_date")
        end_date = arguments.get("end_date")
        group_by = arguments.get("group_by", "service")
        
        provider = self.providers.get(provider_name)
        if not provider:
            raise ValueError(f"Provider {provider_name} not available")
        
        cost_data = await provider.get_cost_analysis(
            start_date=start_date,
            end_date=end_date,
            group_by=group_by
        )
        
        return {
            "provider": provider_name,
            "period": {
                "start_date": start_date,
                "end_date": end_date
            },
            "group_by": group_by,
            "cost_data": cost_data,
            "timestamp": datetime.utcnow().isoformat()
        }
    
    async def _log_tool_call(self, tool_name: str, arguments: Dict[str, Any]):
        """Log tool calls for audit purposes."""
        try:
            async with get_db_session() as session:
                audit_log = AuditLog(
                    action=f"mcp_tool_call:{tool_name}",
                    resource_type="mcp_tool",
                    provider=arguments.get("provider"),
                    result="pending",
                    metadata={
                        "tool_name": tool_name,
                        "arguments": arguments,
                        "timestamp": datetime.utcnow().isoformat()
                    }
                )
                session.add(audit_log)
                await session.commit()
        except Exception as e:
            logger.warning("Failed to log tool call", error=str(e))
    
    async def start_server(self):
        """Start the MCP server."""
        try:
            self.is_running = True
            logger.info("Starting MCP server", port=settings.MCP_PORT)
            
            # Create server socket and run
            await stdio_server(self.server)
            
        except Exception as e:
            logger.error("MCP server error", error=str(e))
            self.is_running = False
            raise
    
    async def shutdown(self):
        """Shutdown the MCP server gracefully."""
        logger.info("Shutting down MCP server")
        self.is_running = False
        
        # Close all provider connections
        for provider in self.providers.values():
            try:
                await provider.cleanup()
            except Exception as e:
                logger.warning(f"Error cleaning up provider", error=str(e))
    
    def get_connection_count(self) -> int:
        """Get the number of active MCP connections."""
        return len(self.active_connections)
    
    def get_available_tools(self) -> List[str]:
        """Get list of available tool names."""
        return [
            "list_resources",
            "deploy_resource", 
            "manage_resource_lifecycle",
            "get_resource_status",
            "execute_deployment_template",
            "get_cost_analysis"
        ]
