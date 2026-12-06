#!/usr/bin/env python3
"""
CLI Interface for AI Shorts Factory
Manual task creation and management
"""

import asyncio
import argparse
import json
from core.db import db
from core.models import Task
from core.logger import setup_logger

logger = setup_logger(__name__)


def create_task(task_type: str, config: dict = None):
    """Create a new task"""
    with db.get_session() as session:
        task = Task(
            task_type=task_type,
            status="pending",
            config=json.dumps(config) if config else None
        )
        session.add(task)
        session.commit()
        logger.info(f"Created task {task.id}: {task_type}")
        print(f"✓ Task created with ID: {task.id}")
        return task.id


def list_tasks():
    """List all tasks"""
    with db.get_session() as session:
        tasks = session.query(Task).order_by(Task.created_at.desc()).limit(20).all()
        
        if not tasks:
            print("No tasks found")
            return
        
        print("\nRecent Tasks:")
        print("-" * 80)
        for task in tasks:
            print(f"ID: {task.id} | Type: {task.task_type} | Status: {task.status}")
            print(f"Created: {task.created_at}")
            if task.error_message:
                print(f"Error: {task.error_message}")
            print("-" * 80)


def list_videos():
    """List all videos"""
    from core.models import Video
    
    with db.get_session() as session:
        videos = session.query(Video).order_by(Video.created_at.desc()).limit(20).all()
        
        if not videos:
            print("No videos found")
            return
        
        print("\nRecent Videos:")
        print("-" * 80)
        for video in videos:
            print(f"ID: {video.id} | Topic: {video.topic} | Status: {video.status}")
            print(f"Format: {video.format_type} | Created: {video.created_at}")
            print("-" * 80)


def main():
    """Main CLI entry point"""
    parser = argparse.ArgumentParser(description="AI Shorts Factory CLI")
    subparsers = parser.add_subparsers(dest='command', help='Available commands')
    
    # Create task command
    create_parser = subparsers.add_parser('create', help='Create a new task')
    create_parser.add_argument('type', choices=['generate', 'analyze', 'publish'], 
                             help='Task type')
    create_parser.add_argument('--topic', help='Topic for generate/analyze tasks')
    create_parser.add_argument('--format', help='Format type (educational, entertainment, tutorial)')
    create_parser.add_argument('--config', help='JSON config string')
    
    # List tasks command
    subparsers.add_parser('tasks', help='List all tasks')
    
    # List videos command
    subparsers.add_parser('videos', help='List all videos')
    
    args = parser.parse_args()
    
    if args.command == 'create':
        config = {}
        if args.config:
            config = json.loads(args.config)
        if args.topic:
            config['topic'] = args.topic
        if args.format:
            config['format_type'] = args.format
        create_task(args.type, config if config else None)
    
    elif args.command == 'tasks':
        list_tasks()
    
    elif args.command == 'videos':
        list_videos()
    
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
