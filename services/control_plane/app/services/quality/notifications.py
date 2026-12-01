"""Data Quality (f2dq) notifications — global webhook + email delivery.

One global configuration (``control_plane.f2dq_notification_settings``,
row ``id = 1``) applies to every f2dq project. After each successful
regeneration the runner calls :func:`notify_new_alerts`, which reads the
project's fresh ``alerts.json``, drops every alert already recorded in
``control_plane.f2dq_sent_alerts`` for that channel, sends one message per
channel for the rest and records their keys.

Delivery is strictly best-effort: every failure is logged and swallowed so
a broken webhook or SMTP server can never fail a regeneration. Alerts whose
delivery failed are *not* recorded, so the next sync retries them.

Channels:

* ``webhook`` — HTTP POST of a JSON body that is a valid Slack
  incoming-webhook payload (``text`` + ``blocks``) and also carries a
  generic ``event`` / ``project`` / ``alerts`` section for any other
  receiver.
* ``email`` — HTML mail through the control plane's SMTP settings (the
  ``fast2dev-control-plane-smtp-secrets`` Secret injected via ``envFrom``).
"""
from __future__ import annotations

import base64
import hashlib
import html
import logging
import os
import smtplib
import ssl
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable, Optional
from urllib.parse import quote

import requests
from cryptography.fernet import Fernet, InvalidToken

from app.config import settings

logger = logging.getLogger("control_plane.f2dq.notifications")

EVENT_TYPES: tuple[str, ...] = ("anomaly", "schema_change", "test")
EVENT_LABELS: dict[str, str] = {
    "anomaly": "Anomaly",
    "schema_change": "Schema change",
    "test": "Test failure",
}
CHANNELS: tuple[str, ...] = ("webhook", "email")
SETTINGS_ROW_ID = 1
MAX_ALERTS_PER_MESSAGE = 20
HTTP_TIMEOUT_SECONDS = 10
SMTP_TIMEOUT_SECONDS = 15


# ---------------------------------------------------------------------------
# Secret handling
# ---------------------------------------------------------------------------

def _fernet() -> Fernet:
    raw = os.getenv("SESSION_SECRET") or os.getenv("CPL_SESSION_SECRET")
    if not raw:
        raw = f"dev-{settings.db_name}"
    key = base64.urlsafe_b64encode(hashlib.sha256(f"f2dq-notifications:{raw}".encode()).digest())
    return Fernet(key)


def encrypt_secret(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt_secret(token: Optional[str]) -> Optional[str]:
    if not token:
        return None
    try:
        return _fernet().decrypt(token.encode()).decode()
    except (InvalidToken, ValueError):
        logger.warning("f2dq notifications: stored webhook URL cannot be decrypted (SESSION_SECRET rotated?)")
        return None


def mask_url(url: Optional[str]) -> Optional[str]:
    """``https://hooks.slack.com/services/T0/B0/abcd1234`` → ``https://hooks.slack.com/••••1234``."""
    if not url:
        return None
    scheme, sep, rest = url.partition("://")
    if not sep:
        return "••••" + url[-4:] if len(url) > 4 else "••••"
    host = rest.split("/", 1)[0].split("@")[-1]
    tail = rest[-4:] if len(rest) > len(host) + 4 else ""
    return f"{scheme}://{host}/••••{tail}"


# ---------------------------------------------------------------------------
# SMTP settings (reused from the control plane's existing SMTP Secret)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SmtpSettings:
    host: str
    port: int
    username: Optional[str]
    password: Optional[str]
    sender: str
    use_ssl: bool
    use_tls: bool


def _env(*names: str) -> Optional[str]:
    for name in names:
        value = os.getenv(name)
        if value:
            return value
    return None


def _truthy(value: Optional[str]) -> Optional[bool]:
    if value is None:
        return None
    return value.strip().lower() in ("1", "true", "yes", "on")


def smtp_settings() -> Optional[SmtpSettings]:
    """Return the SMTP settings or ``None`` when SMTP is not configured.

    Keys come from ``user-console/smtp-secrets`` (``smtp_host`` /
    ``smtp_port`` / ``smtp_username`` / ``password``) with the legacy
    console ``MAIL_*`` names accepted as well.
    """
    host = _env("smtp_host", "SMTP_HOST", "MAIL_SERVER")
    if not host:
        return None
    port_raw = _env("smtp_port", "SMTP_PORT", "MAIL_PORT") or "587"
    try:
        port = int(port_raw)
    except ValueError:
        logger.warning("f2dq notifications: invalid SMTP port")
        return None
    username = _env("smtp_username", "SMTP_USERNAME", "MAIL_USERNAME")
    password = _env("smtp_password", "SMTP_PASSWORD", "MAIL_PASSWORD", "password")
    sender = (
        _env("smtp_from", "SMTP_FROM", "MAIL_DEFAULT_SENDER")
        or (username if username and "@" in username else None)
        or "no-reply@fast2.dev"
    )
    use_ssl = _truthy(_env("MAIL_USE_SSL", "SMTP_USE_SSL"))
    use_tls = _truthy(_env("MAIL_USE_TLS", "SMTP_USE_TLS"))
    if use_ssl is None:
        use_ssl = port == 465
    if use_tls is None:
        use_tls = not use_ssl
    return SmtpSettings(
        host=host,
        port=port,
        username=username,
        password=password,
        sender=sender,
        use_ssl=use_ssl,
        use_tls=use_tls,
    )


# ---------------------------------------------------------------------------
# Alerts
# ---------------------------------------------------------------------------

def _clean_model(model: Any) -> str:
    if not model:
        return "No specific model"
    return str(model).replace('"', "").replace("`", "")


def extract_alerts(alerts_doc: Any) -> list[dict[str, Any]]:
    """Normalise ``alerts.json`` to a flat list of ``{type, model, message, time}``.

    Live exports are a flat list of rows; older shapes are a dict keyed by
    type (``{"anomaly": [...], "schema_change": [...]}``) or wrap rows
    under ``"alerts"``.
    """
    rows: list[tuple[Optional[str], Any]] = []
    if isinstance(alerts_doc, list):
        rows = [(None, r) for r in alerts_doc]
    elif isinstance(alerts_doc, dict):
        if isinstance(alerts_doc.get("alerts"), list):
            rows = [(None, r) for r in alerts_doc["alerts"]]
        else:
            for key, value in alerts_doc.items():
                if key in EVENT_TYPES and isinstance(value, list):
                    rows.extend((key, r) for r in value)
    out: list[dict[str, Any]] = []
    for implied_type, row in rows:
        if not isinstance(row, dict):
            continue
        alert_type = row.get("type") or implied_type
        if alert_type not in EVENT_TYPES:
            continue
        out.append(
            {
                "type": alert_type,
                "model": _clean_model(row.get("model")),
                "message": str(row.get("message") or ""),
                "value": row.get("value"),
                "time": str(row.get("time_window_end") or row.get("time") or ""),
            }
        )
    return out


def alert_key(project: str, alert: dict[str, Any]) -> str:
    raw = "\x1f".join(
        [project, alert["type"], alert["model"], alert["message"], alert["time"]]
    )
    return hashlib.sha256(raw.encode()).hexdigest()


def project_url(project: str) -> str:
    return f"{settings.public_base_url.rstrip('/')}/f2dq/{quote(project, safe='')}"


# ---------------------------------------------------------------------------
# Message builders
# ---------------------------------------------------------------------------

def _summary_line(alert: dict[str, Any]) -> str:
    when = f"[{alert['time']}] " if alert["time"] else ""
    return f"{when}{EVENT_LABELS[alert['type']]} · {alert['model']}: {alert['message']}"


def build_webhook_payload(
    project: str, alerts: list[dict[str, Any]], *, test: bool = False
) -> dict[str, Any]:
    link = project_url(project)
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    shown = alerts[:MAX_ALERTS_PER_MESSAGE]
    hidden = len(alerts) - len(shown)
    counts = {t: sum(1 for a in alerts if a["type"] == t) for t in EVENT_TYPES}
    title = (
        "f2dq test notification"
        if test
        else f"f2dq: {len(alerts)} new data quality alert{'s' if len(alerts) != 1 else ''} in {project}"
    )
    lines = "\n".join(f"• {_summary_line(a)}" for a in shown)
    if hidden > 0:
        lines += f"\n…and {hidden} more"
    blocks: list[dict[str, Any]] = [
        {"type": "header", "text": {"type": "plain_text", "text": title[:150], "emoji": True}},
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Project*\n{project}"},
                {
                    "type": "mrkdwn",
                    "text": "*Alerts*\n"
                    + ", ".join(f"{counts[t]} {EVENT_LABELS[t].lower()}" for t in EVENT_TYPES),
                },
            ],
        },
    ]
    if lines:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": lines[:2900]}})
    blocks.append(
        {
            "type": "context",
            "elements": [
                {"type": "mrkdwn", "text": f"<{link}|Open {project} in the fast2.dev console> · {generated_at}"}
            ],
        }
    )
    return {
        "text": f"{title} — {link}",
        "blocks": blocks,
        "event": "f2dq.test" if test else "f2dq.alerts",
        "project": project,
        "project_url": link,
        "generated_at": generated_at,
        "alerts": [
            {
                "type": a["type"],
                "label": EVENT_LABELS[a["type"]],
                "model": a["model"],
                "message": a["message"],
                "time": a["time"],
            }
            for a in alerts
        ],
    }


def build_email(project: str, alerts: list[dict[str, Any]], *, test: bool = False) -> tuple[str, str]:
    link = project_url(project)
    subject = (
        "[f2dq] Test notification"
        if test
        else f"[f2dq] {len(alerts)} new data quality alert{'s' if len(alerts) != 1 else ''} in {project}"
    )
    shown = alerts[:MAX_ALERTS_PER_MESSAGE]
    hidden = len(alerts) - len(shown)
    rows = "".join(
        "<tr>"
        f"<td style='padding:6px 8px;border-bottom:1px solid #eee'>{html.escape(EVENT_LABELS[a['type']])}</td>"
        f"<td style='padding:6px 8px;border-bottom:1px solid #eee'>{html.escape(a['model'])}</td>"
        f"<td style='padding:6px 8px;border-bottom:1px solid #eee'>{html.escape(a['message'])}</td>"
        f"<td style='padding:6px 8px;border-bottom:1px solid #eee;white-space:nowrap'>{html.escape(a['time'])}</td>"
        "</tr>"
        for a in shown
    )
    more = f"<p>…and {hidden} more.</p>" if hidden > 0 else ""
    intro = (
        "This is a test notification from fast2.dev Data Quality. Your email channel is configured correctly."
        if test
        else f"New data quality alerts were found for project <strong>{html.escape(project)}</strong>."
    )
    table = (
        "<table style='border-collapse:collapse;font-size:13px'>"
        "<thead><tr>"
        "<th align='left' style='padding:6px 8px'>Alert type</th>"
        "<th align='left' style='padding:6px 8px'>Model / table</th>"
        "<th align='left' style='padding:6px 8px'>Message</th>"
        "<th align='left' style='padding:6px 8px'>Time</th>"
        f"</tr></thead><tbody>{rows}</tbody></table>"
        if rows
        else ""
    )
    body = (
        "<!doctype html><html><body style='font-family:sans-serif;color:#222'>"
        f"<h2 style='font-size:18px'>{html.escape(subject)}</h2>"
        f"<p>{intro}</p>{table}{more}"
        f"<p><a href='{html.escape(link)}'>Open {html.escape(project)} in the fast2.dev console</a></p>"
        "</body></html>"
    )
    return subject, body


# ---------------------------------------------------------------------------
# Senders
# ---------------------------------------------------------------------------

class DeliveryError(RuntimeError):
    """Raised by the senders with a message that is safe to show (no secrets)."""


def send_webhook(url: str, payload: dict[str, Any]) -> None:
    try:
        resp = requests.post(url, json=payload, timeout=HTTP_TIMEOUT_SECONDS)
    except requests.RequestException as exc:
        raise DeliveryError(f"webhook request failed: {type(exc).__name__}") from None
    if resp.status_code >= 400:
        raise DeliveryError(f"webhook returned HTTP {resp.status_code}")


def send_email(recipients: Iterable[str], subject: str, html_body: str, smtp: SmtpSettings) -> None:
    from app.f2dq_engine.notifications.email import build_mime_message

    to = [r for r in recipients if r]
    if not to:
        raise DeliveryError("no email recipients configured")
    msg = build_mime_message(
        mail_from=smtp.sender,
        mail_to=", ".join(to),
        subject=subject,
        html_content=html_body,
    )
    try:
        if smtp.use_ssl:
            server: smtplib.SMTP = smtplib.SMTP_SSL(
                smtp.host, smtp.port, timeout=SMTP_TIMEOUT_SECONDS, context=ssl.create_default_context()
            )
        else:
            server = smtplib.SMTP(smtp.host, smtp.port, timeout=SMTP_TIMEOUT_SECONDS)
        try:
            if smtp.use_tls and not smtp.use_ssl:
                server.ehlo()
                if server.has_extn("starttls"):
                    server.starttls(context=ssl.create_default_context())
                    server.ehlo()
            if smtp.username and smtp.password:
                server.login(smtp.username, smtp.password)
            server.sendmail(smtp.sender, to, msg.as_string())
        finally:
            try:
                server.quit()
            except smtplib.SMTPException:
                pass
    except (smtplib.SMTPException, OSError) as exc:
        raise DeliveryError(f"SMTP delivery failed: {type(exc).__name__}") from None


# ---------------------------------------------------------------------------
# Trigger (called from the regeneration runner's worker thread)
# ---------------------------------------------------------------------------

def _deliver(channel: str, cfg: Any, project: str, alerts: list[dict[str, Any]]) -> None:
    if channel == "webhook":
        url = decrypt_secret(cfg.webhook_url_encrypted)
        if not url:
            raise DeliveryError("webhook URL not configured")
        send_webhook(url, build_webhook_payload(project, alerts))
    else:
        smtp = smtp_settings()
        if smtp is None:
            raise DeliveryError("SMTP is not configured")
        subject, body = build_email(project, alerts)
        send_email(cfg.email_recipients or [], subject, body, smtp)


def load_sent_keys(session: Any, project: str, channel: str, keys: list[str]) -> set[str]:
    from sqlalchemy import select

    from app.models.f2dq_notifications import F2dqSentAlert

    return set(
        session.execute(
            select(F2dqSentAlert.alert_key).where(
                F2dqSentAlert.project == project,
                F2dqSentAlert.channel == channel,
                F2dqSentAlert.alert_key.in_(keys),
            )
        ).scalars()
    )


def record_sent_keys(session: Any, project: str, channel: str, keys: list[str]) -> None:
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    from app.models.f2dq_notifications import F2dqSentAlert

    stmt = pg_insert(F2dqSentAlert).values(
        [{"project": project, "channel": channel, "alert_key": k} for k in keys]
    ).on_conflict_do_nothing(constraint="uq_f2dq_sent_alerts_key")
    session.execute(stmt)
    session.commit()


def notify_new_alerts(project: str, session_factory: Any, alerts_doc: Any = None) -> dict[str, int]:
    """Send not-yet-delivered alerts for ``project``; return ``{channel: sent}``.

    Never raises — any error is logged and the result reflects what was sent.
    """
    from app.models.f2dq_notifications import F2dqNotificationSettings

    result: dict[str, int] = {}
    try:
        if alerts_doc is None:
            from app.services.quality.registry import _safe_read_json, reports_dir

            alerts_doc = _safe_read_json(reports_dir(project) / "alerts.json")
        alerts = extract_alerts(alerts_doc)
        if not alerts:
            return result
        with session_factory() as session:
            cfg = session.get(F2dqNotificationSettings, SETTINGS_ROW_ID)
            if cfg is None:
                return result
            for channel in CHANNELS:
                enabled = cfg.webhook_enabled if channel == "webhook" else cfg.email_enabled
                events = set((cfg.webhook_events if channel == "webhook" else cfg.email_events) or [])
                if not enabled or not events:
                    continue
                candidates = {alert_key(project, a): a for a in alerts if a["type"] in events}
                if not candidates:
                    continue
                already = load_sent_keys(session, project, channel, list(candidates))
                fresh = {k: a for k, a in candidates.items() if k not in already}
                if not fresh:
                    continue
                try:
                    _deliver(channel, cfg, project, list(fresh.values()))
                except DeliveryError as exc:
                    logger.warning("f2dq notify %s via %s failed: %s", project, channel, exc)
                    continue
                except Exception:  # noqa: BLE001
                    logger.exception("f2dq notify %s via %s failed", project, channel)
                    continue
                record_sent_keys(session, project, channel, list(fresh))
                result[channel] = len(fresh)
                logger.info("f2dq notify %s via %s: sent %d alert(s)", project, channel, len(fresh))
    except Exception:  # noqa: BLE001
        logger.exception("f2dq notifications failed for %s (ignored)", project)
    return result


__all__ = [
    "CHANNELS",
    "EVENT_TYPES",
    "EVENT_LABELS",
    "DeliveryError",
    "SmtpSettings",
    "alert_key",
    "build_email",
    "build_webhook_payload",
    "decrypt_secret",
    "encrypt_secret",
    "extract_alerts",
    "mask_url",
    "notify_new_alerts",
    "project_url",
    "send_email",
    "send_webhook",
    "smtp_settings",
]
