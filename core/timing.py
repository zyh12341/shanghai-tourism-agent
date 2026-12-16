"""Per-request monotonic timings, inherited by child tasks without cross-user state."""
from contextvars import ContextVar
from contextlib import contextmanager
from dataclasses import dataclass, field
import time
import uuid

current_metrics = ContextVar('request_metrics', default=None)
FIELDS = ('embedding_time', 'intent_llm_time', 'dify_time', 'evidence_filter_time',
          'evidence_llm_time', 'llm_queue_time', 'generation_time')


@dataclass
class RequestMetrics:
    budget: float = 90
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    started: float = field(default_factory=time.perf_counter)
    times: dict = field(default_factory=lambda: dict.fromkeys(FIELDS, 0.0))
    calls: list = field(default_factory=list)
    generation_ttft: float = None
    first_visible_time: float = None
    generation_finished_at: float = None
    outcome: str = 'running'
    event_loop_max_lag: float = 0
    schema_repair_count: int = 0
    structured_invocations: dict = field(default_factory=dict)
    trace: list = field(default_factory=list)
    diagnosis: dict = field(default_factory=dict)
    final_status: str = None
    reason_code: str = None
    error_code: str = None
    debug_query: bool = False

    def remaining(self):
        return max(0.001, self.budget - (time.perf_counter() - self.started))

    def expired(self):
        return time.perf_counter()-self.started >= self.budget

    @contextmanager
    def phase(self, name):
        start = time.perf_counter()
        try:
            yield
        finally:
            self.times[name] = self.times.get(name, 0) + time.perf_counter() - start

    def visible(self):
        if self.first_visible_time is None:
            self.first_visible_time = time.perf_counter() - self.started

    def snapshot(self):
        return {**{k: round(v, 6) for k, v in self.times.items()},
                'request_id': self.request_id, 'units': 'seconds',
                'generation_ttft': self.generation_ttft, 'first_visible_time': self.first_visible_time,
                'generation_finished_at': self.generation_finished_at,
                'event_loop_max_lag': self.event_loop_max_lag,'schema_repair_count':self.schema_repair_count,
                'structured_invocations':self.structured_invocations,
                'total_time': time.perf_counter() - self.started, 'llm_call_count': len(self.calls),
                'prompt_tokens': sum(c.get('prompt_tokens', 0) or 0 for c in self.calls) if self.calls and all(c.get('prompt_tokens') is not None for c in self.calls) else None,
                'output_tokens': sum(c.get('completion_tokens', 0) or 0 for c in self.calls) if self.calls and all(c.get('completion_tokens') is not None for c in self.calls) else None,
                'diagnosis': self.diagnosis,
                'calls': self.calls, 'outcome': self.outcome}
