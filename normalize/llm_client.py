"""Azure and local OpenAI-compatible Chat Completions transport, without secret logs."""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, urlsplit

import jsonschema
import requests
import yaml

from datetime import datetime, timezone


def now():
    return datetime.now(timezone.utc).isoformat()


@dataclass(repr=False)
class Endpoint:
    provider: str
    model: str
    url: str
    headers: dict = field(repr=False)
    secrets: list = field(repr=False)

    def metadata(self):
        return {'provider': self.provider, 'model': self.model, 'url': self.url}

    def redact(self, text):
        for secret in self.secrets:
            if secret:
                text = text.replace(secret, '[REDACTED]')
        return text


def load_endpoint(path, provider, model=None, base_url=None, execute=False):
    cfg = yaml.safe_load(Path(path).read_text()) or {}
    if not isinstance(cfg, dict):
        raise ValueError('API configuration must be a YAML mapping')
    def setting(name, default=None):
        return os.environ.get(name.upper()) or cfg.get(name, default)
    secrets = [str(v) for k, v in cfg.items() if any(s in k.lower() for s in ('key', 'secret', 'token', 'password')) and v]
    headers = {'Content-Type': 'application/json'}
    if provider == 'azure':
        model = model or setting('azure_openai_deployment')
        base = (base_url or setting('azure_openai_endpoint', '')).rstrip('/')
        version = str(setting('azure_openai_api_version', '2024-10-21'))
        secret = setting('azure_openai_api_key', '')
        if execute and not secret:
            raise ValueError('Azure API key is not configured')
        if secret:
            headers['api-key'] = secret
        url = f'{base}/openai/deployments/{quote(str(model), safe="")}/chat/completions?api-version={quote(version)}'
    elif provider == 'local':
        model = model or setting('qwen_model', 'Qwen/Qwen3.8-27B')
        base = (base_url or setting('qwen_base_url') or setting('qwen_3_8_27b', 'http://127.0.0.1:8000')).rstrip('/')
        secret = setting('qwen_api_key', '')
        if not base.endswith('/v1'):
            base += '/v1'
        url = base + '/chat/completions'
        if secret:
            headers['Authorization'] = 'Bearer ' + secret
    else:
        raise ValueError('Supported providers: azure, local')
    parsed = urlsplit(base)
    if not model or parsed.scheme not in ('http', 'https') or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('Provide a model and a clean HTTP(S) base URL without credentials or query parameters')
    if secret:
        secrets.append(str(secret))
    return Endpoint(provider, str(model), url, headers, secrets)


def make_body(endpoint, messages, schema, max_output_tokens, response_format='auto', enable_thinking=False):
    mode = ('json_schema' if endpoint.provider == 'azure' else 'json_object') if response_format == 'auto' else response_format
    body = {'model': endpoint.model, 'messages': messages, 'stream': False}
    body['max_completion_tokens' if endpoint.provider == 'azure' else 'max_tokens'] = max_output_tokens
    if mode == 'json_schema':
        body['response_format'] = {'type': 'json_schema', 'json_schema': {'name': 'ooc_evidence', 'strict': True, 'schema': schema}}
    elif mode == 'json_object':
        body['response_format'] = {'type': 'json_object'}
    elif mode != 'none':
        raise ValueError('Unknown response format')
    if endpoint.provider == 'local':
        body['chat_template_kwargs'] = {'enable_thinking': enable_thinking}
    return body


def parse_completion(payload, schema):
    choices = payload.get('choices')
    if not isinstance(choices, list) or len(choices) != 1:
        raise ValueError('Expected exactly one completion')
    choice = choices[0]
    if choice.get('finish_reason') != 'stop':
        raise ValueError(f'Incomplete completion: {choice.get("finish_reason")}')
    message = choice.get('message') or {}
    if message.get('refusal'):
        raise ValueError('Model refused the request')
    content = message.get('content')
    if not isinstance(content, str):
        raise ValueError('Missing response content')
    text = content.strip()
    if text.startswith('```'):
        text = re.sub(r'^```(?:json)?\s*|\s*```$', '', text)
    data = json.loads(text)
    jsonschema.Draft202012Validator(schema).validate(data)
    return data


class LLMClient:
    def __init__(self, endpoint, output, max_output_tokens, response_format='auto', read_timeout=600,
                 max_attempts=2, max_repairs=1, enable_thinking=False, local_context_check=False,
                 body_options=None):
        self.endpoint = endpoint
        self.output = Path(output)
        self.output.mkdir(parents=True, exist_ok=True)
        self.max_output_tokens = max_output_tokens
        self.response_format = response_format
        self.read_timeout = read_timeout
        self.max_attempts = max_attempts
        self.max_repairs = max_repairs
        self.enable_thinking = enable_thinking
        self.local_context_check = local_context_check
        self.body_options = body_options or {}
        if set(self.body_options) - {'reasoning_effort', 'temperature', 'store'}:
            raise ValueError('Unsupported extra completion options')
        self.usage = []

    def context_count(self, body):
        if self.endpoint.provider != 'local' or not self.local_context_check:
            return None
        url = self.endpoint.url.removesuffix('/v1/chat/completions') + '/tokenize'
        response = requests.post(url, headers=self.endpoint.headers,
                                 json={k: body[k] for k in ('model', 'messages', 'chat_template_kwargs')},
                                 timeout=(15, 30), allow_redirects=False)
        if response.status_code in (404, 405):
            return None  # Other compatible servers may not expose vLLM tokenization.
        if not response.ok:
            raise RuntimeError(f'Local token-budget check failed: HTTP {response.status_code}')
        data = response.json()
        return {'input_tokens': int(data['count']), 'max_model_len': int(data['max_model_len'])}

    def save(self, path, value):
        text = json.dumps(value, ensure_ascii=False, indent=2)
        path.write_text(self.endpoint.redact(text) + '\n', encoding='utf-8')

    def call(self, name, messages, schema, validator):
        folder = self.output / name
        folder.mkdir(exist_ok=False)
        messages = list(messages)
        original_messages = list(messages)
        errors = []
        for repair in range(self.max_repairs + 1):
            body = make_body(self.endpoint, messages, schema, self.max_output_tokens, self.response_format, self.enable_thinking)
            body.update(self.body_options)
            budget = self.context_count(body)
            if budget and budget['input_tokens'] + self.max_output_tokens > budget['max_model_len'] and repair:
                # Preserve all source input and error feedback. A previous long draft
                # is dispensable; silently truncating the paper or answer is not.
                messages = original_messages + [messages[-1]]
                body = make_body(self.endpoint, messages, schema, self.max_output_tokens, self.response_format, self.enable_thinking)
                budget = self.context_count(body)
                budget['previous_draft_omitted'] = True
            if budget:
                self.save(folder / f'context_budget_{repair}.json', budget)
                if budget['input_tokens'] + self.max_output_tokens > budget['max_model_len']:
                    raise RuntimeError('Input plus requested output exceeds local model context; reduce --context-chars or --max-output-tokens')
            self.save(folder / f'request_{repair}.json', {'endpoint': self.endpoint.metadata(), 'body': body})
            payload = None
            for attempt in range(self.max_attempts):
                prefix = folder / f'repair_{repair}_attempt_{attempt}'
                meta = {'started_at': now(), 'state': 'started'}
                self.save(prefix.with_suffix('.meta.json'), meta)
                try:
                    response = requests.post(self.endpoint.url, headers=self.endpoint.headers, json=body,
                                             timeout=(15, self.read_timeout), allow_redirects=False)
                    meta['http_status'] = response.status_code
                    raw = self.endpoint.redact(response.text)
                    prefix.with_suffix('.response.txt').write_text(raw)
                    if response.status_code >= 300:
                        if response.status_code in (408, 409, 429) or response.status_code >= 500:
                            raise requests.RequestException(f'HTTP {response.status_code}')
                        raise RuntimeError(f'HTTP {response.status_code}: {raw[:700]}')
                    payload = response.json()
                    self.usage.append({'stage': name, 'repair': repair, 'attempt': attempt,
                                       'usage': payload.get('usage'), 'model': payload.get('model'),
                                       'response_id': payload.get('id')})
                    meta.update(state='response_received', finished_at=now(), usage=payload.get('usage'))
                    self.save(prefix.with_suffix('.meta.json'), meta)
                    break
                except requests.RequestException as exc:
                    meta.update(state='network_error', error=type(exc).__name__, finished_at=now())
                    self.save(prefix.with_suffix('.meta.json'), meta)
                    if attempt + 1 == self.max_attempts:
                        raise RuntimeError('LLM transport failed; see redacted attempt metadata') from None
                    time.sleep(min(10, 2 ** (attempt + 1)))
                except Exception as exc:
                    meta.update(state='failed', error=self.endpoint.redact(str(exc)), finished_at=now())
                    self.save(prefix.with_suffix('.meta.json'), meta)
                    raise
            try:
                parsed = parse_completion(payload, schema)
                validator(parsed)
                self.save(folder / 'validated.json', parsed)
                return parsed
            except (ValueError, jsonschema.ValidationError) as exc:
                error = self.endpoint.redact(str(exc))[:3500]
                errors.append(error)
                self.save(folder / 'validation_errors.json', errors)
                if repair == self.max_repairs:
                    raise RuntimeError(f'{name} failed schema/evidence validation: {error}') from None
                content = (payload.get('choices') or [{}])[0].get('message', {}).get('content') or ''
                # Request only corrections; keep original source evidence authoritative.
                messages += [{'role': 'assistant', 'content': content},
                             {'role': 'user', 'content': 'Correct your JSON using the ORIGINAL evidence. Validation errors: ' + error +
                              '\nDo not invent quotes. Use exact contiguous source wording and correct PDF page numbers. Return the complete corrected JSON.'}]
        raise RuntimeError('Unreachable')
