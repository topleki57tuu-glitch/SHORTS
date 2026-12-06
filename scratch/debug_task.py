import asyncio
import sys
import os
sys.path.insert(0, os.path.abspath("."))
from sqlalchemy.orm import Session
from core.db import db
from core.models import Task
from core.pipeline import Pipeline

async def main():
    try:
        pipeline = Pipeline()
        await pipeline.initialize()
        
        with db.get_session() as session:
            # Get the latest failing/generating task
            task = session.query(Task).filter(Task.status.in_(['in_progress', 'pending', 'failed'])).filter(Task.task_type == 'generate').order_by(Task.id.desc()).first()
            if not task:
                print("No task found")
                return
                
            print(f"Executing task {task.id} for video {task.video_id}...")
            # We'll run generate_full directly to avoid the try/except in execute_task catching and hiding the traceback
            await pipeline.generate_full(task, session)
            print("Task completed successfully!")
            
    except Exception as e:
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    asyncio.run(main())
