from django.db import models


class SearchLog(models.Model):
    """Records every agentic search request end-to-end for monitoring."""

    # ── Request ───────────────────────────────────────────────────────────────
    question = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    # ── Router step ───────────────────────────────────────────────────────────
    routed_endpoints = models.JSONField(default=list)
    router_latency_ms = models.IntegerField(null=True, blank=True)

    # ── Executor step ─────────────────────────────────────────────────────────
    answer = models.TextField(blank=True)
    executor_latency_ms = models.IntegerField(null=True, blank=True)

    # ── API calls ─────────────────────────────────────────────────────────────
    # Full detail: method, endpoint, payload, curl, results (status + data)
    api_calls = models.JSONField(default=list)
    api_call_count = models.IntegerField(default=0)

    # ── Outcome ───────────────────────────────────────────────────────────────
    total_latency_ms = models.IntegerField(null=True, blank=True)
    had_error = models.BooleanField(default=False, db_index=True)
    error_detail = models.TextField(blank=True)

    class Meta:
        app_label = "agenticsearch"
        ordering = ["-created_at"]
        verbose_name = "Search Log"
        verbose_name_plural = "Search Logs"

    def __str__(self):
        return f"[{self.created_at:%Y-%m-%d %H:%M:%S}] {self.question[:80]}"
