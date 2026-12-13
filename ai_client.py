"""Client per modelli gratuiti senza credenziali."""

import logging
import re
from functools import lru_cache
from threading import Lock
from time import monotonic, sleep

import requests

import config


_pollinations_lock = Lock()
_next_pollinations_request = 0.0
POLLINATIONS_INTERVAL = 46
logger = logging.getLogger(__name__)


class CompletionUnavailable(Exception):
    pass


class CompletionPayloadError(CompletionUnavailable):
    pass


@lru_cache(maxsize=4)
def _other_anonymous_model(primary):
    try:
        response = requests.get(config.POLLINATIONS_URL.rsplit("/", 1)[0] + "/models", timeout=4)
        response.raise_for_status()
        models = [item for item in response.json() if item.get("tier") == "anonymous" and item.get("name")]
        return next((item["name"] for item in models if primary not in
                     [item["name"], *item.get("aliases", [])]), "")
    except (requests.RequestException, ValueError, TypeError, AttributeError):
        return ""


def alternative_anonymous_model():
    if config.COMPLETION_URL != config.POLLINATIONS_URL:
        return ""
    return _other_anonymous_model(config.COMPLETION_MODEL)


def _reserve_pollinations_slot():
    global _next_pollinations_request
    with _pollinations_lock:
        delay = _next_pollinations_request - monotonic()
        if delay > 0:
            sleep(delay)
        _next_pollinations_request = monotonic() + POLLINATIONS_INTERVAL


def _rate_limit_delay(response, pollinations):
    status = response.status_code
    message = ""
    if status == 402 and pollinations:
        try:
            error = response.json()["error"]
            if error["code"] != "FREE_LIMIT":
                return None
            message = error.get("message", "")
        except (ValueError, TypeError, KeyError):
            return None
    elif status != 429:
        return None

    retry_after = response.headers.get("Retry-After", "")
    if not retry_after.isdecimal():
        hint = re.search(r"Retry after (\d+)s", str(message), re.I)
        retry_after = hint[1] if hint else str(POLLINATIONS_INTERVAL if pollinations else 2)
    delay = int(retry_after)
    return delay + 1 if delay <= 60 else None


def _defer_retry(delay, pollinations):
    global _next_pollinations_request
    if pollinations:
        with _pollinations_lock:
            _next_pollinations_request = max(_next_pollinations_request, monotonic() + delay)
    elif delay:
        sleep(delay)


def get_completion(prompt: str, system: str = "", model: str = "") -> str:
    if not config.COMPLETION_URL:
        raise CompletionUnavailable()
    pollinations = config.COMPLETION_URL == config.POLLINATIONS_URL
    for attempt in range(2):
        if pollinations:
            _reserve_pollinations_slot()
        try:
            response = requests.post(
                config.COMPLETION_URL,
                json={
                    "model": model or config.COMPLETION_MODEL,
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
        except requests.HTTPError as exc:
            delay = _rate_limit_delay(exc.response, pollinations) if exc.response is not None else None
            status = exc.response.status_code if exc.response is not None else None
            logger.info("Risposta HTTP del modello: %s; tentativo %d", status, attempt + 1)
            if status == 413:
                raise CompletionPayloadError() from exc
            if delay is not None and (pollinations or not attempt):
                _defer_retry(delay, pollinations)
            if attempt or delay is None:
                raise CompletionUnavailable() from exc
        except (requests.Timeout, ValueError, KeyError, TypeError, IndexError) as exc:
            logger.info("Risposta del modello assente o non valida (%s); tentativo %d", type(exc).__name__, attempt + 1)
            if attempt:
                error = CompletionUnavailable if isinstance(exc, requests.Timeout) else CompletionPayloadError
                raise error() from exc
        except requests.RequestException as exc:
            raise CompletionUnavailable() from exc
