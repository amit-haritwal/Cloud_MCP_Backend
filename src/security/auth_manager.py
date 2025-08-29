"""
Authentication and Authorization Manager

This module handles user authentication, authorization, and security
for the Cloud MCP Control Platform.
"""

import secrets
import hashlib
from datetime import datetime, timedelta
from typing import Optional, Dict, Any, List

import jwt
from passlib.context import CryptContext
import structlog

from src.config import settings
from src.database.models import User, ApiKey
from src.database.connection import get_db_session

logger = structlog.get_logger(__name__)

# Password hashing context
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


class AuthManager:
    """Authentication and authorization manager."""
    
    def __init__(self):
        self.secret_key = settings.SECRET_KEY
        self.algorithm = settings.ALGORITHM
        self.access_token_expire_minutes = settings.ACCESS_TOKEN_EXPIRE_MINUTES
        self.refresh_token_expire_days = settings.REFRESH_TOKEN_EXPIRE_DAYS
    
    def verify_password(self, plain_password: str, hashed_password: str) -> bool:
        """Verify a password against its hash."""
        try:
            return pwd_context.verify(plain_password, hashed_password)
        except Exception as e:
            logger.error("Password verification failed", error=str(e))
            return False
    
    def get_password_hash(self, password: str) -> str:
        """Hash a password."""
        try:
            return pwd_context.hash(password)
        except Exception as e:
            logger.error("Password hashing failed", error=str(e))
            raise
    
    def create_access_token(self, data: Dict[str, Any], expires_delta: Optional[timedelta] = None) -> str:
        """Create a JWT access token."""
        try:
            to_encode = data.copy()
            
            if expires_delta:
                expire = datetime.utcnow() + expires_delta
            else:
                expire = datetime.utcnow() + timedelta(minutes=self.access_token_expire_minutes)
            
            to_encode.update({"exp": expire, "type": "access"})
            
            encoded_jwt = jwt.encode(to_encode, self.secret_key, algorithm=self.algorithm)
            return encoded_jwt
            
        except Exception as e:
            logger.error("Failed to create access token", error=str(e))
            raise
    
    def create_refresh_token(self, data: Dict[str, Any]) -> str:
        """Create a JWT refresh token."""
        try:
            to_encode = data.copy()
            expire = datetime.utcnow() + timedelta(days=self.refresh_token_expire_days)
            to_encode.update({"exp": expire, "type": "refresh"})
            
            encoded_jwt = jwt.encode(to_encode, self.secret_key, algorithm=self.algorithm)
            return encoded_jwt
            
        except Exception as e:
            logger.error("Failed to create refresh token", error=str(e))
            raise
    
    def verify_token(self, token: str, token_type: str = "access") -> Optional[Dict[str, Any]]:
        """Verify and decode a JWT token."""
        try:
            payload = jwt.decode(token, self.secret_key, algorithms=[self.algorithm])
            
            # Check token type
            if payload.get("type") != token_type:
                logger.warning("Invalid token type", expected=token_type, actual=payload.get("type"))
                return None
            
            return payload
            
        except jwt.ExpiredSignatureError:
            logger.warning("Token has expired")
            return None
        except jwt.JWTError as e:
            logger.warning("Token verification failed", error=str(e))
            return None
        except Exception as e:
            logger.error("Unexpected error during token verification", error=str(e))
            return None
    
    async def authenticate_user(self, username: str, password: str) -> Optional[User]:
        """Authenticate a user with username and password."""
        try:
            async with get_db_session() as session:
                from sqlalchemy import select
                
                # Get user by username
                result = await session.execute(
                    select(User).where(User.username == username)
                )
                user = result.scalar_one_or_none()
                
                if not user:
                    logger.warning("User not found", username=username)
                    return None
                
                if not user.is_active:
                    logger.warning("User account is disabled", username=username)
                    return None
                
                if not self.verify_password(password, user.password_hash):
                    logger.warning("Invalid password", username=username)
                    return None
                
                # Update last login
                user.last_login = datetime.utcnow()
                await session.commit()
                
                logger.info("User authenticated successfully", username=username)
                return user
                
        except Exception as e:
            logger.error("Authentication failed", username=username, error=str(e))
            return None
    
    async def get_user_by_token(self, token: str) -> Optional[User]:
        """Get user from access token."""
        try:
            payload = self.verify_token(token, "access")
            if not payload:
                return None
            
            user_id = payload.get("sub")
            if not user_id:
                return None
            
            async with get_db_session() as session:
                from sqlalchemy import select
                
                result = await session.execute(
                    select(User).where(User.id == int(user_id))
                )
                user = result.scalar_one_or_none()
                
                if user and user.is_active:
                    return user
                
                return None
                
        except Exception as e:
            logger.error("Failed to get user from token", error=str(e))
            return None
    
    def generate_api_key(self) -> str:
        """Generate a new API key."""
        return secrets.token_urlsafe(32)
    
    def hash_api_key(self, api_key: str) -> str:
        """Hash an API key for storage."""
        return hashlib.sha256(api_key.encode()).hexdigest()
    
    async def create_api_key(
        self,
        user_id: int,
        name: str,
        permissions: List[str] = None,
        expires_at: Optional[datetime] = None
    ) -> tuple[str, ApiKey]:
        """Create a new API key for a user."""
        try:
            # Generate API key
            api_key = self.generate_api_key()
            key_hash = self.hash_api_key(api_key)
            
            async with get_db_session() as session:
                # Create API key record
                api_key_record = ApiKey(
                    user_id=user_id,
                    name=name,
                    key_hash=key_hash,
                    permissions=permissions or [],
                    expires_at=expires_at
                )
                
                session.add(api_key_record)
                await session.commit()
                await session.refresh(api_key_record)
                
                logger.info("API key created", user_id=user_id, name=name)
                return api_key, api_key_record
                
        except Exception as e:
            logger.error("Failed to create API key", user_id=user_id, error=str(e))
            raise
    
    async def verify_api_key(self, api_key: str) -> Optional[tuple[User, ApiKey]]:
        """Verify an API key and return the associated user."""
        try:
            key_hash = self.hash_api_key(api_key)
            
            async with get_db_session() as session:
                from sqlalchemy import select
                
                # Get API key with user
                result = await session.execute(
                    select(ApiKey).join(User).where(
                        ApiKey.key_hash == key_hash,
                        ApiKey.is_active == True,
                        User.is_active == True
                    )
                )
                api_key_record = result.scalar_one_or_none()
                
                if not api_key_record:
                    logger.warning("Invalid API key")
                    return None
                
                if api_key_record.is_expired():
                    logger.warning("API key expired", api_key_id=api_key_record.id)
                    return None
                
                # Update last used
                api_key_record.update_last_used()
                await session.commit()
                
                # Get the user
                user_result = await session.execute(
                    select(User).where(User.id == api_key_record.user_id)
                )
                user = user_result.scalar_one()
                
                logger.info("API key verified", api_key_id=api_key_record.id, user_id=user.id)
                return user, api_key_record
                
        except Exception as e:
            logger.error("API key verification failed", error=str(e))
            return None
    
    def check_permissions(self, user: User, required_permission: str) -> bool:
        """Check if a user has the required permission."""
        try:
            # Admin role has all permissions
            if user.has_role("admin"):
                return True
            
            # Check specific permissions based on roles
            user_roles = user.roles or []
            
            permission_mapping = {
                "read:resources": ["viewer", "developer", "admin"],
                "write:resources": ["developer", "admin"],
                "deploy:resources": ["developer", "admin"],
                "delete:resources": ["developer", "admin"],
                "manage:users": ["admin"],
                "view:audit": ["admin"],
                "manage:system": ["admin"],
            }
            
            allowed_roles = permission_mapping.get(required_permission, [])
            return any(role in user_roles for role in allowed_roles)
            
        except Exception as e:
            logger.error("Permission check failed", user_id=user.id, permission=required_permission, error=str(e))
            return False
    
    def check_api_key_permissions(self, api_key: ApiKey, required_permission: str) -> bool:
        """Check if an API key has the required permission."""
        try:
            api_key_permissions = api_key.permissions or []
            return required_permission in api_key_permissions or "admin" in api_key_permissions
        except Exception as e:
            logger.error("API key permission check failed", api_key_id=api_key.id, permission=required_permission, error=str(e))
            return False
    
    async def revoke_api_key(self, api_key_id: int, user_id: int) -> bool:
        """Revoke an API key."""
        try:
            async with get_db_session() as session:
                from sqlalchemy import select
                
                result = await session.execute(
                    select(ApiKey).where(
                        ApiKey.id == api_key_id,
                        ApiKey.user_id == user_id
                    )
                )
                api_key = result.scalar_one_or_none()
                
                if not api_key:
                    logger.warning("API key not found", api_key_id=api_key_id, user_id=user_id)
                    return False
                
                api_key.is_active = False
                await session.commit()
                
                logger.info("API key revoked", api_key_id=api_key_id, user_id=user_id)
                return True
                
        except Exception as e:
            logger.error("Failed to revoke API key", api_key_id=api_key_id, error=str(e))
            return False
    
    async def create_user(
        self,
        username: str,
        email: str,
        password: str,
        roles: List[str] = None
    ) -> User:
        """Create a new user."""
        try:
            password_hash = self.get_password_hash(password)
            
            async with get_db_session() as session:
                # Check if user already exists
                from sqlalchemy import select
                
                existing_user = await session.execute(
                    select(User).where(
                        (User.username == username) | (User.email == email)
                    )
                )
                
                if existing_user.scalar_one_or_none():
                    raise ValueError("User with this username or email already exists")
                
                # Create new user
                new_user = User(
                    username=username,
                    email=email,
                    password_hash=password_hash,
                    roles=roles or ["user"]
                )
                
                session.add(new_user)
                await session.commit()
                await session.refresh(new_user)
                
                logger.info("User created", username=username, email=email)
                return new_user
                
        except Exception as e:
            logger.error("Failed to create user", username=username, error=str(e))
            raise
    
    async def update_user_roles(self, user_id: int, roles: List[str]) -> bool:
        """Update user roles."""
        try:
            async with get_db_session() as session:
                from sqlalchemy import select
                
                result = await session.execute(
                    select(User).where(User.id == user_id)
                )
                user = result.scalar_one_or_none()
                
                if not user:
                    logger.warning("User not found", user_id=user_id)
                    return False
                
                user.roles = roles
                await session.commit()
                
                logger.info("User roles updated", user_id=user_id, roles=roles)
                return True
                
        except Exception as e:
            logger.error("Failed to update user roles", user_id=user_id, error=str(e))
            return False
