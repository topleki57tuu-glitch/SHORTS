import sys
import os
sys.path.insert(0, os.path.abspath('d:/SHORTS'))

import asyncio
from core.db import db, init_db
from core.models import Task
from core.pipeline import Pipeline, utcnow
from sqlalchemy import or_

init_db()
with db.get_session() as session:
    pending = (
        session.query(Task)
        .filter(Task.status == "pending")
        .filter(or_(Task.run_after.is_(None), Task.run_after <= utcnow()))
        .order_by(Task.run_after.is_(None).desc(), Task.created_at.asc())
        .limit(10)
        .all()
    )
    for p in pending:
        print(f"ID: {p.id}, Type: {p.task_type}, Created: {p.created_at}, run_after: {p.run_after}")
