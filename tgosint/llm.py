import hashlib
import json
import os

from openai import OpenAI


class LLMClient:
    def __init__(self, timeout):
        base_url = os.environ.get("LLM_BASE_URL")
        api_key = os.environ.get("LLM_API_KEY")
        self.model = os.environ.get("LLM_MODEL")
        if not base_url or not api_key or not self.model:
            raise SystemExit("Нужны LLM_BASE_URL, LLM_API_KEY и LLM_MODEL в .env")
        self.client = OpenAI(api_key=api_key, base_url=base_url, timeout=timeout)
        self.input_tokens = 0
        self.output_tokens = 0
        self.cost = 0.0

    def request_key(self, messages, max_tokens):
        payload = json.dumps(
            {
                "model": self.model,
                "messages": messages,
                "max_tokens": max_tokens,
                "response_format": {"type": "json_object"},
                "reasoning_effort": "none",
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        return "tgmedia-" + hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def record_usage(self, completion):
        usage = getattr(completion, "usage", None)
        if usage is None:
            return
        self.input_tokens += getattr(usage, "prompt_tokens", 0) or 0
        self.output_tokens += getattr(usage, "completion_tokens", 0) or 0
        extra = getattr(usage, "model_extra", None) or {}
        self.cost += float(extra.get("cost") or 0)

    def complete(self, messages, max_tokens):
        completion = self.client.chat.completions.create(
            model=self.model,
            messages=messages,
            max_tokens=max_tokens,
            response_format={"type": "json_object"},
            reasoning_effort="none",
            extra_headers={
                "Idempotency-Key": self.request_key(messages, max_tokens),
            },
        )
        self.record_usage(completion)
        return completion

    def usage_line(self):
        return (
            f"токены: вход {self.input_tokens}, выход {self.output_tokens}, "
            f"стоимость API: ${self.cost:.4f}"
        )
