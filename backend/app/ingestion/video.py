"""Video understanding with Gemini, which reads video (frames and audio) directly.

The video is uploaded to the Gemini File API and analysed in one structured
call. The result (summary, opening hook, timestamped segments and key
moments) is stored on the document and also indexed as timestamped chunks, so
answers can cite ``[video.mp4 @ 00:12-00:18]``.
"""

from __future__ import annotations

import asyncio
import time

from google.genai import types as genai_types
from openinference.semconv.trace import OpenInferenceSpanKindValues
from pydantic import BaseModel, Field

from app.core.config import get_settings
from app.core.errors import IngestionError
from app.core.llm import genai_client
from app.ingestion.types import Chunk
from app.observability.cost import UsageTracker
from app.observability.tracing import set_llm_span_usage, set_output, span

FILE_ACTIVE_TIMEOUT_S = 300


class VideoOpening(BaseModel):
    start_s: float = 0
    end_s: float = Field(description="End of the opening hook, usually 2-5 seconds in.")
    spoken_text: str | None = Field(default=None, description="Exact words spoken during the opening, if any.")
    on_screen_text: str | None = Field(default=None, description="Exact text shown on screen during the opening, if any.")
    visual: str = Field(description="What is shown during the opening.")


class VideoSegment(BaseModel):
    start_s: float
    end_s: float
    transcript: str | None = Field(default=None, description="Words spoken in this segment, verbatim.")
    on_screen_text: str | None = None
    visual: str = Field(description="What happens visually.")


class KeyMoment(BaseModel):
    t_s: float = Field(description="Timestamp in seconds.")
    label: str = Field(description="Short label, e.g. 'Product reveal'.")
    description: str


class VideoAnalysis(BaseModel):
    duration_s: float
    summary: str = Field(description="Neutral summary of the video in at most 120 words.")
    opening: VideoOpening
    segments: list[VideoSegment] = Field(description="Consecutive segments covering the whole video, 3-10 s each.")
    key_moments: list[KeyMoment]
    cta: str | None = Field(default=None, description="Call to action shown or spoken, if any.")


PROMPT = """Analyse this advertising video for a marketing team.

Return:
- duration_s: the video length in seconds.
- summary: what the ad shows and says (at most 120 words).
- opening: the hook in the first seconds - exact spoken words, exact on-screen text, and the visual.
- segments: consecutive segments covering the whole video, each 3-10 seconds, with the verbatim
  transcript, any on-screen text and a description of the visuals.
- key_moments: 4-8 important moments (hook, product reveal, demo, testimonial, logo, CTA ...).
- cta: the call to action, if any.

All timestamps are seconds from the start. Only describe what is actually in the video."""


def fmt_ts(seconds: float | None) -> str:
    seconds = max(0, int(round(seconds or 0)))
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


async def _wait_until_active(name: str) -> genai_types.File:
    client = genai_client()
    deadline = time.monotonic() + FILE_ACTIVE_TIMEOUT_S
    while True:
        file = await client.aio.files.get(name=name)
        state = getattr(file.state, "name", str(file.state))
        if state == "ACTIVE":
            return file
        if state == "FAILED":
            raise IngestionError("Gemini could not process this video file.")
        if time.monotonic() > deadline:
            raise TimeoutError("Timed out waiting for Gemini to process the video.")
        await asyncio.sleep(3)


async def analyse_video(path: str, mime_type: str, tracker: UsageTracker) -> VideoAnalysis:
    settings = get_settings()
    client = genai_client()
    with span("gemini_file_upload", OpenInferenceSpanKindValues.CHAIN, input_value={"path": path}) as up:
        uploaded = await client.aio.files.upload(file=path, config={"mime_type": mime_type})
        file = await _wait_until_active(uploaded.name)
        set_output(up, {"file": uploaded.name})
    try:
        with span("analyse_video", OpenInferenceSpanKindValues.LLM, input_value=PROMPT) as current:
            started = time.perf_counter()
            response = await client.aio.models.generate_content(
                model=settings.video_model,
                contents=[file, PROMPT],
                config=genai_types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=VideoAnalysis,
                    temperature=0.2,
                ),
            )
            latency_ms = int((time.perf_counter() - started) * 1000)
            meta = response.usage_metadata
            input_tokens = int(getattr(meta, "prompt_token_count", 0) or 0)
            output_tokens = int(getattr(meta, "candidates_token_count", 0) or 0) + int(
                getattr(meta, "thoughts_token_count", 0) or 0
            )
            usage = tracker.record(settings.video_model, input_tokens, output_tokens, latency_ms, purpose="video")
            set_llm_span_usage(current, model=settings.video_model, provider="google", input_tokens=input_tokens,
                               output_tokens=output_tokens, cost=usage.cost_usd)
            parsed = response.parsed
            analysis = parsed if isinstance(parsed, VideoAnalysis) else VideoAnalysis.model_validate_json(response.text or "")
            set_output(current, analysis.model_dump())
    finally:
        try:
            await client.aio.files.delete(name=uploaded.name)
        except Exception:
            pass  # the File API deletes files after 48 hours anyway
    analysis.segments.sort(key=lambda s: s.start_s)
    analysis.key_moments.sort(key=lambda m: m.t_s)
    return analysis


def video_chunks(analysis: VideoAnalysis) -> list[Chunk]:
    """Index the analysis as timestamped chunks for search."""
    chunks: list[Chunk] = [
        Chunk(ord=0, section="Summary", text=f"Video summary: {analysis.summary}",
              start_s=0, end_s=analysis.duration_s),
        Chunk(
            ord=1, section="Opening hook",
            text=(
                f"Opening [{fmt_ts(analysis.opening.start_s)}-{fmt_ts(analysis.opening.end_s)}]: "
                f"spoken: {analysis.opening.spoken_text or '(none)'}; "
                f"on screen: {analysis.opening.on_screen_text or '(none)'}; visual: {analysis.opening.visual}"
            ),
            start_s=analysis.opening.start_s, end_s=analysis.opening.end_s,
        ),
    ]
    for seg in analysis.segments:
        parts = [f"[{fmt_ts(seg.start_s)}-{fmt_ts(seg.end_s)}]"]
        if seg.transcript:
            parts.append(f"Spoken: {seg.transcript}")
        if seg.on_screen_text:
            parts.append(f"On screen: {seg.on_screen_text}")
        parts.append(f"Visual: {seg.visual}")
        chunks.append(Chunk(ord=len(chunks), section="Segment", text=" ".join(parts),
                            start_s=seg.start_s, end_s=seg.end_s))
    if analysis.key_moments:
        text = "Key moments: " + "; ".join(
            f"{fmt_ts(m.t_s)} {m.label}: {m.description}" for m in analysis.key_moments
        )
        chunks.append(Chunk(ord=len(chunks), section="Key moments", text=text,
                            start_s=analysis.key_moments[0].t_s, end_s=analysis.key_moments[-1].t_s))
    return chunks
