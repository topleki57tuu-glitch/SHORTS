"""
Prompt Loader for AI Shorts Factory
Loads and manages YAML prompt templates
"""

import yaml
from pathlib import Path
from typing import Any
from config import settings
from core.logger import logger


class PromptLoader:
    """Load and manage prompt templates from YAML files"""
    
    def __init__(self):
        self.prompts_dir = settings.PROMPTS_DIR
        self._generator_prompts = None
        self._topic_prompts = None
    
    def load_generator_prompts(self) -> dict[str, Any]:
        """Load generator prompts from YAML"""
        if self._generator_prompts is None:
            path = self.prompts_dir / "generator.yaml"
            self._generator_prompts = self._load_yaml(path)
            logger.info("Loaded generator prompts")
        return self._generator_prompts
    
    def load_topic_prompts(self) -> dict[str, Any]:
        """Load topic analysis prompts from YAML"""
        if self._topic_prompts is None:
            path = self.prompts_dir / "topics.yaml"
            self._topic_prompts = self._load_yaml(path)
            logger.info("Loaded topic prompts")
        return self._topic_prompts
    
    def _load_yaml(self, path: Path) -> dict[str, Any]:
        """Load YAML file"""
        try:
            with open(path, encoding='utf-8') as f:
                return yaml.safe_load(f)
        except Exception as e:
            logger.opt(exception=True).error(f"Failed to load {path}: {e}")
            raise
    
    def get_scenario_template(self, scenario_type: str) -> str | None:
        """Get template for specific scenario type"""
        prompts = self.load_generator_prompts()
        scenarios = prompts.get('scenarios', {})
        return scenarios.get(scenario_type, {}).get('template')
    
    def get_system_prompt(self, prompt_type: str = 'generator') -> str | None:
        """Get system prompt for specific type"""
        if prompt_type == 'generator':
            prompts = self.load_generator_prompts()
        else:
            prompts = self.load_topic_prompts()
        return prompts.get('system_prompt')
    
    def get_topic_analysis_template(self) -> str | None:
        """Get topic analysis template"""
        prompts = self.load_topic_prompts()
        return prompts.get('topic_analysis', {}).get('template')
    
    def format_template(self, template: str, **kwargs) -> str:
        """Format template; missing variables become empty string (no crash)."""
        import string

        class _SafeDict(dict):
            def __missing__(self, key):
                logger.warning(f"Template variable not provided: '{key}' (using '')")
                return ""

        return string.Formatter().vformat(template, (), _SafeDict(**kwargs))


# Global instance
prompt_loader = PromptLoader()
