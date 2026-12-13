"""Client per modelli gratuiti senza credenziali."""

from threading import Lock
from time import monotonic, sleep

import requests

import config


_pollinations_lock = Lock()
_next_pollinations_request = 0.0
POLLINATIONS_INTERVAL = 46


class CompletionUnavailable(Exception):
    pass


def _reserve_pollinations_slot():
    global _next_pollinations_request
    with _pollinations_lock:
        delay = _next_pollinations_request - monotonic()
        if delay > 0:
            sleep(delay)
        _next_pollinations_request = monotonic() + POLLINATIONS_INTERVAL


def get_completion(prompt: str, system: str = "") -> str:
    if not config.COMPLETION_URL:
        raise CompletionUnavailable()
    if config.COMPLETION_URL == config.POLLINATIONS_URL:
        _reserve_pollinations_slot()
    try:
        response = requests.post(
            config.COMPLETION_URL,
            json={
                "model": config.COMPLETION_MODEL,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                "temperature": 0.1,
                "max_tokens": 5000,
            },
            timeout=(5, 30),
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Risposta vuota")
        return content.strip()
    except (requests.RequestException, ValueError, KeyError, TypeError, IndexError) as exc:
        raise CompletionUnavailable() from exc
