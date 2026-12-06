"""
LLM Integration Service for AI Shorts Factory
Supports OpenAI and Anthropic APIs
"""

from openai import AsyncOpenAI
from anthropic import AsyncAnthropic
from config import settings
from core.logger import logger


class LLMService:
    """Unified LLM service supporting multiple providers"""
    
    def __init__(self):
        self.provider = settings.LLM_PROVIDER.lower()
        self.api_key = settings.LLM_API_KEY
        self.model = settings.LLM_MODEL
        self.temperature = settings.LLM_TEMPERATURE
        
        if not self.api_key or self.api_key == "your_api_key_here":
            logger.warning("LLM_API_KEY not set - using mock responses")
            self.mock_mode = True
        else:
            self.mock_mode = False
            self._init_client()
    
    def _init_client(self):
        """Initialize the appropriate LLM client"""
        if self.provider == "openai":
            self.client = AsyncOpenAI(api_key=self.api_key)
        elif self.provider == "anthropic":
            self.client = AsyncAnthropic(api_key=self.api_key)
        else:
            raise ValueError(f"Unsupported provider: {self.provider}")
        # Track the event loop this client's httpx pool binds to. The
        # shared singleton is reused across loops (thumbnail_hook runs in a
        # thread via asyncio.run; telegram_admin uses new_event_loop). An
        # httpx AsyncClient pool is bound to one loop — reusing it from
        # another raises "Event loop is closed" / "bound to a different
        # event loop". We rebind on loop change in ``generate``.
        self._client_loop = None

    def _ensure_client_loop(self):
        """Recreate the client if the running loop differs from the one its
        connection pool is bound to."""
        import asyncio
        loop = asyncio.get_running_loop()
        if self._client_loop is loop:
            return
        if self._client_loop is not None:
            logger.debug("LLMService: rebinding client to new event loop")
        self._init_client()
        self._client_loop = loop

    async def generate(self, prompt: str, system_prompt: str | None = None) -> str:
        """
        Generate text using LLM
        
        Args:
            prompt: User prompt
            system_prompt: Optional system prompt
            
        Returns:
            Generated text
        """
        if self.mock_mode:
            return self._mock_response(prompt)

        self._ensure_client_loop()

        async def _execute():
            if self.provider == "openai":
                return await self._generate_openai(prompt, system_prompt)
            elif self.provider == "anthropic":
                return await self._generate_anthropic(prompt, system_prompt)
            raise ValueError(f"Unsupported provider: {self.provider}")

        from core.net_resilience import with_retry_async
        return await with_retry_async(_execute, label=f"llm_generate_{self.provider}")
    
    async def _generate_openai(self, prompt: str, system_prompt: str | None = None) -> str:
        """Generate using OpenAI API"""
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        
        response = await self.client.chat.completions.create(
            model=self.model,
            messages=messages,
            temperature=self.temperature
        )
        try:
            from core.cost_tracker import track_llm
            usage = getattr(response, "usage", None)
            track_llm(
                prompt_tokens=getattr(usage, "prompt_tokens", 0) or 0,
                completion_tokens=getattr(usage, "completion_tokens", 0) or 0,
                model=self.model,
            )
        except Exception:
            pass

        return response.choices[0].message.content
    
    async def _generate_anthropic(self, prompt: str, system_prompt: str | None = None) -> str:
        """Generate using Anthropic API"""
        response = await self.client.messages.create(
            model=self.model,
            max_tokens=4096,
            temperature=self.temperature,
            system=system_prompt or "",
            messages=[{"role": "user", "content": prompt}]
        )
        try:
            from core.cost_tracker import track_llm
            usage = getattr(response, "usage", None)
            track_llm(
                prompt_tokens=getattr(usage, "input_tokens", 0) or 0,
                completion_tokens=getattr(usage, "output_tokens", 0) or 0,
                model=self.model,
            )
        except Exception:
            pass

        return response.content[0].text
    
    def _mock_response(self, prompt: str) -> str:
        """Return mock response for testing without API key"""
        logger.info("Using mock LLM response")
        return f"[MOCK RESPONSE] Generated content for: {prompt[:50]}..."
    
    async def close(self):
        """Close the client connection"""
        if hasattr(self, 'client') and not self.mock_mode:
            await self.client.close()


# Shared singleton instance
llm_service = LLMService()
