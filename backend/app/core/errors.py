"""Domain errors shared across layers."""


class CopilotError(Exception):
    """Base class for expected, user-facing errors."""


class ConfigError(CopilotError):
    """The service is missing configuration it needs (for example an API key)."""


class IngestionError(CopilotError):
    """A document cannot be processed. Retrying will not help."""


class DocumentDeletedError(CopilotError):
    """The document was deleted while it was being processed; the work is discarded."""


class NotFoundError(CopilotError):
    """The requested resource does not exist or belongs to another user."""


def describe_llm_error(exc: BaseException) -> str:
    """Turn provider exceptions into a short message that is safe to show in the UI."""
    if isinstance(exc, CopilotError):  # our own errors already carry a user-facing message
        return str(exc)
    text = f"{type(exc).__name__}: {exc}"
    lowered = text.lower()
    if "429" in text or "resource_exhausted" in lowered or "quota" in lowered:
        return (
            "The LLM provider rate-limited this request (free-tier quota). "
            "Wait a minute and try again, or switch to a model with a higher quota."
        )
    if "api key" in lowered or "api_key" in lowered or "permission_denied" in lowered or "401" in text:
        return "The LLM provider rejected the API key. Check GEMINI_API_KEY in your .env file."
    if "not found" in lowered and "model" in lowered:
        return "The configured model was not found. Check CHAT_MODEL / EMBEDDING_MODEL in your .env file."
    return "Something went wrong while generating the answer. The trace has the details."
