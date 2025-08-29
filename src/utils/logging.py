"""
Logging Configuration

This module sets up structured logging for the Cloud MCP Control Platform.
"""

import logging
import logging.config
import sys
from datetime import datetime
from typing import Dict, Any

# Mock structlog for development
class MockLogger:
    """Mock logger that mimics structlog interface"""
    
    def __init__(self, name: str = ""):
        self.name = name
        self.logger = logging.getLogger(name)
    
    def info(self, message: str, **kwargs):
        self._log(logging.INFO, message, **kwargs)
    
    def warning(self, message: str, **kwargs):
        self._log(logging.WARNING, message, **kwargs)
    
    def error(self, message: str, **kwargs):
        self._log(logging.ERROR, message, **kwargs)
    
    def debug(self, message: str, **kwargs):
        self._log(logging.DEBUG, message, **kwargs)
    
    def _log(self, level: int, message: str, **kwargs):
        """Internal method to format and log messages with context"""
        if kwargs:
            # Format kwargs as key=value pairs
            context = " ".join([f"{k}={v}" for k, v in kwargs.items()])
            formatted_message = f"{message} | {context}"
        else:
            formatted_message = message
        
        self.logger.log(level, formatted_message)


def get_logger(name: str = "") -> MockLogger:
    """Get a logger instance"""
    return MockLogger(name)


# Configure basic logging
def configure_logging(log_level: str = "INFO", log_format: str = "detailed"):
    """
    Configure logging for the application.
    
    Args:
        log_level: Logging level (DEBUG, INFO, WARNING, ERROR, CRITICAL)
        log_format: Format style (simple, detailed, json)
    """
    
    formats = {
        "simple": "%(levelname)s - %(message)s",
        "detailed": "%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        "json": "%(asctime)s - %(name)s - %(levelname)s - %(message)s"  # Simplified for now
    }
    
    config = {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "default": {
                "format": formats.get(log_format, formats["detailed"]),
                "datefmt": "%Y-%m-%d %H:%M:%S"
            }
        },
        "handlers": {
            "console": {
                "class": "logging.StreamHandler",
                "level": log_level,
                "formatter": "default",
                "stream": sys.stdout
            },
            "file": {
                "class": "logging.FileHandler",
                "level": log_level,
                "formatter": "default",
                "filename": "logs/app.log",
                "mode": "a"
            }
        },
        "root": {
            "level": log_level,
            "handlers": ["console"]
        },
        "loggers": {
            "uvicorn": {
                "level": "INFO",
                "handlers": ["console"],
                "propagate": False
            },
            "fastapi": {
                "level": "INFO",
                "handlers": ["console"],
                "propagate": False
            }
        }
    }
    
    # Create logs directory if it doesn't exist
    import os
    os.makedirs("logs", exist_ok=True)
    
    # Add file handler if not in development
    if log_level != "DEBUG":
        config["root"]["handlers"].append("file")
    
    logging.config.dictConfig(config)


# Initialize logging
configure_logging()

# Export the main functions
__all__ = ["get_logger", "configure_logging"]
