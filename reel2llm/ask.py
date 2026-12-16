"""'Ask Claude' mode: send the context pack + frames image to Claude and stream the answer back."""
from __future__ import annotations

import base64
from pathlib import Path
from typing import Iterator

import anthropic

from . import config

SYSTEM = (
    "You help people understand short-form videos (Instagram reels, TikToks, Shorts). "
    "You can't watch the video; instead you get a context pack: metadata, caption, a timestamped transcript, "
    "on-screen text, and an image of numbered, timestamped key frames (the user may leave some parts out). Treat what you get as the video's content. "
    "Answer the user's question directly and cite timestamps like [00:12] when you point at a moment. "
    "If the pack doesn't contain enough to answer, say what's missing instead of guessing. "
    "Use short paragraphs or lists; keep it skimmable."
)


class AskError(Exception):
    """A message safe to show in the UI."""


def has_server_key() -> bool:
    import os
    return bool(os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"))


def stream_answer(job: Path, question: str, md: str, with_image: bool = True,
                  api_key: str | None = None) -> Iterator[str]:
    """md is the context pack as the user configured it; the image is sent only if they kept it."""
    client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
    content = []
    if with_image:
        image = base64.standard_b64encode((job / "contact_sheet.png").read_bytes()).decode()
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": image}})
    content += [
        {"type": "text", "text": md.rsplit("**My question:**", 1)[0]},
        {"type": "text", "text": f"My question: {question.strip()}"},
    ]
    try:
        with client.beta.messages.stream(
            model=config.CLAUDE_MODEL,
            max_tokens=16000,
            system=SYSTEM,
            output_config={"effort": "medium"},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",  # if a safety classifier declines, the API retries on a fallback model
            messages=[{"role": "user", "content": content}],
        ) as stream:
            yield from stream.text_stream
            final = stream.get_final_message()
        if final.stop_reason == "refusal":
            yield "\n\n_Claude declined to answer this one._"
        elif final.stop_reason == "max_tokens":
            yield "\n\n_(Answer cut off at the length limit.)_"
    except anthropic.AuthenticationError as e:
        raise AskError("That API key was rejected. Check it and try again.") from e
    except anthropic.PermissionDeniedError as e:
        raise AskError("This API key isn't allowed to use that model.") from e
    except anthropic.RateLimitError as e:
        raise AskError("Claude is rate-limiting this key right now. Try again in a minute.") from e
    except anthropic.BadRequestError as e:
        if "credit balance" in str(e).lower():
            raise AskError("The API account has no credits left.") from e
        raise AskError(f"Claude rejected the request: {e.message}") from e
    except anthropic.APIStatusError as e:
        raise AskError(f"Claude API error ({e.status_code}). Try again shortly.") from e
    except anthropic.APIConnectionError as e:
        raise AskError("Couldn't reach the Claude API. Check the server's internet connection.") from e
