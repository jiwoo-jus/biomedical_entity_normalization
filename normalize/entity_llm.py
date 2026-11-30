"""Batched, per-item cached GPT calls for drug and disease normalization.

Each item is cached on its own (hash of task kind, prompt version, system prompt, model,
reasoning setting and the item's data), so changing one label never invalidates the
others, and re-runs make no API calls. Transport, schema validation and one repair
round come from llm_client.LLMClient.
"""
from __future__ import annotations

import hashlib
import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from .llm_client import LLMClient, load_endpoint


def S(t='string', **kw):
    return {'type': t, **kw}


def nullable(t='string', **kw):
    return {'type': [t, 'null'], **kw}


def enum(values, null=False):
    return {'type': ['string', 'null'] if null else 'string', 'enum': list(values) + ([None] if null else [])}


def obj(**props):
    return {'type': 'object', 'additionalProperties': False, 'properties': props, 'required': list(props)}


def arr(item, **kw):
    return {'type': 'array', 'items': item, **kw}


def batch_schema(item_schema):
    return obj(items=arr(item_schema))


class LLMRunner:
    def __init__(self, api_env, cache_dir, request_dir, workers=6, max_output_tokens=16000,
                 price=(2.5, 15.0)):
        self.endpoint = load_endpoint(api_env, 'azure', execute=True)
        self.cache = Path(cache_dir)
        self.request_dir = Path(request_dir)
        self.workers = workers
        self.max_output_tokens = max_output_tokens
        self.price = price
        self.lock = threading.Lock()
        self.usage = {'calls': 0, 'cached_items': 0, 'new_items': 0, 'prompt_tokens': 0, 'completion_tokens': 0,
                      'reasoning_tokens': 0, 'by_task': {}}

    def _key(self, task, version, system, reasoning, data):
        blob = json.dumps({'task': task, 'version': version, 'system': system, 'model': self.endpoint.model,
                           'reasoning': reasoning, 'data': data}, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(blob.encode()).hexdigest()

    def run(self, task, version, system, items, item_schema, batch_size, reasoning='low', instruction='',
            check=None, max_output_tokens=None):
        """items: list of dicts each with a unique 'key'. Returns {key: result_dict}.

        `check(item, result)` may raise ValueError to trigger the repair round."""
        folder = self.cache / task
        folder.mkdir(parents=True, exist_ok=True)
        results, todo = {}, []
        for it in items:
            h = self._key(task, version, system + ('\n' + instruction if instruction else ''), reasoning, it)
            path = folder / f'{h}.json'
            if path.exists():
                results[it['key']] = json.loads(path.read_text())['result']
                self.usage['cached_items'] += 1
            else:
                todo.append((it, path))
        batches = [todo[i:i + batch_size] for i in range(0, len(todo), batch_size)]
        schema = batch_schema(item_schema)

        def execute(batch):
            keys = [it['key'] for it, _ in batch]
            payload = [it for it, _ in batch]

            def validate(value):
                got = [x['key'] for x in value['items']]
                if sorted(got) != sorted(keys):
                    missing, extra = sorted(set(keys) - set(got)), sorted(set(got) - set(keys))
                    raise ValueError(f'Return exactly one item per key. Missing: {missing[:20]}; unexpected: {extra[:20]}; duplicates: {len(got) - len(set(got))}')
                if check:
                    by = {x['key']: x for x in value['items']}
                    errs = []
                    for it in payload:
                        try:
                            check(it, by[it['key']])
                        except ValueError as e:
                            errs.append(f'{it["key"]}: {e}')
                    if errs:
                        raise ValueError('; '.join(errs[:25]))

            client = LLMClient(self.endpoint, self.request_dir / task, max_output_tokens or self.max_output_tokens,
                               body_options={'reasoning_effort': reasoning, 'store': False}, max_repairs=1)
            user = (instruction + '\n\nINPUT ITEMS (JSON):\n' + json.dumps(payload, ensure_ascii=False, indent=1))
            name = f'{task}_{uuid.uuid4().hex[:12]}'
            value = client.call(name, [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}], schema, validate)
            with self.lock:
                self.usage['calls'] += 1
                t = self.usage['by_task'].setdefault(task, {'calls': 0, 'items': 0, 'prompt_tokens': 0, 'completion_tokens': 0})
                t['calls'] += 1
                t['items'] += len(batch)
                for u in client.usage:
                    usage = u.get('usage') or {}
                    for k in ('prompt_tokens', 'completion_tokens'):
                        self.usage[k] += usage.get(k, 0)
                        t[k] += usage.get(k, 0)
                    self.usage['reasoning_tokens'] += (usage.get('completion_tokens_details') or {}).get('reasoning_tokens', 0)
            by = {x['key']: x for x in value['items']}
            out = {}
            for it, path in batch:
                path.write_text(json.dumps({'task': task, 'version': version, 'item': it, 'result': by[it['key']]}, ensure_ascii=False))
                out[it['key']] = by[it['key']]
            return out

        if batches:
            print(f'  [{task}] {len(todo)} new items in {len(batches)} calls ({len(results)} cached)', flush=True)
        failures = []
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            futures = {pool.submit(execute, b): b for b in batches}
            for i, f in enumerate(as_completed(futures), 1):
                try:
                    results.update(f.result())
                    self.usage['new_items'] += len(futures[f])
                except Exception as exc:  # retry the batch item by item before giving up
                    failures.append((futures[f], exc))
                if i % 10 == 0:
                    print(f'  [{task}] {i}/{len(batches)} calls done', flush=True)
        for batch, exc in failures:
            print(f'  [{task}] batch failed ({str(exc)[:200]}); retrying items singly', flush=True)
            for single in batch:
                results.update(execute([single]))
                self.usage['new_items'] += 1
        return results

    def cost(self):
        return round(self.usage['prompt_tokens'] / 1e6 * self.price[0] + self.usage['completion_tokens'] / 1e6 * self.price[1], 2)
