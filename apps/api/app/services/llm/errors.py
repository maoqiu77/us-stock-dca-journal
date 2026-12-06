class LLMProviderError(ValueError):
    def __init__(self, message, error_code, status_code=None, *, retryable=False, retry_after=None):
        super().__init__(message)
        self.message = message
        self.error_code = error_code
        self.status_code = status_code
        self.retryable = retryable
        self.retry_after = retry_after


def map_http_error(status, body, retry_after=None):
    if 300 <= status < 400:
        code, message = "redirect_blocked", "目标 API 返回了重定向，出于安全限制已拦截，请填写最终接口地址。"
    elif status in {401, 403}:
        code, message = "auth_error", "API Key 无效，或所选协议格式（OpenAI/Anthropic/Gemini）与服务商不匹配。"
    elif status == 402 or any(term in body.lower() for term in (
        "余额不足", "insufficient balance", "insufficient_quota", "credit balance is too low", "quota exceeded",
    )):
        code, message = "insufficient_balance", "该 AI 服务商账户余额不足或配额已用尽。"
    elif status == 404:
        code, message = "not_found", "模型名称不存在，或 Base URL 路径有误（请检查是否多/少了 /v1）。"
    elif status == 429:
        code, message = "rate_limited", "触发服务商速率限制（RPM/TPM），请稍后重试或调低并发。"
    elif status in {502, 503, 504}:
        code, message = "upstream_unavailable", "AI 服务商暂时不可用，请稍后重试。"
    else:
        code, message = "provider_error", "AI 服务商拒绝了请求，请检查协议、模型和参数。"
    return LLMProviderError(message, code, status, retryable=code in {"rate_limited", "upstream_unavailable"}, retry_after=retry_after)
