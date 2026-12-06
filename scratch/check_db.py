import sys
import os

# Add the project root to the python path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from core.db import db
from core.models import Task, VideoStatus

def main():
    with db.get_session() as session:
        tasks = session.query(Task).all()
        print(f"Total tasks: {len(tasks)}")
        
        status_counts = {}
        for task in tasks:
            status_counts[task.status] = status_counts.get(task.status, 0) + 1
        
        print("\nTask Status Counts:")
        for status, count in status_counts.items():
            print(f"  {status}: {count}")
            
        print("\nTasks by Type and Status:")
        type_status_counts = {}
        for task in tasks:
            key = (task.task_type.name if hasattr(task.task_type, 'name') else task.task_type, task.status)
            type_status_counts[key] = type_status_counts.get(key, 0) + 1
            
        for (t_type, status), count in type_status_counts.items():
            print(f"  {t_type} - {status}: {count}")
            
        print("\nPending tasks run_after:")
        pending = [t for t in tasks if t.status == 'pending']
        for p in pending[:5]:
            print(f"  ID: {p.id}, run_after: {p.run_after}, retry_count: {p.retry_count}")

        print("\nIn Progress tasks:")
        in_progress = [t for t in tasks if t.status == 'in_progress']
        for p in in_progress:
            print(f"  ID: {p.id}, type: {p.task_type}, updated_at: {p.updated_at}")
        
if __name__ == '__main__':
    main()
