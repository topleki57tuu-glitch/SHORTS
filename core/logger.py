"""
Unified logging configuration for AI Shorts Factory
"""

import logging
import sys
from pathlib import Path
from loguru import logger


def setup_logger(name: str = "ai_shorts_factory") -> logging.Logger:
    """
    Setup unified logging format using loguru
    
    Args:
        name: Logger name
        
    Returns:
        Configured logger instance
    """
    # Force UTF-8 and backslashreplace error handler for stdout/stderr to prevent UnicodeEncodeError in console sinks
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="backslashreplace")
            except Exception:
                pass

    # Remove default handler
    logger.remove()
    
    # Add console handler with unified format
    logger.add(
        sys.stdout,
        format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | <cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>",
        level="INFO",
        colorize=True
    )
    
    # Add file handler for logs
    log_dir = Path("logs")
    log_dir.mkdir(exist_ok=True)
    
    logger.add(
        log_dir / "ai_shorts_factory.log",
        format="{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {name}:{function}:{line} - {message}",
        level="DEBUG",
        rotation="10 MB",
        retention="7 days",
        compression="zip",
        encoding="utf-8"
    )
    
    return logger


def get_logger(name: str) -> logging.Logger:
    """
    Get a logger instance for a specific module
    
    Args:
        name: Module name
        
    Returns:
        Logger instance
    """
    return logger.bind(name=name)
