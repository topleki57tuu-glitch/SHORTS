"""
Satisfying Split Screen.
Splits the 9:16 frame into:
- Top half (50% height): Main thematic content
- Bottom half (50% height): Oddly satisfying looping gameplay or ASMR video
"""

import os
import random
import shutil
from pathlib import Path
from moviepy.editor import VideoFileClip, clips_array
import moviepy.video.fx.all as vfx

from config import settings
from core.logger import logger
from core.pexels_service import PexelsService


def get_satisfying_clip(duration: float, width: int = 1080, height: int = 960) -> VideoFileClip:
    """Finds or downloads an oddly satisfying clip and prepares it to fit target dimensions."""
    dir_path = settings.PROJECT_ROOT / "assets" / "satisfying_broll"
    dir_path.mkdir(parents=True, exist_ok=True)
    
    mp4_files = list(dir_path.glob("*.mp4"))
    
    # If no local files, try to download one using PexelsService
    if not mp4_files and settings.PEXELS_API_KEY:
        try:
            logger.info("No local satisfying B-roll found. Fetching from Pexels...")
            pex = PexelsService()
            # Curated list of high-retention oddly satisfying search terms
            queries = [
                "satisfying slime",
                "satisfying kinetic sand",
                "clay cutting",
                "satisfying press"
            ]
            query = random.choice(queries)
            temp_path = pex.fetch(query, video_id=9999, suffix="_satisfying")
            
            local_path = dir_path / "satisfying_default.mp4"
            if os.path.exists(temp_path):
                shutil.move(temp_path, local_path)
                mp4_files = [local_path]
                logger.info(f"Successfully downloaded satisfying B-roll: {local_path}")
        except Exception as e:
            logger.error(f"Failed to fetch satisfying B-roll from Pexels: {e}")
            
    # Fallback to output/pexels/ cache if no local or fresh download
    if not mp4_files:
        pexels_dir = settings.PROJECT_ROOT / "output" / "pexels"
        if pexels_dir.exists():
            mp4_files = [f for f in pexels_dir.glob("*.mp4") if "_satisfying" not in f.name]
            
    if not mp4_files:
        logger.warning("No satisfying B-roll clips available and fetch failed.")
        return None
        
    chosen_path = random.choice(mp4_files)
    logger.info(f"Using satisfying clip: {chosen_path.name}")
    
    try:
        clip = VideoFileClip(str(chosen_path)).without_audio()
        # Resize to fit the height of 960px
        clip = clip.resize(height=height)
        if clip.w < width:
            clip = clip.resize(width=width)
        
        # Center crop to target dimensions
        x_center = clip.w / 2
        y_center = clip.h / 2
        clip = clip.crop(
            x1=x_center - width / 2,
            x2=x_center + width / 2,
            y1=y_center - height / 2,
            y2=y_center + height / 2
        )
        
        # Loop if too short, or take a random subclip if long enough
        if clip.duration < duration:
            clip = clip.fx(vfx.loop, duration=duration)
        else:
            max_start = max(0, clip.duration - duration - 0.5)
            start_t = random.uniform(0, max_start)
            clip = clip.subclip(start_t, start_t + duration)
            
        return clip
    except Exception as e:
        logger.error(f"Failed to process satisfying clip {chosen_path}: {e}")
        return None


def apply_satisfying_split(main_clip, duration: float) -> VideoFileClip:
    """Cuts the main clip to the top half and overlays a satisfying clip on the bottom half."""
    # Gate owned by ``video_composer`` via ``overlay_bandits.pick``;
    # helper stays callable for smoke tests / direct preview.
        
    logger.info("Applying split-screen satisfying video layout...")
    sat_clip = get_satisfying_clip(duration, width=1080, height=960)
    if sat_clip is None:
        logger.warning("Could not get satisfying clip, returning original main clip.")
        return main_clip
        
    # Crop the center 960px of the main clip vertically
    main_h = main_clip.h
    y_center = main_h / 2
    
    y1 = max(0, y_center - 480)
    y2 = min(main_h, y_center + 480)
    
    try:
        main_cropped = main_clip.crop(y1=y1, y2=y2)
        if main_cropped.h < 960:
            main_cropped = main_cropped.resize(height=960)
            
        # Vertically stack top and bottom clips
        stacked = clips_array([[main_cropped], [sat_clip]])
        return stacked
    except Exception as e:
        logger.error(f"Failed to stack split-screen clips: {e}")
        return main_clip
