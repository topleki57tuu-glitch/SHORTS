"""
Topic Analyzer for AI Shorts Factory
Analyzes topics for viral potential and content suitability
"""

from typing import Any
from core.llm_service import llm_service
from core.prompt_loader import prompt_loader
from core.logger import logger


class TopicAnalyzer:
    """Analyze topics for content potential"""
    
    def __init__(self):
        self.llm = llm_service
    
    async def analyze_topic(self, topic: str) -> dict[str, Any]:
        """
        Analyze a topic for viral potential
        
        Args:
            topic: Topic to analyze
            
        Returns:
            Analysis results with viral score, recommendations, etc.
        """
        logger.info(f"Analyzing topic: {topic}")
        
        # Get template
        template = prompt_loader.get_topic_analysis_template()
        if not template:
            logger.error("Topic analysis template not found")
            raise ValueError("Topic analysis template not found")
        
        # Format template
        prompt = prompt_loader.format_template(template, topic=topic)
        
        # Get system prompt
        system_prompt = prompt_loader.get_system_prompt('topics')
        
        # Generate analysis
        analysis = await self.llm.generate(prompt, system_prompt)
        
        # Parse analysis (simplified - in production would use structured output)
        results = {
            'topic': topic,
            'analysis': analysis,
            'viral_score': 7.0,  # Would be parsed from LLM output
            'recommended_format': 'educational',
            'target_audience': 'general'
        }
        
        logger.info(f"Topic analysis completed for: {topic}")
        return results
    
    async def identify_trends(self, category: str) -> list:
        """
        Identify trending topics in a category
        
        Args:
            category: Category to analyze
            
        Returns:
            List of trending topic ideas
        """
        logger.info(f"Identifying trends in category: {category}")
        
        prompts = prompt_loader.load_topic_prompts()
        template = prompts.get('trend_analysis', {}).get('template')
        
        if not template:
            logger.warning("Trend analysis template not found")
            return []
        
        prompt = prompt_loader.format_template(template, category=category)
        system_prompt = prompt_loader.get_system_prompt('topics')
        
        trends = await self.llm.generate(prompt, system_prompt)
        
        logger.info(f"Identified trends for category: {category}")
        return trends
    
    async def close(self):
        """Close LLM service"""
        await self.llm.close()
