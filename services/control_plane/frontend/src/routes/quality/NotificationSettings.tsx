import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Bell, Mail, Send, Webhook } from "lucide-react";
import { Badge } from "@/components/Badge";
import { Button } from "@/components/Button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/Dialog";
import { toast } from "@/components/Toast";
import { ApiError, api } from "@/lib/api";

/**
 * Data Quality → Notifications (administrators only).
 *
 * One global configuration for every f2dq project, Airbyte-style: a
 * webhook channel (Slack-compatible) and an email channel, each with its
 * own event toggles and a "Send test notification" button. The webhook
 * URL is a secret — the API only returns a masked form, and an empty URL
 * field on save keeps the stored one.
 */

type EventType = "anomaly" | "schema_change" | "test";

interface NotificationSettingsDto {
  webhook: {
    enabled: boolean;
    url_configured: boolean;
    url_masked: string | null;
    events: EventType[];
  };
  email: {
    enabled: boolean;
    recipients: string[];
    events: EventType[];
  };
  smtp: { configured: boolean; host: string | null; sender: string | null };
  event_types: { key: EventType; label: string }[];
  updated_at: string | null;
  updated_by: string | null;
}

const ENDPOINT = "/api/f2dq/notifications";
const input = "w-full rounded-md border border-border bg-background px-3 py-2 text-sm";
const label = "mb-1 block text-xs font-medium text-muted-foreground";

function errorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    const body = err.body as { detail?: unknown } | undefined;
    if (body && Array.isArray(body.detail) && body.detail.length > 0) {
      const first = body.detail[0] as { msg?: string };
      if (first?.msg) return first.msg.replace(/^Value error, /, "");
    }
  }
  return err instanceof Error ? err.message : "Unknown error";
}

export function NotificationSettingsButton() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button variant="outline" size="sm" onClick={() => setOpen(true)}>
        <Bell className="mr-1.5 h-3.5 w-3.5" />
        Notifications
      </Button>
      {open && <NotificationSettingsDialog onClose={() => setOpen(false)} />}
    </>
  );
}

function NotificationSettingsDialog({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const query = useQuery({
    queryKey: ["f2dq-notifications"],
    queryFn: () => api.get<NotificationSettingsDto>(ENDPOINT),
  });

  const [webhookEnabled, setWebhookEnabled] = useState(false);
  const [webhookUrl, setWebhookUrl] = useState("");
  const [clearUrl, setClearUrl] = useState(false);
  const [webhookEvents, setWebhookEvents] = useState<EventType[]>([]);
  const [emailEnabled, setEmailEnabled] = useState(false);
  const [recipients, setRecipients] = useState("");
  const [emailEvents, setEmailEvents] = useState<EventType[]>([]);

  useEffect(() => {
    const d = query.data;
    if (!d) return;
    setWebhookEnabled(d.webhook.enabled);
    setWebhookEvents(d.webhook.events);
    setWebhookUrl("");
    setClearUrl(false);
    setEmailEnabled(d.email.enabled);
    setEmailEvents(d.email.events);
    setRecipients(d.email.recipients.join(", "));
  }, [query.data]);

  const save = useMutation({
    mutationFn: () =>
      api.put<NotificationSettingsDto>(ENDPOINT, {
        webhook: {
          enabled: webhookEnabled,
          url: webhookUrl.trim() || null,
          clear_url: clearUrl,
          events: webhookEvents,
        },
        email: {
          enabled: emailEnabled,
          recipients: recipients
            .split(/[\s,;]+/)
            .map((r) => r.trim())
            .filter(Boolean),
          events: emailEvents,
        },
      }),
    onSuccess: (data) => {
      qc.setQueryData(["f2dq-notifications"], data);
      toast.success("Notification settings saved");
    },
    onError: (err) => toast.error(`Save failed: ${errorMessage(err)}`),
  });

  const test = useMutation({
    mutationFn: (channel: "webhook" | "email") =>
      api.post<{ ok: boolean }>(`${ENDPOINT}/test`, { channel }),
    onSuccess: (_d, channel) => toast.success(`Test ${channel} notification sent`),
    onError: (err) => toast.error(`Test failed: ${errorMessage(err)}`),
  });

  const d = query.data;
  const eventTypes = d?.event_types ?? [];
  const toggle = (list: EventType[], key: EventType) =>
    list.includes(key) ? list.filter((k) => k !== key) : [...list, key];

  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[90vh] max-w-2xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Data Quality notifications</DialogTitle>
          <DialogDescription>
            Applies to all Data Quality projects. New alerts are sent once,
            after each project regeneration.
          </DialogDescription>
        </DialogHeader>

        {query.isLoading && <p className="text-sm text-muted-foreground">Loading…</p>}
        {query.isError && (
          <p className="text-sm text-destructive">{errorMessage(query.error)}</p>
        )}

        {d && (
          <div className="space-y-5">
            <section className="space-y-3 rounded-md border border-border p-4">
              <ChannelHeader
                icon={<Webhook className="h-4 w-4" />}
                title="Webhook"
                hint="Slack incoming webhooks and any HTTP endpoint that accepts JSON."
                enabled={webhookEnabled}
                onToggle={setWebhookEnabled}
              />
              <label className="block">
                <span className={label}>Webhook URL</span>
                <input
                  className={`${input} font-mono`}
                  type="password"
                  autoComplete="off"
                  placeholder={
                    d.webhook.url_configured && !clearUrl
                      ? `${d.webhook.url_masked ?? "configured"} (leave empty to keep)`
                      : "https://hooks.slack.com/services/…"
                  }
                  value={webhookUrl}
                  onChange={(e) => {
                    setWebhookUrl(e.target.value);
                    if (e.target.value) setClearUrl(false);
                  }}
                />
              </label>
              {d.webhook.url_configured && (
                <label className="flex items-center gap-2 text-xs text-muted-foreground">
                  <input
                    type="checkbox"
                    checked={clearUrl}
                    onChange={(e) => {
                      setClearUrl(e.target.checked);
                      if (e.target.checked) {
                        setWebhookUrl("");
                        setWebhookEnabled(false);
                      }
                    }}
                  />
                  Remove the stored webhook URL
                </label>
              )}
              <EventToggles
                eventTypes={eventTypes}
                selected={webhookEvents}
                onToggle={(k) => setWebhookEvents((l) => toggle(l, k))}
              />
              <TestButton
                disabled={!d.webhook.url_configured || test.isPending}
                onClick={() => test.mutate("webhook")}
                hint={d.webhook.url_configured ? undefined : "Save a webhook URL first"}
              />
            </section>

            <section className="space-y-3 rounded-md border border-border p-4">
              <ChannelHeader
                icon={<Mail className="h-4 w-4" />}
                title="Email"
                hint={
                  d.smtp.configured
                    ? `Sent through ${d.smtp.host} as ${d.smtp.sender}.`
                    : "Uses the control plane's SMTP settings."
                }
                enabled={emailEnabled}
                onToggle={setEmailEnabled}
                disabled={!d.smtp.configured && !emailEnabled}
              />
              {!d.smtp.configured && (
                <p className="rounded-md border border-warning/40 bg-warning/10 p-2 text-xs">
                  SMTP is not configured for the control plane, so email
                  notifications can't be sent. Configure the control plane
                  SMTP secret in{" "}
                  <Link to="/admin" className="underline" onClick={onClose}>
                    Administration
                  </Link>{" "}
                  (Vault <code className="font-mono">user-console/smtp-secrets</code>).
                </p>
              )}
              <label className="block">
                <span className={label}>Recipients (comma separated)</span>
                <input
                  className={input}
                  placeholder="data-team@example.com, oncall@example.com"
                  value={recipients}
                  onChange={(e) => setRecipients(e.target.value)}
                />
              </label>
              <EventToggles
                eventTypes={eventTypes}
                selected={emailEvents}
                onToggle={(k) => setEmailEvents((l) => toggle(l, k))}
              />
              <TestButton
                disabled={
                  !d.smtp.configured || d.email.recipients.length === 0 || test.isPending
                }
                onClick={() => test.mutate("email")}
                hint={
                  !d.smtp.configured
                    ? "SMTP is not configured"
                    : d.email.recipients.length === 0
                      ? "Save at least one recipient first"
                      : undefined
                }
              />
            </section>

            {d.updated_at && (
              <p className="text-xs text-muted-foreground">
                Last changed {new Date(d.updated_at).toLocaleString()}
                {d.updated_by ? ` by ${d.updated_by}` : ""}.
              </p>
            )}
          </div>
        )}

        <DialogFooter>
          <Button type="button" variant="ghost" size="sm" onClick={onClose}>
            Close
          </Button>
          <Button
            type="button"
            size="sm"
            disabled={!d || save.isPending}
            onClick={() => save.mutate()}
          >
            {save.isPending ? "Saving…" : "Save"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function ChannelHeader({
  icon,
  title,
  hint,
  enabled,
  onToggle,
  disabled,
}: {
  icon: React.ReactNode;
  title: string;
  hint: string;
  enabled: boolean;
  onToggle: (v: boolean) => void;
  disabled?: boolean;
}) {
  return (
    <div className="flex items-start justify-between gap-3">
      <div className="min-w-0">
        <div className="flex items-center gap-2 font-medium">
          {icon}
          {title}
          <Badge tone={enabled ? "success" : "neutral"}>{enabled ? "On" : "Off"}</Badge>
        </div>
        <p className="text-xs text-muted-foreground">{hint}</p>
      </div>
      <label className="flex shrink-0 items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={enabled}
          disabled={disabled}
          onChange={(e) => onToggle(e.target.checked)}
        />
        Enabled
      </label>
    </div>
  );
}

function EventToggles({
  eventTypes,
  selected,
  onToggle,
}: {
  eventTypes: { key: EventType; label: string }[];
  selected: EventType[];
  onToggle: (k: EventType) => void;
}) {
  return (
    <div>
      <span className={label}>Notify on</span>
      <div className="flex flex-wrap gap-4">
        {eventTypes.map((e) => (
          <label key={e.key} className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={selected.includes(e.key)}
              onChange={() => onToggle(e.key)}
            />
            {e.label}
          </label>
        ))}
      </div>
    </div>
  );
}

function TestButton({
  disabled,
  onClick,
  hint,
}: {
  disabled: boolean;
  onClick: () => void;
  hint?: string;
}) {
  return (
    <div className="flex items-center gap-3">
      <Button type="button" variant="outline" size="sm" disabled={disabled} onClick={onClick}>
        <Send className="mr-1.5 h-3.5 w-3.5" />
        Send test notification
      </Button>
      {hint && <span className="text-xs text-muted-foreground">{hint}</span>}
    </div>
  );
}
