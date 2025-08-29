"""
Database Models for Cloud MCP Control Platform

This module defines SQLAlchemy models for the database schema,
including users, resources, deployments, and audit logs.
"""

from datetime import datetime
from typing import Dict, Any, Optional
import json

from sqlalchemy import Column, Integer, String, DateTime, Text, Boolean, JSON, ForeignKey
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from sqlalchemy.types import TypeDecorator, VARCHAR

Base = declarative_base()


class JSONType(TypeDecorator):
    """SQLAlchemy type for JSON columns that handles serialization."""
    
    impl = VARCHAR
    cache_ok = True
    
    def process_bind_param(self, value, dialect):
        if value is not None:
            return json.dumps(value)
        return value
    
    def process_result_value(self, value, dialect):
        if value is not None:
            return json.loads(value)
        return value


class User(Base):
    """User model for authentication and authorization."""
    
    __tablename__ = "users"
    
    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(50), unique=True, index=True, nullable=False)
    email = Column(String(100), unique=True, index=True, nullable=False)
    password_hash = Column(String(255), nullable=False)
    roles = Column(JSONType, default=list)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    last_login = Column(DateTime(timezone=True), nullable=True)
    
    # Relationships
    deployments = relationship("Deployment", back_populates="user")
    audit_logs = relationship("AuditLog", back_populates="user")
    
    def __repr__(self):
        return f"<User(id={self.id}, username='{self.username}', email='{self.email}')>"
    
    def has_role(self, role: str) -> bool:
        """Check if user has a specific role."""
        return role in (self.roles or [])
    
    def add_role(self, role: str):
        """Add a role to the user."""
        if not self.roles:
            self.roles = []
        if role not in self.roles:
            self.roles.append(role)
    
    def remove_role(self, role: str):
        """Remove a role from the user."""
        if self.roles and role in self.roles:
            self.roles.remove(role)


class Resource(Base):
    """Resource model for tracking cloud resources."""
    
    __tablename__ = "resources"
    
    id = Column(String(255), primary_key=True)  # Cloud provider resource ID
    name = Column(String(100), nullable=False, index=True)
    provider = Column(String(20), nullable=False, index=True)
    resource_type = Column(String(50), nullable=False, index=True)
    region = Column(String(50), nullable=False, index=True)
    status = Column(String(20), default="pending", index=True)
    config = Column(JSONType, nullable=False)
    meta_data = Column(JSONType, default=dict)
    tags = Column(JSONType, default=dict)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    last_checked = Column(DateTime(timezone=True), nullable=True)
    
    # Relationships
    user = relationship("User")
    deployments = relationship("DeploymentResource", back_populates="resource")
    
    def __repr__(self):
        return f"<Resource(id='{self.id}', name='{self.name}', type='{self.resource_type}', provider='{self.provider}')>"
    
    def update_status(self, new_status: str):
        """Update resource status and last_checked timestamp."""
        self.status = new_status
        self.last_checked = datetime.utcnow()
    
    def add_tag(self, key: str, value: str):
        """Add or update a tag."""
        if not self.tags:
            self.tags = {}
        self.tags[key] = value
    
    def remove_tag(self, key: str):
        """Remove a tag."""
        if self.tags and key in self.tags:
            del self.tags[key]


class Deployment(Base):
    """Deployment model for tracking deployment operations."""
    
    __tablename__ = "deployments"
    
    id = Column(String(255), primary_key=True)  # UUID or deployment ID
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    template_name = Column(String(100), nullable=True)
    provider = Column(String(20), nullable=False, index=True)
    region = Column(String(50), nullable=False, index=True)
    status = Column(String(20), default="pending", index=True)
    config = Column(JSONType, nullable=False)
    outputs = Column(JSONType, default=dict)
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    
    # Relationships
    user = relationship("User", back_populates="deployments")
    resources = relationship("DeploymentResource", back_populates="deployment")
    
    def __repr__(self):
        return f"<Deployment(id='{self.id}', provider='{self.provider}', status='{self.status}')>"
    
    def update_status(self, new_status: str, error_message: Optional[str] = None):
        """Update deployment status and timestamps."""
        self.status = new_status
        if error_message:
            self.error_message = error_message
        
        if new_status == "running" and not self.started_at:
            self.started_at = datetime.utcnow()
        elif new_status in ["completed", "failed", "cancelled"]:
            self.completed_at = datetime.utcnow()
    
    @property
    def duration(self) -> Optional[float]:
        """Calculate deployment duration in seconds."""
        if self.started_at and self.completed_at:
            return (self.completed_at - self.started_at).total_seconds()
        return None


class DeploymentResource(Base):
    """Association table for deployment-resource relationships."""
    
    __tablename__ = "deployment_resources"
    
    id = Column(Integer, primary_key=True)
    deployment_id = Column(String(255), ForeignKey("deployments.id"), nullable=False)
    resource_id = Column(String(255), ForeignKey("resources.id"), nullable=False)
    role = Column(String(50), default="created")  # created, modified, deleted
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    
    # Relationships
    deployment = relationship("Deployment", back_populates="resources")
    resource = relationship("Resource", back_populates="deployments")
    
    def __repr__(self):
        return f"<DeploymentResource(deployment='{self.deployment_id}', resource='{self.resource_id}', role='{self.role}')>"


class AuditLog(Base):
    """Audit log model for tracking all system operations."""
    
    __tablename__ = "audit_logs"
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    action = Column(String(100), nullable=False, index=True)
    resource_id = Column(String(255), nullable=True, index=True)
    resource_type = Column(String(50), nullable=True, index=True)
    provider = Column(String(20), nullable=True, index=True)
    result = Column(String(20), nullable=False, index=True)  # success, error, pending
    meta_data = Column(JSONType, default=dict)
    ip_address = Column(String(45), nullable=True)  # Support IPv6
    user_agent = Column(Text, nullable=True)
    timestamp = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    
    # Relationships
    user = relationship("User", back_populates="audit_logs")
    
    def __repr__(self):
        return f"<AuditLog(id={self.id}, action='{self.action}', result='{self.result}', timestamp='{self.timestamp}')>"
    
    @classmethod
    def create_log(
        cls,
        action: str,
        result: str,
        user_id: Optional[int] = None,
        resource_id: Optional[str] = None,
        resource_type: Optional[str] = None,
        provider: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None
    ):
        """Create a new audit log entry."""
        return cls(
            user_id=user_id,
            action=action,
            resource_id=resource_id,
            resource_type=resource_type,
            provider=provider,
            result=result,
            meta_data=metadata or {},
            ip_address=ip_address,
            user_agent=user_agent
        )


class ApiKey(Base):
    """API key model for programmatic access."""
    
    __tablename__ = "api_keys"
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    name = Column(String(100), nullable=False)
    key_hash = Column(String(255), nullable=False, unique=True)
    permissions = Column(JSONType, default=list)
    is_active = Column(Boolean, default=True)
    expires_at = Column(DateTime(timezone=True), nullable=True)
    last_used = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    
    # Relationships
    user = relationship("User")
    
    def __repr__(self):
        return f"<ApiKey(id={self.id}, name='{self.name}', user_id={self.user_id})>"
    
    def is_expired(self) -> bool:
        """Check if the API key is expired."""
        if self.expires_at:
            return datetime.utcnow() > self.expires_at
        return False
    
    def has_permission(self, permission: str) -> bool:
        """Check if the API key has a specific permission."""
        return permission in (self.permissions or [])
    
    def update_last_used(self):
        """Update the last used timestamp."""
        self.last_used = datetime.utcnow()


class CloudCredential(Base):
    """Cloud credentials model for storing encrypted provider credentials."""
    
    __tablename__ = "cloud_credentials"
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    provider = Column(String(20), nullable=False, index=True)
    name = Column(String(100), nullable=False)
    encrypted_credentials = Column(Text, nullable=False)  # Encrypted JSON
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    last_validated = Column(DateTime(timezone=True), nullable=True)
    
    # Relationships
    user = relationship("User")
    
    def __repr__(self):
        return f"<CloudCredential(id={self.id}, provider='{self.provider}', name='{self.name}')>"
    
    def update_validation(self, is_valid: bool):
        """Update the last validation timestamp."""
        self.last_validated = datetime.utcnow()
        if not is_valid:
            self.is_active = False


class SystemMetric(Base):
    """System metrics model for monitoring and analytics."""
    
    __tablename__ = "system_metrics"
    
    id = Column(Integer, primary_key=True, index=True)
    metric_name = Column(String(100), nullable=False, index=True)
    metric_value = Column(String(255), nullable=False)
    metric_type = Column(String(20), nullable=False)  # counter, gauge, histogram
    labels = Column(JSONType, default=dict)
    timestamp = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    
    def __repr__(self):
        return f"<SystemMetric(name='{self.metric_name}', value='{self.metric_value}', timestamp='{self.timestamp}')>"
