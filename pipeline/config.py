"""Typed configuration loaded from config/*.yaml."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import yaml

_DURATION = re.compile(r"^\s*(\d+)\s*([smhd])\s*$")
_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}


def parse_duration(value: str | int | float) -> timedelta:
    """'90s' / '15m' / '6h' / '7d' -> timedelta. Bare numbers are seconds."""
    if isinstance(value, (int, float)):
        return timedelta(seconds=value)
    m = _DURATION.match(str(value))
    if not m:
        raise ValueError(f"invalid duration: {value!r}")
    return timedelta(**{_UNITS[m.group(2)]: int(m.group(1))})


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 5
    backoff_seconds: tuple[int, ...] = (60, 300, 900, 1800, 3600)

    def delay_after(self, attempt: int) -> timedelta:
        """Delay before the next try, after `attempt` failed attempts (1-based)."""
        idx = min(max(attempt - 1, 0), len(self.backoff_seconds) - 1)
        return timedelta(seconds=self.backoff_seconds[idx])


@dataclass(frozen=True)
class Labels:
    matched: str = "DH/Brox/Matched"
    processed: str = "DH/Brox/Processed"
    quarantine: str = "DH/Brox/Quarantine"
    ignored: str = "DH/Brox/Ignored"

    def all(self) -> tuple[str, ...]:
        return (self.matched, self.processed, self.quarantine, self.ignored)


DEFAULT_ALLOWED_MIME = (
    "application/pdf", "text/csv", "application/json", "text/plain",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "image/png", "image/jpeg",
)


@dataclass(frozen=True)
class BroxEmailConfig:
    sender: str
    to: str
    provider: str = "gmail_api"
    cc: tuple[str, ...] = ()
    custom_header: str = "X-DarkHorse-Workflow-ID"
    message_id_domain: str = "darkhorse.agency"
    # outgoing
    attach_format: str = "jpg"
    jpeg_quality: int = 90
    include_scores_template_csv: bool = True
    max_total_attachment_mb: float = 20
    signed_link_ttl: timedelta = timedelta(days=7)
    send_retry: RetryPolicy = field(default_factory=RetryPolicy)
    stale_sending_after: timedelta = timedelta(minutes=5)
    # incoming
    labels: Labels = field(default_factory=Labels)
    allowed_reply_senders: tuple[str, ...] = ()
    allowed_reply_domains: tuple[str, ...] = ()
    require_sender_auth_pass: bool = True
    incoming_allowed_mime: tuple[str, ...] = DEFAULT_ALLOWED_MIME
    incoming_max_file_mb: float = 25
    malware_scan: bool = True
    # timing
    reminder_after: timedelta = timedelta(hours=6)
    max_reminders: int = 1
    response_timeout: timedelta = timedelta(hours=24)
    on_timeout: str = "hold"          # hold | fallback
    on_send_failure: str = "hold"     # hold | fallback
    max_follow_ups: int = 2
    late_reply_policy: str = "attach"
    retention_days: int = 365

    def __post_init__(self):
        if self.on_timeout not in ("hold", "fallback"):
            raise ValueError("on_timeout must be 'hold' or 'fallback'")
        if self.on_send_failure not in ("hold", "fallback"):
            raise ValueError("on_send_failure must be 'hold' or 'fallback'")


@dataclass(frozen=True)
class BroxConfig:
    channel: str
    email: BroxEmailConfig


def _email_from_dict(d: dict[str, Any]) -> BroxEmailConfig:
    att = d.get("attachments", {}) or {}
    inc = d.get("incoming_attachments", {}) or {}
    mon = d.get("monitor", {}) or {}
    retry = d.get("send_retry", {}) or {}
    labels = mon.get("processing_labels", {}) or {}
    return BroxEmailConfig(
        provider=d.get("provider", "gmail_api"),
        sender=d["from"],
        to=d["to"],
        cc=tuple(d.get("cc") or ()),
        custom_header=d.get("custom_header", "X-DarkHorse-Workflow-ID"),
        message_id_domain=d.get("message_id_domain", "darkhorse.agency"),
        attach_format=att.get("format", "jpg"),
        jpeg_quality=int(att.get("jpeg_quality", 90)),
        include_scores_template_csv=bool(att.get("include_scores_template_csv", True)),
        max_total_attachment_mb=float(att.get("max_total_mb", 20)),
        signed_link_ttl=parse_duration(d.get("signed_link_ttl", "7d")),
        send_retry=RetryPolicy(
            max_attempts=int(retry.get("max_attempts", 5)),
            backoff_seconds=tuple(retry.get("backoff_seconds", (60, 300, 900, 1800, 3600))),
        ),
        labels=Labels(
            matched=labels.get("matched", "DH/Brox/Matched"),
            processed=labels.get("processed", "DH/Brox/Processed"),
            quarantine=labels.get("quarantine", "DH/Brox/Quarantine"),
            ignored=labels.get("ignored", "DH/Brox/Ignored"),
        ),
        allowed_reply_senders=tuple(s.lower() for s in d.get("allowed_reply_senders") or ()),
        allowed_reply_domains=tuple(s.lower() for s in d.get("allowed_reply_domains") or ()),
        require_sender_auth_pass=bool(d.get("require_sender_auth_pass", True)),
        incoming_allowed_mime=tuple(inc.get("allowed_mime") or DEFAULT_ALLOWED_MIME),
        incoming_max_file_mb=float(inc.get("max_file_mb", 25)),
        malware_scan=bool(inc.get("malware_scan", True)),
        reminder_after=parse_duration(d.get("reminder_after", "6h")),
        max_reminders=int(d.get("max_reminders", 1)),
        response_timeout=parse_duration(d.get("response_timeout", "24h")),
        on_timeout=d.get("on_timeout", "hold"),
        on_send_failure=d.get("on_send_failure", "hold"),
        max_follow_ups=int(d.get("max_follow_ups", 2)),
        late_reply_policy=d.get("late_reply_policy", "attach"),
        retention_days=int(d.get("retention_days", 365)),
    )


def load_brox_config(path: str | Path) -> BroxConfig:
    raw = yaml.safe_load(Path(path).read_text())
    return BroxConfig(channel=raw.get("channel", "email"), email=_email_from_dict(raw["email"]))


# --- pipeline settings (config/pipeline.yaml) ------------------------------------------------

@dataclass(frozen=True)
class OpenModelSettings:
    model: str = "darkhorse"
    temperature: float = 0.4
    max_tokens: int = 8192
    max_tool_rounds: int = 8
    extra_body: dict = field(default_factory=dict)


@dataclass(frozen=True)
class AgentSettings:
    provider: str = "claude"          # claude | open_model
    model: str = "claude-opus-5-5"
    max_turns: int = 30
    output_retries: int = 1
    effort: dict[str, str] = field(default_factory=lambda: {
        "scout": "low", "strategist": "high", "voice": "high", "designer": "medium", "inspector": "medium",
        "judge": "medium"})


@dataclass(frozen=True)
class FalRoute:
    model: str
    fallback: str | None = None
    supports_negative_prompt: bool = False


@dataclass(frozen=True)
class PipelineConfig:
    n_angles: int = 3
    n_concepts: int = 2
    threshold: float = 7.0
    max_revisions: int = 2
    agents: AgentSettings = field(default_factory=AgentSettings)
    open_model: OpenModelSettings = field(default_factory=OpenModelSettings)
    formats: dict[str, tuple[int, int]] = field(default_factory=lambda: {
        "1x1": (1080, 1080), "4x5": (1080, 1350), "9x16": (1080, 1920)})
    safe_zones: dict[str, dict[str, int]] = field(default_factory=lambda: {
        "1x1": {"top": 60, "bottom": 60, "side": 60}, "4x5": {"top": 70, "bottom": 70, "side": 60},
        "9x16": {"top": 250, "bottom": 250, "side": 70}})
    headline_font: str = "assets/fonts/Anton-Regular.ttf"
    stat_font: str = "assets/fonts/Oswald.ttf"
    stat_weight: str = "SemiBold"
    min_contrast: float = 4.5
    max_text_height: float = 0.32     # headline + stat line, as a share of the image height
    fal_routes: dict[str, FalRoute] = field(default_factory=lambda: {
        "cinematic_scene": FalRoute("fal-ai/flux-pro/v1.1", "fal-ai/flux/dev")})
    fal_generation_sizes: dict[str, tuple[int, int]] = field(default_factory=lambda: {
        "1x1": (1088, 1088), "4x5": (1088, 1360), "9x16": (1088, 1936)})
    fal_timeout_seconds: int = 180
    max_rerenders: int = 2            # extra tries when Fal.ai fails
    vision_qc: bool = True            # Agent 04b looks at every background
    max_vision_rerenders: int = 3     # extra tries when the image itself is bad


def load_pipeline_config(path: str | Path = "config/pipeline.yaml", root: str | Path | None = None) -> PipelineConfig:
    root = Path(root) if root else Path(path).resolve().parent.parent
    raw = yaml.safe_load(Path(path).read_text())
    ag = raw.get("agents", {}) or {}
    ty = raw.get("typography", {}) or {}
    fal = raw.get("fal", {}) or {}
    routes, sizes = {}, None
    models_file = fal.get("models_file")
    if models_file:
        fm = yaml.safe_load((root / models_file).read_text())
        routes = {k: FalRoute(v["model"], v.get("fallback"), bool(v.get("supports_negative_prompt", False)))
                  for k, v in (fm.get("routes") or {}).items()}
        sizes = {k: tuple(v) for k, v in (fm.get("generation_sizes") or {}).items()}
    defaults = PipelineConfig()
    return PipelineConfig(
        n_angles=int(raw.get("variants", {}).get("n_angles", 3)),
        n_concepts=int(raw.get("variants", {}).get("n_concepts", 2)),
        threshold=float(raw.get("judging", {}).get("threshold", 7.0)),
        max_revisions=int(raw.get("judging", {}).get("max_revisions", 2)),
        agents=AgentSettings(provider=ag.get("provider", "claude"), model=ag.get("model", "claude-opus-5-5"), max_turns=int(ag.get("max_turns", 30)),
                             output_retries=int(ag.get("output_retries", 1)),
                             effort=dict(ag.get("effort") or AgentSettings().effort)),
        open_model=OpenModelSettings(**{k: v for k, v in (raw.get("open_model") or {}).items()
                                         if k in OpenModelSettings.__dataclass_fields__}),
        formats={k: tuple(v) for k, v in (raw.get("formats") or {}).items()} or defaults.formats,
        safe_zones=raw.get("safe_zones") or defaults.safe_zones,
        headline_font=str(root / ty.get("headline_font", defaults.headline_font)),
        stat_font=str(root / ty.get("stat_font", defaults.stat_font)),
        stat_weight=ty.get("stat_weight", "SemiBold"),
        min_contrast=float(ty.get("min_contrast", 4.5)),
        max_text_height=float(ty.get("max_text_height", 0.32)),
        fal_routes=routes or defaults.fal_routes,
        fal_generation_sizes=sizes or defaults.fal_generation_sizes,
        fal_timeout_seconds=int(fal.get("timeout_seconds", 180)),
        max_rerenders=int(fal.get("max_rerenders", 2)),
        vision_qc=bool(fal.get("vision_qc", True)),
        max_vision_rerenders=int(fal.get("max_vision_rerenders", 3)),
    )


def load_env_file(path: str | Path = ".env") -> list[str]:
    """Load KEY=VALUE lines from a .env file into os.environ without overriding variables already set.
    Returns the names that were loaded (never the values)."""
    import os

    p = Path(path)
    if not p.exists():
        return []
    loaded = []
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip().removeprefix("export ").strip(), value.strip().strip('"').strip("'")
        if key and value and key not in os.environ:
            os.environ[key] = value
            loaded.append(key)
    return loaded
