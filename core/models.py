"""
Database models for AI Shorts Factory
Defines the structure of video content and pipeline state
"""

from datetime import datetime, timezone
from sqlalchemy import Column, Integer, String, Text, DateTime, Enum, Float
from sqlalchemy.orm import declarative_base
import enum

Base = declarative_base()


def utcnow():
    return datetime.now(timezone.utc)


class VideoStatus(enum.Enum):
    """Status of video generation pipeline"""
    PENDING = "pending"
    GENERATING = "generating"
    COMPLETED = "completed"
    FAILED = "failed"
    PUBLISHED = "published"


class Video(Base):
    """Video content record"""
    __tablename__ = "videos"
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    topic = Column(String(255), nullable=False)
    format_type = Column(String(50), nullable=False)  # educational, entertainment, tutorial
    script = Column(Text, nullable=True)
    status = Column(Enum(VideoStatus), default=VideoStatus.PENDING, nullable=False)
    
    # Generation metadata
    hook_style = Column(String(50), nullable=True)
    content_type = Column(String(50), nullable=True)
    cta_type = Column(String(50), nullable=True)
    
    # Output paths
    video_path = Column(String(512), nullable=True)
    audio_path = Column(String(512), nullable=True)
    thumbnail_path = Column(String(512), nullable=True)
    
    # Analytics (predicted, before publishing)
    viral_score = Column(Float, nullable=True)
    engagement_prediction = Column(Float, nullable=True)

    # Real analytics (refreshed periodically from YouTube Analytics + Data API)
    views = Column(Integer, nullable=True)                  # videos.statistics.viewCount
    likes = Column(Integer, nullable=True)
    comments_count = Column(Integer, nullable=True)
    avg_view_pct = Column(Float, nullable=True)             # 0..100, retention
    avg_view_duration_s = Column(Float, nullable=True)
    subs_gained = Column(Integer, nullable=True)
    ctr = Column(Float, nullable=True)                      # 0..1, click-through-rate
    impressions = Column(Integer, nullable=True)
    analytics_fetched_at = Column(DateTime, nullable=True)

    # Timestamps
    created_at = Column(DateTime, default=utcnow, nullable=False)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)
    published_at = Column(DateTime, nullable=True)
    
    # Platform info
    platform = Column(String(50), nullable=True)  # tiktok, instagram, youtube
    external_id = Column(String(255), nullable=True)  # Platform video ID

    # Per-video render report (JSON-serialised dict). Captures the "what
    # actually happened" of a single render: which music track was picked,
    # whether ducking succeeded, how many SFX were placed, audio-validate
    # min RMS, etc. Lets the operator answer "why does video N have no
    # music" with one SELECT instead of grep-ing 4MB of pipeline.log.
    render_report = Column(Text, nullable=True)

    def __repr__(self):
        return f"<Video(id={self.id}, topic='{self.topic}', status={self.status})>"


class Task(Base):
    """Pipeline task record"""
    __tablename__ = "tasks"
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    task_type = Column(String(50), nullable=False)  # generate, analyze, publish
    video_id = Column(Integer, nullable=True)
    status = Column(String(50), default="pending", nullable=False)
    
    # Task configuration
    config = Column(Text, nullable=True)  # JSON string
    
    # Error handling
    error_message = Column(Text, nullable=True)
    retry_count = Column(Integer, default=0, nullable=False)
    
    # Timestamps
    created_at = Column(DateTime, default=utcnow, nullable=False)
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)

    # Smart scheduling: don't pick this task until run_after (UTC).
    run_after = Column(DateTime, nullable=True)

    def __repr__(self):
        return f"<Task(id={self.id}, type='{self.task_type}', status={self.status})>"


class Topic(Base):
    """Topic analysis record"""
    __tablename__ = "topics"
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    topic = Column(String(255), unique=True, nullable=False)
    category = Column(String(100), nullable=True)
    
    # Analysis results
    viral_score = Column(Float, nullable=True)
    trendiness = Column(Float, nullable=True)
    shareability = Column(Float, nullable=True)
    
    # Recommendations
    recommended_format = Column(String(50), nullable=True)
    target_audience = Column(String(255), nullable=True)
    
    # Content ideas (JSON)
    content_ideas = Column(Text, nullable=True)
    
    # Timestamps
    created_at = Column(DateTime, default=utcnow, nullable=False)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)
    
    def __repr__(self):
        return f"<Topic(id={self.id}, topic='{self.topic}', viral_score={self.viral_score})>"
