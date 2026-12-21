"""Builds the n8n workflow JSON files in ./workflows from readable Python definitions.

Workflows-as-code: every workflow is reviewed in Git, generated deterministically (stable IDs), and
imported into n8n at boot. Run:  python n8n/build.py
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

OUT = Path(__file__).parent / "workflows"
NS = uuid.UUID("6b1f7a52-6f4e-4b7e-9d2a-2a0c7e9c1d11")

SEND_ID = "td90SendMessage0"
ERROR_ID = "td99ErrorHandler"
INBOUND_EMAIL_PROC_ID = "td06bEmailProcss"
WA_CRED = {"whatsAppApi": {"id": "tdWhatsAppCred01", "name": "WhatsApp Cloud API"}}
GMAIL_CRED = {"gmailOAuth2": {"id": "tdGmailOAuthCred", "name": "Gmail account"}}
HOOK_CRED = {"httpHeaderAuth": {"id": "tdCrmWebhookAuth", "name": "CRM automation key"}}

CRM = "={{ $env.CRM_URL }}/api/automation"
KEY_HEADER = {"parameters": [{"name": "X-Automation-Key", "value": "={{ $env.AUTOMATION_KEY }}"}]}


def uid(*parts: str) -> str:
    return str(uuid.uuid5(NS, "/".join(parts)))


class WF:
    def __init__(
        self,
        wid: str,
        name: str,
        key: str,
        *,
        active: bool = True,
        error_handler: bool = True,
        save_success: str = "all",
        tags: tuple[str, ...] = (),
    ):
        self.id, self.name, self.key, self.active = wid, name, key, active
        self.nodes: list[dict] = []
        self.conn: dict[str, dict] = {}
        self.settings = {
            "executionOrder": "v1",
            "saveManualExecutions": True,
            "saveDataSuccessExecution": save_success,
            "saveDataErrorExecution": "all",
            "callerPolicy": "workflowsFromSameOwner",
            "timezone": "Asia/Kolkata",
        }
        if error_handler:
            self.settings["errorWorkflow"] = ERROR_ID
        self.tags = tags

    # ------------------------------------------------------------------ nodes
    def add(self, name: str, type_: str, version: float, params: dict, pos: tuple[int, int], **extra) -> str:
        node = {
            "id": uid(self.id, name),
            "name": name,
            "type": type_,
            "typeVersion": version,
            "position": [pos[0] * 240, pos[1] * 170],
            "parameters": params,
        }
        node.update(extra)
        self.nodes.append(node)
        return name

    def link(self, src: str, dst: str, out: int = 0, inp: int = 0) -> None:
        outs = self.conn.setdefault(src, {"main": []})["main"]
        while len(outs) <= out:
            outs.append([])
        outs[out].append({"node": dst, "type": "main", "index": inp})

    def chain(self, *names: str) -> None:
        for a, b in zip(names, names[1:], strict=False):
            self.link(a, b)

    # ------------------------------------------------------------------ building blocks
    def webhook(
        self,
        name: str,
        path: str,
        pos,
        method: str = "POST",
        mode: str = "lastNode",
        raw: bool = False,
        auth: bool = True,
    ) -> str:
        """CRM-facing webhooks: n8n checks the shared key itself (403 otherwise) and answers with the last
        node's data, or HTTP 500 if the execution fails, so the CRM outbox knows to retry."""
        opts: dict = {}
        if raw:
            opts["rawBody"] = True
        params = {"httpMethod": method, "path": path, "responseMode": mode, "options": opts}
        if mode == "lastNode":
            params["responseData"] = "firstEntryJson"
        extra = {"webhookId": uid(self.id, "webhook", path, method)}
        if auth:
            params["authentication"] = "headerAuth"
            extra["credentials"] = HOOK_CRED
        return self.add(name, "n8n-nodes-base.webhook", 2, params, pos, **extra)

    def schedule(self, name: str, cron: str, pos) -> str:
        return self.add(
            name,
            "n8n-nodes-base.scheduleTrigger",
            1.2,
            {"rule": {"interval": [{"field": "cronExpression", "expression": cron}]}},
            pos,
        )

    def iff(self, name: str, left: str, right: str, pos, op: str = "equals", type_: str = "string") -> str:
        return self.add(
            name,
            "n8n-nodes-base.if",
            2.2,
            {
                "conditions": {
                    "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "loose", "version": 2},
                    "conditions": [
                        {
                            "id": uid(self.id, name, "c"),
                            "leftValue": left,
                            "rightValue": right,
                            "operator": {"type": type_, "operation": op},
                        }
                    ],
                    "combinator": "and",
                },
                "looseTypeValidation": True,
                "options": {},
            },
            pos,
        )

    def switch(self, name: str, value: str, outputs: list[str], pos) -> str:
        rules = []
        for o in outputs:
            rules.append(
                {
                    "conditions": {
                        "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "loose", "version": 2},
                        "conditions": [
                            {
                                "id": uid(self.id, name, o),
                                "leftValue": value,
                                "rightValue": o,
                                "operator": {"type": "string", "operation": "equals"},
                            }
                        ],
                        "combinator": "and",
                    },
                    "renameOutput": True,
                    "outputKey": o,
                }
            )
        return self.add(name, "n8n-nodes-base.switch", 3.2, {"rules": {"values": rules}, "options": {}}, pos)

    def code(self, name: str, js: str, pos, each: bool = False, **extra) -> str:
        p = {"jsCode": js.strip()}
        if each:
            p["mode"] = "runOnceForEachItem"
        return self.add(name, "n8n-nodes-base.code", 2, p, pos, **extra)

    def http(
        self,
        name: str,
        method: str,
        path: str,
        pos,
        body: str | None = None,
        retry: bool = True,
        url: str | None = None,
        never_error: bool = False,
        **extra,
    ) -> str:
        params: dict = {
            "method": method,
            "url": url or f"{CRM}{path}",
            "sendHeaders": True,
            "headerParameters": KEY_HEADER,
            "options": {"timeout": 120000},
        }
        if body is not None:
            params.update({"sendBody": True, "specifyBody": "json", "jsonBody": body})
        if never_error:
            params["options"]["response"] = {"response": {"fullResponse": True, "neverError": True}}
        if retry:
            extra.setdefault("retryOnFail", True)
            extra.setdefault("maxTries", 3)
            extra.setdefault("waitBetweenTries", 3000)
        return self.add(name, "n8n-nodes-base.httpRequest", 4.2, params, pos, **extra)

    def send(self, name: str, pos) -> str:
        """Hand the current items (message requests) to 90 · Send message."""
        return self.add(
            name,
            "n8n-nodes-base.executeWorkflow",
            1.1,
            {
                "source": "database",
                "workflowId": {"__rl": True, "value": SEND_ID, "mode": "id"},
                "mode": "once",
                "options": {"waitForSubWorkflow": True},
            },
            pos,
        )

    def respond(self, name: str, body: str, pos, code: int = 200, text: bool = False) -> str:
        p = {"respondWith": "text" if text else "json", "responseBody": body, "options": {}}
        if code != 200:
            p["options"]["responseCode"] = code
        return self.add(name, "n8n-nodes-base.respondToWebhook", 1.1, p, pos)

    def log_run(self, name: str, pos, items: str, note: str = "''", status: str = "'success'") -> str:
        body = (
            "={{ JSON.stringify({ workflow: '"
            + self.key
            + "', status: "
            + status
            + ", items: "
            + items
            + ", execution_id: $execution.id, note: "
            + note
            + " }) }}"
        )
        return self.http(name, "POST", "/runs", pos, body)

    def note(self, text: str, pos, w: int = 420, h: int = 200, color: int = 7) -> None:
        self.add(
            f"Note {len(self.nodes)}",
            "n8n-nodes-base.stickyNote",
            1,
            {"content": text.strip(), "width": w, "height": h, "color": color},
            pos,
        )

    def json(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "active": self.active,
            "nodes": self.nodes,
            "connections": self.conn,
            "settings": self.settings,
            "pinData": {},
            "versionId": uid(
                self.id, "version", json.dumps(self.nodes, sort_keys=True), json.dumps(self.conn, sort_keys=True)
            ),
            "meta": {"templateCredsSetupCompleted": True},
            "tags": [],
        }


# ============================================================================ shared snippets
def msg_js(template: str, extra: str = "", channels: str = "null", ids: str = "lead_id: $json.lead_id") -> str:
    """Code (each item): turn a due-work item into a Send message request."""
    return f"""
return {{ json: {{ template: '{template}', {ids}, channels: {channels}, vars: {{ {extra} }}, workflow: $workflow.name }} }};
"""


def jobs_again(w: WF, name: str, msg_node: str, pos, fields: str = "...i.json") -> str:
    """After a Send (which returns delivery results), get back one item per original job."""
    return w.code(name, f"return $('{msg_node}').all().map(i => ({{ json: {{ {fields} }} }}));", pos, executeOnce=True)


SPLIT_ITEMS = """
// one item per piece of due work; none → nothing downstream runs
return ($json.items || []).map(i => ({ json: i }));
"""


# ============================================================================ 90 · Send message
def send_message() -> WF:
    w = WF(SEND_ID, "90 · Send message (shared)", "send-message", error_handler=False, tags=("platform",))
    w.note(
        """## 90 · Send message
One delivery path for every message in the system.

1. **Prepare** — the CRM renders the template and applies the rules (opt-out, quiet hours, missing contact, 24 h de-duplication).
2. **Route** — WhatsApp Cloud API / Gmail when the channel is live, otherwise the demo outbox.
3. **Deliver** — 3 attempts with backoff; failures go to the error output, never lost.
4. **Log** — every attempt is recorded on the lead timeline and in Messages.

Go live: open the *WhatsApp Cloud API* and *Gmail account* credentials, connect them, then set `WHATSAPP_LIVE` / `GMAIL_LIVE` on the CRM.""",
        (0, -2),
        w=560,
        h=300,
        color=5,
    )
    t = w.add("When called by a workflow", "n8n-nodes-base.executeWorkflowTrigger", 1, {}, (0, 1))
    prep = w.http(
        "Prepare messages",
        "POST",
        "/messages/prepare",
        (1, 1),
        "={{ JSON.stringify({ template: $json.template, lead_id: $json.lead_id ?? null, booking_id: $json.booking_id ?? null,"
        " channels: $json.channels ?? null, vars: $json.vars ?? {}, workflow: $json.workflow ?? null }) }}",
    )
    flat = w.code(
        "One item per message", "return items.flatMap(i => (i.json.messages || []).map(m => ({ json: m })));", (2, 1)
    )
    route = w.code(
        "Choose route",
        """
const m = $json;
let route = 'demo';
if (m.skip) route = 'skip';
else if (m.live && m.channel === 'whatsapp') route = 'whatsapp';
else if (m.live && m.channel === 'email') route = 'email';
return { json: { ...m, route } };
""",
        (3, 1),
        each=True,
    )
    sw = w.switch("Route", "={{ $json.route }}", ["whatsapp", "email", "demo", "skip"], (4, 1))
    wa = w.add(
        "WhatsApp Cloud API",
        "n8n-nodes-base.whatsApp",
        1,
        {
            "operation": "send",
            "phoneNumberId": "={{ $env.WHATSAPP_PHONE_NUMBER_ID }}",
            "recipientPhoneNumber": "={{ $json.wa_to }}",
            "textBody": "={{ $json.body }}",
            "additionalFields": {},
        },
        (5, 0),
        credentials=WA_CRED,
        retryOnFail=True,
        maxTries=3,
        waitBetweenTries=2000,
        onError="continueErrorOutput",
    )
    gm = w.add(
        "Gmail",
        "n8n-nodes-base.gmail",
        2.1,
        {
            "sendTo": "={{ $json.to }}",
            "subject": "={{ $json.subject }}",
            "emailType": "html",
            "message": "={{ $json.html }}",
            "options": {"appendAttribution": False},
        },
        (5, 1),
        credentials=GMAIL_CRED,
        retryOnFail=True,
        maxTries=3,
        waitBetweenTries=2000,
        onError="continueErrorOutput",
    )
    ok_wa = w.code(
        "Delivered (WhatsApp)",
        "return { json: { ...$('Choose route').item.json, status: 'sent', "
        "provider_id: $json.messages?.[0]?.id ?? null } };",
        (6, -0.4),
        each=True,
    )
    ok_gm = w.code(
        "Delivered (Gmail)",
        "return { json: { ...$('Choose route').item.json, status: 'sent', provider_id: $json.id ?? null } };",
        (6, 0.6),
        each=True,
    )
    fail = w.code(
        "Delivery failed",
        """
const e = $json.error;
const msg = typeof e === 'string' ? e : (e?.message || e?.description || 'delivery failed');
return { json: { ...$('Choose route').item.json, status: 'failed', error: String(msg).slice(0, 500) } };
""",
        (6, 1.6),
        each=True,
    )
    demo = w.code("Demo outbox", "return { json: { ...$json, status: 'simulated' } };", (5, 2.2), each=True)
    skip = w.code("Skipped", "return { json: { ...$json, status: 'skipped' } };", (5, 3.2), each=True)
    log = w.http(
        "Log message",
        "POST",
        "/messages/log",
        (7, 1),
        "={{ JSON.stringify({ lead_id: $json.lead_id, channel: $json.channel, template: $json.template, to: $json.to,"
        " subject: $json.subject, body: $json.body, status: $json.status, live: !!$json.live, provider_id: $json.provider_id ?? null,"
        " error: $json.error ?? null, skip_reason: $json.skip_reason ?? null, workflow: $json.workflow, audience: $json.audience }) }}",
    )
    out = w.code(
        "Result",
        """
return items.map((i, n) => { const m = $('Route').all()[n]?.json || {};
  return { json: { message_id: i.json.id, status: i.json.status } }; });
""",
        (8, 1),
    )
    w.chain(t, prep, flat, route, sw)
    w.link(sw, wa, 0)
    w.link(sw, gm, 1)
    w.link(sw, demo, 2)
    w.link(sw, skip, 3)
    w.link(wa, ok_wa, 0)
    w.link(wa, fail, 1)
    w.link(gm, ok_gm, 0)
    w.link(gm, fail, 1)
    for n in (ok_wa, ok_gm, fail, demo, skip):
        w.link(n, log)
    w.link(log, out)
    return w


# ============================================================================ 01 · Lead capture
QUALIFY_JS = r"""
// Validate, normalise and score the enquiry. Rules live here so sales ops can tune them in n8n.
const b = $json.body || {};
const clean = s => (s == null ? '' : String(s).trim());
const name = clean(b.name).replace(/\s+/g, ' ').slice(0, 120);
let phone = clean(b.phone).replace(/[^\d+]/g, '');
if (phone && !phone.startsWith('+')) phone = phone.length === 10 ? '+1' + phone : (phone.length === 11 && phone[0] === '1' ? '+' + phone : '+' + phone);
if (phone && !/^\+\d{8,15}$/.test(phone)) phone = '';
const email = clean(b.email).toLowerCase();
const emailOk = /^[^@\s]+@[^@\s]+\.[a-z]{2,}$/.test(email);
const problems = [];
if (name.length < 2) problems.push('name is required');
if (!phone && !emailOk) problems.push('a valid phone or email is required');

// ---- lead score (0-100) with reasons the agent can read
const reasons = []; let score = 0;
const srcW = { referral: 25, phone: 20, whatsapp: 18, website: 15, partner: 15, google_ads: 12, facebook: 8, instagram: 8 };
const source = clean(b.source) || 'website';
score += srcW[source] ?? 5; reasons.push(`source ${source} +${srcW[source] ?? 5}`);
const pax = Math.max(1, Math.min(50, parseInt(b.pax || 1, 10) || 1));
const budget = Number(b.budget || 0);
const per = budget / pax;
if (per >= 3000) { score += 25; reasons.push('budget ≥ $3,000 pp +25'); }
else if (per >= 1500) { score += 15; reasons.push('budget ≥ $1,500 pp +15'); }
else if (per >= 700) { score += 8; reasons.push('budget ≥ $700 pp +8'); }
if (b.travel_date) {
  const days = Math.round((new Date(b.travel_date) - new Date()) / 864e5);
  if (days >= 0 && days <= 30) { score += 20; reasons.push('travelling within 30 days +20'); }
  else if (days > 30 && days <= 90) { score += 10; reasons.push('travelling within 90 days +10'); }
}
if (pax >= 4) { score += 10; reasons.push('group of 4+ +10'); }
if (phone && emailOk) { score += 10; reasons.push('phone and email given +10'); }
if (clean(b.notes).length > 25) { score += 5; reasons.push('detailed request +5'); }
score = Math.min(100, score);
const temperature = score >= 70 ? 'hot' : score >= 45 ? 'warm' : 'cold';

return { json: {
  valid: problems.length === 0, problems,
  lead: { ...b, name, phone: phone || null, email: emailOk ? email : null, pax, source,
          score, temperature, score_reasons: reasons },
  event_id: b.event_id ?? null,
} };
"""


def lead_intake() -> WF:
    w = WF("td01LeadCapture0", "01 · Lead capture & qualification", "lead-intake", tags=("pre-sales",))
    w.note(
        """## 01 · Lead capture & qualification
Triggered by the CRM event outbox for every enquiry (website form, manual entry, simulator).

**Validate → score → de-duplicate → assign (load-balanced round robin) → welcome on WhatsApp + email → alert agent → 15-minute call task.**

A failure anywhere returns HTTP 500: the CRM keeps the event and re-delivers it with backoff, so no enquiry is ever lost.""",
        (0, -2),
        w=560,
        h=220,
        color=4,
    )
    hook = w.webhook("CRM event: lead.intake", "lead-intake", (0, 1))
    q = w.code("Qualify lead", QUALIFY_JS, (2, 1), each=True)
    v = w.iff("Valid enquiry?", "={{ $json.valid }}", "true", (3, 1), op="true", type_="boolean")
    bad = w.code(
        "Rejected (invalid)",
        "return [{ json: { accepted: false, problems: $json.problems } }];",
        (4, 2.4),
        executeOnce=True,
    )
    up = w.http("Create or merge lead", "POST", "/leads/upsert", (4, 1), "={{ JSON.stringify($json.lead) }}")
    new = w.iff("New lead?", "={{ $json.created }}", "true", (5, 1), op="true", type_="boolean")
    asg = w.http("Assign agent (round robin)", "POST", "/leads/{{ $json.lead.id }}/assign", (6, 0.4), "={{ '{}' }}")
    msgs = w.code(
        "Welcome + agent alert",
        """
const lead = $('Create or merge lead').first().json.lead;
return [
  { json: { template: 'welcome', lead_id: lead.id, channels: ['whatsapp', 'email'], workflow: $workflow.name } },
  { json: { template: 'agent_new_lead', lead_id: lead.id, channels: ['whatsapp'], workflow: $workflow.name } },
];""",
        (7, 0.4),
    )
    snd = w.send("Send messages", (8, 0.4))
    task = w.http(
        "Open 15-min call task",
        "POST",
        "/tasks",
        (9, 0.4),
        "={{ JSON.stringify({ lead_id: $('Create or merge lead').first().json.lead.id,"
        " title: 'Call new lead within 15 min', due_in_minutes: 15, assignee: 'agent',"
        " priority: $('Create or merge lead').first().json.lead.temperature === 'hot' ? 'high' : 'normal' }) }}",
        executeOnce=True,
    )
    run = w.log_run(
        "Record run",
        (10, 0.4),
        "1",
        "'new lead ' + $('Create or merge lead').first().json.lead.ref + ' → ' + $('Assign agent (round robin)').first().json.agent.name",
    )
    ok = w.code(
        "Accepted",
        "return [{ json: { accepted: true, lead: $('Create or merge lead').first().json.lead.ref, agent: $('Assign agent (round robin)').first().json.agent.name } }];",
        (11, 0.4),
        executeOnce=True,
    )
    dup_run = w.log_run("Record duplicate", (6, 1.8), "1", "'repeat enquiry merged into ' + $json.lead.ref")
    dup_ok = w.code(
        "Merged",
        "return [{ json: { accepted: true, duplicate: true, lead: $('Create or merge lead').first().json.lead.ref } }];",
        (7, 1.8),
        executeOnce=True,
    )
    w.link(hook, q)
    w.link(q, v)
    w.link(v, up, 0)
    w.link(v, bad, 1)
    w.link(up, new)
    w.link(new, asg, 0)
    w.link(new, dup_run, 1)
    w.chain(asg, msgs, snd, task, run, ok)
    w.link(dup_run, dup_ok)
    return w


# ============================================================================ scheduled workflow skeleton
def scheduled(wid: str, name: str, key: str, cron: str, get_path: str, note: str, tags: tuple[str, ...]):
    """Schedule + 'Run now' webhook → GET due work → [per-item branch] and [summary → respond]."""
    w = WF(wid, name, key, tags=tags)
    w.note(note, (0, -2), w=560, h=220, color=6)
    sch = w.schedule("Schedule", cron, (0, 0.4))
    hook = w.webhook("Run now (dashboard)", f"run-{key}", (0, 1.8))
    get = w.http("Get due work", "GET", get_path, (2, 1))
    split = w.code("One item per job", SPLIT_ITEMS, (3, 0.4))
    w.link(sch, get)
    w.link(hook, get)
    w.link(get, split)  # first: process (higher on the canvas → runs first in v1 order)
    return w, get, split


def finish(w: WF, get: str, summary_js: str, row: float = 2.4) -> None:
    """Second branch from 'Get due work': summarise, record the run, answer the dashboard."""
    s = w.code("Summary", summary_js, (3, row))
    run = w.log_run("Record run", (4, row), "$json.items", "$json.summary")
    r = w.code("Result", "return [{ json: $('Summary').first().json }];", (5, row), executeOnce=True)
    w.link(get, s)
    w.chain(s, run, r)


def count_summary(label: str, extra: str = "") -> str:
    return f"""
const items = $('Get due work').first().json.items || [];
{extra}
return {{ json: {{ items: items.length, summary: `{label}` }} }};
"""


def sla_monitor() -> WF:
    w, get, split = scheduled(
        "td02SlaMonitor00",
        "02 · Speed-to-lead SLA monitor",
        "sla-monitor",
        "*/5 * * * *",
        "/sla-breaches",
        """## 02 · Speed-to-lead SLA monitor
Every 5 minutes. New leads not called within **15 min** → WhatsApp nudge to the agent.
Still waiting at **30 min** → email + WhatsApp to the manager and the lead is reassigned.
Each level fires once per lead (the CRM records `sla_level`).""",
        ("pre-sales",),
    )
    sw = w.switch("Nudge or escalate?", "={{ $json.action }}", ["nudge", "escalate"], (4, 0.4))
    nm = w.code(
        "Agent nudge message", msg_js("sla_agent_nudge", "waited: $json.waited", "['whatsapp']"), (5, -0.2), each=True
    )
    ns = w.send("Send nudge", (6, -0.2))
    back = jobs_again(w, "Nudged leads", "Agent nudge message", (7, -0.2), "lead_id: i.json.lead_id")
    nmark = w.http(
        "Mark nudged", "POST", "/sla/{{ $json.lead_id }}", (8, -0.2), "={{ JSON.stringify({ action: 'nudge' }) }}"
    )
    em = w.http(
        "Escalate + reassign",
        "POST",
        "/sla/{{ $json.lead_id }}",
        (5, 1),
        "={{ JSON.stringify({ action: 'escalate' }) }}",
    )
    emsg = w.code(
        "Manager escalation message",
        """
const j = $json; const job = $('One item per job').item.json;
return { json: { template: 'sla_manager_escalation', lead_id: j.lead_id, workflow: $workflow.name,
  vars: { waited: job.waited, agent_name: j.previous_agent, new_agent: j.new_agent } } };""",
        (6, 1),
        each=True,
    )
    es = w.send("Send escalation", (7, 1))
    w.link(split, sw)
    w.link(sw, nm, 0)
    w.link(sw, em, 1)
    w.chain(nm, ns, back, nmark)
    w.chain(em, emsg, es)
    finish(
        w,
        get,
        count_summary(
            "SLA check: ${items.filter(i => i.action === 'nudge').length} nudged, "
            "${items.filter(i => i.action === 'escalate').length} escalated"
        ),
    )
    return w


def quote_sent() -> WF:
    w = WF("td03QuoteDelivry", "03 · Quote delivery", "quote-sent", tags=("sales",))
    w.note(
        """## 03 · Quote delivery
CRM event when an agent sends a quote. Emails the quote and sends a WhatsApp heads-up from the assigned agent.
The follow-up sequence (workflow 04) starts from the CRM's `next_followup_at`.""",
        (0, -2),
        w=520,
        h=180,
        color=4,
    )
    hook = w.webhook("CRM event: quote.sent", "quote-sent", (0, 1))
    m = w.code(
        "Quote messages",
        "return [{ json: { template: 'quote', lead_id: $json.body.lead_id, "
        "channels: ['email', 'whatsapp'], workflow: $workflow.name } }];",
        (2, 1),
    )
    s = w.send("Send quote", (3, 1))
    run = w.log_run(
        "Record run", (4, 1), "1", "'quote for lead ' + $('CRM event: quote.sent').first().json.body.lead_id"
    )
    r = w.code("Done", "return [{ json: { ok: true } }];", (5, 1), executeOnce=True)
    w.link(hook, m)
    w.chain(m, s, run, r)
    return w


def quote_followup() -> WF:
    w, get, split = scheduled(
        "td04FollowUpSeq0",
        "04 · Quote follow-up sequence",
        "quote-followup",
        "*/15 * * * *",
        "/followups-due",
        """## 04 · Quote follow-up sequence
Every 15 minutes: **24 h** WhatsApp nudge → **72 h** email → **7 days** last call → lead marked *lost (no response)*.
Stops automatically when the customer replies (inbound workflows move the lead to Negotiation), books or opts out.
Marketing messages wait for **09:00–21:00 customer time** (quiet hours are reported as deferred).""",
        ("sales",),
    )
    sw = w.switch("Send, close or defer?", "={{ $json.action }}", ["send", "close", "defer"], (4, 0.4))
    m = w.code(
        "Follow-up message",
        """
return { json: { template: $json.template, lead_id: $json.lead_id, channels: [$json.channel], workflow: $workflow.name } };""",
        (5, -0.2),
        each=True,
    )
    s_ = w.send("Send follow-up", (6, -0.2))
    back = jobs_again(w, "Followed-up leads", "Follow-up message", (7, -0.2), "lead_id: i.json.lead_id")
    adv = w.http("Advance sequence", "POST", "/followups/{{ $json.lead_id }}/advance", (8, -0.2), "={{ '{}' }}")
    close = w.http("Close as lost", "POST", "/followups/{{ $json.lead_id }}/advance", (5, 1), "={{ '{}' }}")
    w.link(split, sw)
    w.link(sw, m, 0)
    w.link(sw, close, 1)
    w.chain(m, s_, back, adv)
    finish(
        w,
        get,
        count_summary(
            "Follow-ups: ${items.filter(i => i.action === 'send').length} sent, ${items.filter(i => i.action === 'close').length} "
            "closed, ${items.filter(i => i.action === 'defer').length} deferred (quiet hours)"
        ),
    )
    return w


INBOUND_WA_JS = r"""
// Verify Meta's signature (when WHATSAPP_APP_SECRET is set) and extract text messages.
const crypto = require('crypto');
const secret = $env.WHATSAPP_APP_SECRET;
const raw = $binary?.data?.data ? Buffer.from($binary.data.data, 'base64') : Buffer.from(JSON.stringify($json.body || {}));
if (secret) {
  const sig = ($json.headers['x-hub-signature-256'] || '').replace('sha256=', '');
  const expected = crypto.createHmac('sha256', secret).update(raw).digest('hex');
  if (!sig || sig.length !== expected.length || !crypto.timingSafeEqual(Buffer.from(sig), Buffer.from(expected))) {
    throw new Error('Invalid WhatsApp webhook signature');
  }
}
const body = $json.body || JSON.parse(raw.toString() || '{}');
const out = [];
for (const entry of body.entry || []) for (const ch of entry.changes || []) {
  const v = ch.value || {};
  const names = Object.fromEntries((v.contacts || []).map(c => [c.wa_id, c.profile?.name]));
  for (const m of v.messages || []) {
    const text = m.text?.body ?? m.button?.text ?? m.interactive?.button_reply?.title ?? `[${m.type} message]`;
    out.push({ json: { channel: 'whatsapp', sender: '+' + m.from, name: names[m.from] || null, text, provider_id: m.id } });
  }
}
return out;  // status callbacks (delivered/read) carry no messages and stop here
"""


def inbound_whatsapp() -> WF:
    w = WF("td05InboundWApp0", "05 · Inbound WhatsApp", "inbound-whatsapp", tags=("sales",))
    w.note(
        """## 05 · Inbound WhatsApp (Meta webhook)
**GET** answers Meta's verification handshake (`WHATSAPP_VERIFY_TOKEN`).
**POST** acknowledges immediately, verifies the `X-Hub-Signature-256` signature, then for every message:
logs it on the lead, pauses follow-ups, opens a reply task and alerts the agent. `STOP` opts the customer out.
Unknown numbers become new leads.""",
        (0, -2),
        w=560,
        h=220,
        color=4,
    )
    g = w.webhook("Meta verification (GET)", "whatsapp", (0, 0), method="GET", mode="responseNode", auth=False)
    gv = w.iff("Token matches?", "={{ $json.query['hub.verify_token'] }}", "={{ $env.WHATSAPP_VERIFY_TOKEN }}", (1, 0))
    gok = w.respond("Return challenge", "={{ $json.query['hub.challenge'] }}", (2, -0.4), text=True)
    gno = w.respond("Forbidden", "={{ 'forbidden' }}", (2, 0.6), 403, text=True)
    p = w.webhook("Meta messages (POST)", "whatsapp", (0, 2), mode="onReceived", raw=True, auth=False)
    ex = w.code("Verify + extract messages", INBOUND_WA_JS, (1, 2))
    rec = w.http(
        "Record on lead",
        "POST",
        "/inbound",
        (2, 2),
        "={{ JSON.stringify({ channel: 'whatsapp', sender: $json.sender, text: $json.text, provider_id: $json.provider_id }) }}",
    )
    sw = w.switch("What next?", "={{ $json.action }}", ["notify_agent", "opt_out", "new_lead"], (3, 2))
    na = w.code(
        "Agent alert",
        """
const src = $('Verify + extract messages').item.json;
return { json: { template: 'agent_inbound_reply', lead_id: $json.lead_id, channels: ['whatsapp'], workflow: $workflow.name,
  vars: { inbound_text: String(src.text).slice(0, 300), channel_label: 'WhatsApp' } } };""",
        (4, 1.4),
        each=True,
    )
    oo = w.code("Opt-out confirmation", msg_js("optout_confirm", "", "['whatsapp']"), (4, 2.4), each=True)
    nl = w.http(
        "Create lead from WhatsApp",
        "POST",
        "/leads/upsert",
        (4, 3.4),
        "={{ JSON.stringify({ name: $('Verify + extract messages').item.json.name || ('WhatsApp ' + $('Verify + extract messages').item.json.sender),"
        " phone: $('Verify + extract messages').item.json.sender, source: 'whatsapp', notes: $('Verify + extract messages').item.json.text }) }}",
    )
    nla = w.http("Assign new lead", "POST", "/leads/{{ $json.lead.id }}/assign", (5, 3.4), "={{ '{}' }}")
    nlm = w.code(
        "Welcome new contact",
        """
return { json: { template: 'agent_new_lead', lead_id: $json.lead_id, channels: ['whatsapp'], workflow: $workflow.name } };""",
        (6, 3.4),
        each=True,
    )
    s = w.send("Send", (7, 2))
    w.chain(g, gv)
    w.link(gv, gok, 0)
    w.link(gv, gno, 1)
    w.chain(p, ex, rec, sw)
    w.link(sw, na, 0)
    w.link(sw, oo, 1)
    w.link(sw, nl, 2)
    w.chain(nl, nla, nlm)
    for n in (na, oo, nlm):
        w.link(n, s)
    return w


EMAIL_JS = r"""
// Normalise a Gmail message (or a generic webhook payload) into { sender, subject, text }.
const j = $json.body && $json.body.sender ? $json.body : $json;
const from = j.sender || j.from?.value?.[0]?.address || j.from?.text || j.From || '';
const text = j.text || j.textPlain || j.snippet || '';
const reply = String(text).split(/\nOn .+wrote:\n/)[0].trim();   // drop quoted history
return { json: { channel: 'email', sender: from, subject: j.subject || j.Subject || null,
                 text: reply.slice(0, 4000), provider_id: j.id || j.messageId || null } };
"""


def inbound_email_processor() -> WF:
    w = WF(INBOUND_EMAIL_PROC_ID, "06b · Inbound email processor", "inbound-email", tags=("sales",))
    w.note(
        """## 06b · Inbound email processor
Shared by the Gmail trigger (06) and a webhook for any other mail provider.
Matches the sender to a lead, logs the reply, pauses follow-ups, opens a reply task and alerts the agent.""",
        (0, -2),
        w=520,
        h=170,
        color=4,
    )
    t = w.add("Called by 06 · Gmail trigger", "n8n-nodes-base.executeWorkflowTrigger", 1, {}, (0, 0.6))
    hook = w.webhook("Inbound email webhook", "inbound-email", (0, 2), mode="onReceived")
    n = w.code("Normalise email", EMAIL_JS, (2, 1), each=True)
    rec = w.http(
        "Record on lead",
        "POST",
        "/inbound",
        (3, 1),
        "={{ JSON.stringify({ channel: 'email', sender: $json.sender, subject: $json.subject, text: $json.text, provider_id: $json.provider_id }) }}",
    )
    f = w.iff("Customer matched?", "={{ $json.action }}", "notify_agent", (4, 1))
    m = w.code(
        "Agent alert",
        """
const src = $('Normalise email').item.json;
return { json: { template: 'agent_inbound_reply', lead_id: $json.lead_id, channels: ['whatsapp'], workflow: $workflow.name,
  vars: { inbound_text: (src.subject ? src.subject + ': ' : '') + String(src.text).slice(0, 250), channel_label: 'email' } } };""",
        (5, 0.6),
        each=True,
    )
    s = w.send("Send", (6, 0.6))
    w.link(t, n)
    w.link(hook, n)
    w.chain(n, rec, f)
    w.link(f, m, 0)
    w.link(m, s)
    return w


def inbound_gmail() -> WF:
    w = WF("td06GmailTrigger", "06 · Inbound email (Gmail trigger)", "inbound-email", active=False, tags=("sales",))
    w.note(
        """## 06 · Inbound email (Gmail trigger)
**Inactive until Gmail is connected** (a trigger cannot start without its credential).
Connect the *Gmail account* credential, then switch this workflow on. It polls the inbox every minute and hands
each new email to *06b · Inbound email processor*.""",
        (0, -2),
        w=520,
        h=180,
        color=3,
    )
    t = w.add(
        "New email in inbox",
        "n8n-nodes-base.gmailTrigger",
        1.2,
        {
            "pollTimes": {"item": [{"mode": "everyMinute"}]},
            "simple": False,
            "filters": {"labelIds": ["INBOX"], "readStatus": "unread"},
            "options": {},
        },
        (0, 1),
        credentials=GMAIL_CRED,
    )
    e = w.add(
        "Process inbound email",
        "n8n-nodes-base.executeWorkflow",
        1.1,
        {
            "source": "database",
            "workflowId": {"__rl": True, "value": INBOUND_EMAIL_PROC_ID, "mode": "id"},
            "mode": "once",
            "options": {"waitForSubWorkflow": True},
        },
        (1, 1),
    )
    w.link(t, e)
    return w


def booking_confirmed() -> WF:
    w = WF("td07BookingConfr", "07 · Booking confirmation", "booking-confirmed", tags=("booking",))
    w.note(
        """## 07 · Booking confirmation
CRM event when a lead is booked: confirmation email + WhatsApp, and two tasks for the agent
(traveller documents within 24 h, balance follow-up 3 days before it is due).""",
        (0, -2),
        w=520,
        h=170,
        color=4,
    )
    hook = w.webhook("CRM event: booking.confirmed", "booking-confirmed", (0, 1))
    m = w.code(
        "Confirmation messages",
        "return [{ json: { template: 'booking_confirmed', lead_id: $json.body.lead_id, "
        "booking_id: $json.body.booking_id, channels: ['email', 'whatsapp'], workflow: $workflow.name } }];",
        (2, 1),
    )
    s = w.send("Send confirmation", (3, 1))
    t1 = w.http(
        "Task: traveller documents",
        "POST",
        "/tasks",
        (4, 1),
        "={{ JSON.stringify({ lead_id: $('CRM event: booking.confirmed').first().json.body.lead_id,"
        " title: 'Collect passport copies & traveller details', due_in_minutes: 1440, priority: 'normal' }) }}",
        executeOnce=True,
    )
    run = w.log_run(
        "Record run", (5, 1), "1", "'booking ' + $('CRM event: booking.confirmed').first().json.body.booking_id"
    )
    r = w.code("Done", "return [{ json: { ok: true } }];", (6, 1), executeOnce=True)
    w.link(hook, m)
    w.chain(m, s, t1, run, r)
    return w


def notices_workflow(wid, name, key, cron, path, note, tags, routes: dict[str, str | None]):
    """Booking notices: send the template (if any), then mark the notice so it never repeats."""
    w, get, split = scheduled(wid, name, key, cron, path, note, tags)
    keys = list(routes)
    sw = w.switch("Which notice?", "={{ $json.notice }}", keys, (4, 0.4))
    w.link(split, sw)
    mark = w.http(
        "Mark notice done",
        "POST",
        "/bookings/{{ $json.booking_id }}/notice",
        (8, 0.4),
        "={{ JSON.stringify({ notice: $json.notice }) }}",
    )
    for i, (notice, tpl) in enumerate(routes.items()):
        y = -0.4 + i * 0.9
        if tpl:
            m = w.code(
                f"Message: {notice}",
                f"""
return {{ json: {{ template: '{tpl}', lead_id: $json.lead_id, booking_id: $json.booking_id, workflow: $workflow.name }} }};""",
                (5, y),
                each=True,
            )
            s = w.send(f"Send {notice}", (6, y))
            back = jobs_again(
                w, f"{notice} jobs", f"Message: {notice}", (7, y), f"booking_id: i.json.booking_id, notice: '{notice}'"
            )
            w.link(sw, m, i)
            w.chain(m, s, back, mark)
        else:
            w.link(sw, mark, i)
    finish(
        w,
        get,
        count_summary(
            "${items.length} notices: "
            + "${Object.entries(items.reduce((a, i) => (a[i.notice] = (a[i.notice] || 0) + 1, a), {})).map(([k, v]) => k + ' ' + v).join(', ') || 'none due'}"
        ),
    )
    return w


def payment_reminders() -> WF:
    return notices_workflow(
        "td08PaymentRemnd",
        "08 · Balance reminders",
        "payment-reminders",
        "0 10 * * *",
        "/payments-due",
        """## 08 · Balance reminders
Daily 10:00. Balance due within 3 days → reminder by email + WhatsApp.
Balance overdue → high-priority task for the agent. Each notice is sent once per booking.""",
        ("booking",),
        {"balance_reminder": "payment_reminder", "balance_overdue": None},
    )


def pre_travel() -> WF:
    return notices_workflow(
        "td09PreTravel000",
        "09 · Pre-travel concierge",
        "pre-travel",
        "0 8 * * *",
        "/pretravel-due",
        """## 09 · Pre-travel concierge
Daily 08:00. **T-7** documents checklist (passport, visa/ESTA, insurance) · **T-1** check-in reminder ·
**departure day** moves the trip and lead to *Travelling*.""",
        ("post-sales",),
        {"t7": "pretravel_t7", "t1": "pretravel_t1", "departed": None},
    )


def post_trip() -> WF:
    return notices_workflow(
        "td10PostTrip0000",
        "10 · Post-trip feedback",
        "post-trip",
        "0 11 * * *",
        "/posttrip-due",
        """## 10 · Post-trip feedback
Daily 11:00. The day after return: welcome-home message with a one-tap NPS link (0-10).
The trip and lead move to *Completed*. Answers are routed by workflow 11.""",
        ("post-sales",),
        {"feedback": "posttrip_feedback"},
    )


def nps_router() -> WF:
    w = WF("td11NpsRouter000", "11 · NPS router", "nps-submitted", tags=("post-sales",))
    w.note(
        """## 11 · NPS router
CRM event when a customer submits feedback.
**9-10 promoter** → review request · **7-8 passive** → thank-you ·
**0-6 detractor** → apology, manager email and a service-recovery task due in 24 h.""",
        (0, -2),
        w=520,
        h=180,
        color=4,
    )
    hook = w.webhook("CRM event: nps.submitted", "nps-submitted", (0, 1))
    route = w.http("Classify score", "POST", "/nps/{{ $json.body.booking_id }}/route", (2, 1), "={{ '{}' }}")
    m = w.code(
        "Messages for the group",
        """
const r = $json; const base = { lead_id: r.lead_id, booking_id: r.booking_id, workflow: $workflow.name };
if (r.group === 'promoter') return [{ json: { ...base, template: 'nps_promoter' } }];
if (r.group === 'passive') return [{ json: { ...base, template: 'nps_passive' } }];
return [{ json: { ...base, template: 'nps_detractor' } }, { json: { ...base, template: 'manager_detractor' } }];""",
        (3, 1),
    )
    s = w.send("Send", (4, 1))
    run = w.log_run(
        "Record run",
        (5, 1),
        "1",
        "'NPS ' + $('Classify score').first().json.nps + ' → ' + $('Classify score').first().json.group",
    )
    r = w.code(
        "Done",
        "return [{ json: { ok: true, group: $('Classify score').first().json.group } }];",
        (6, 1),
        executeOnce=True,
    )
    w.link(hook, route)
    w.chain(route, m, s, run, r)
    return w


def winback() -> WF:
    w, get, split = scheduled(
        "td12WinBack00000",
        "12 · Win-back campaign",
        "winback",
        "0 11 * * 1",
        "/winback-candidates",
        """## 12 · Win-back campaign
Mondays 11:00. Lost leads (30+ days) and past customers (90+ days) get one WhatsApp offer per 90 days.
Opted-out customers are never contacted; quiet hours are respected.""",
        ("retention",),
    )
    f = w.iff("Send now?", "={{ $json.action }}", "send", (4, 0.4))
    m = w.code("Win-back message", msg_js("winback", "", "['whatsapp']"), (5, 0.2), each=True)
    s_ = w.send("Send win-back", (6, 0.2))
    back = jobs_again(w, "Contacted leads", "Win-back message", (7, 0.2), "lead_id: i.json.lead_id")
    mark = w.http("Mark contacted", "POST", "/winback/{{ $json.lead_id }}", (8, 0.2), "={{ '{}' }}")
    w.link(split, f)
    w.link(f, m, 0)
    w.chain(m, s_, back, mark)
    finish(
        w,
        get,
        count_summary(
            "Win-back: ${items.filter(i => i.action === 'send').length} contacted, "
            "${items.filter(i => i.action === 'defer').length} deferred (quiet hours)"
        ),
    )
    return w


def daily_report() -> WF:
    w = WF("td13DailyReport0", "13 · Daily sales report", "daily-report", tags=("management",))
    w.note(
        """## 13 · Daily sales report
Every day at 09:00 IST the sales manager gets: new leads, speed-to-lead, quotes, bookings, revenue,
open pipeline, SLA breaches, automation health and the top agents.""",
        (0, -2),
        w=520,
        h=170,
        color=6,
    )
    sch = w.schedule("Daily 09:00", "0 9 * * *", (0, 0.4))
    hook = w.webhook("Run now (dashboard)", "run-daily-report", (0, 1.8))
    get = w.http("Build report", "GET", "/report/daily", (2, 1))
    m = w.code(
        "Report email",
        "return [{ json: { template: 'daily_report', channels: ['email'], workflow: $workflow.name, "
        "vars: { report_date: $json.report_date, report_text: $json.report_text } } }];",
        (3, 1),
    )
    s = w.send("Email manager", (4, 1))
    run = w.log_run("Record run", (5, 1), "1", "'report for ' + $('Build report').first().json.report_date")
    r = w.code(
        "Result",
        "return [{ json: { items: 1, summary: 'Daily report emailed for ' + $('Build report').first().json.report_date } }];",
        (6, 1),
        executeOnce=True,
    )
    w.link(sch, get)
    w.link(hook, get)
    w.chain(get, m, s, run, r)
    return w


def heartbeat() -> WF:
    w = WF("td00Heartbeat000", "00 · Heartbeat", "heartbeat", save_success="none", tags=("platform",))
    w.note(
        "Every 5 minutes: tells the CRM the automation engine is alive (dashboard shows online/offline).",
        (0, -1.4),
        w=420,
        h=120,
        color=7,
    )
    s = w.schedule("Every 5 minutes", "*/5 * * * *", (0, 0))
    h = w.http(
        "Heartbeat",
        "POST",
        "/heartbeat",
        (1, 0),
        "={{ JSON.stringify({ engine: 'n8n', version: $env.N8N_VERSION_LABEL || '1.123', workflow_count: 18 }) }}",
        retry=False,
    )
    w.link(s, h)
    return w


def retry_failed() -> WF:
    w, get, split = scheduled(
        "td98RetryFailed0",
        "98 · Retry failed jobs",
        "retry-failed",
        "*/10 * * * *",
        "/retry-plan",
        """## 98 · Retry failed jobs
Every 10 minutes, for errors in the CRM queue that are due (backoff 2 → 4 → 8 min):
**scheduled workflows** are re-run through their run webhook; **failed CRM events** are re-delivered.
Success resolves the error; the 3rd failure dead-letters it and emails the admin.""",
        ("platform",),
    )
    sw = w.switch("Retry how?", "={{ $json.kind }}", ["run", "event"], (4, 0.4))
    rerun = w.http(
        "Re-run workflow",
        "POST",
        "",
        (5, -0.2),
        "={{ JSON.stringify({ trigger: 'retry', error_id: $json.error_id }) }}",
        url="={{ $env.N8N_SELF_URL }}/webhook/{{ $json.path }}",
        never_error=True,
        retry=False,
    )
    rres = w.code(
        "Run result",
        """
const job = $('One item per job').item.json;
const ok = $json.statusCode >= 200 && $json.statusCode < 300;
return { json: { error_id: job.error_id, ok, note: ok ? `re-run succeeded (attempt ${job.attempt})` : `re-run failed: HTTP ${$json.statusCode}` } };""",
        (6, -0.2),
        each=True,
    )
    redeliver = w.http("Re-deliver event", "POST", "/events/{{ $json.event_id }}/redeliver", (5, 1), "={{ '{}' }}")
    eres = w.code(
        "Event result",
        "const job = $('One item per job').item.json; return { json: { error_id: job.error_id, ok: true, "
        "note: `event #${job.event_id} re-queued for delivery (attempt ${job.attempt})` } };",
        (6, 1),
        each=True,
    )
    result = w.http(
        "Report result",
        "POST",
        "/errors/{{ $json.error_id }}/result",
        (7, 0.4),
        "={{ JSON.stringify({ ok: $json.ok, note: $json.note }) }}",
    )
    dead = w.iff("Gave up?", "={{ $json.alert }}", "true", (8, 0.4), op="true", type_="boolean")
    alert = w.code(
        "Dead-letter alert",
        """
return { json: { template: 'error_alert', channels: ['email'], workflow: $workflow.name,
  vars: { workflow: 'error #' + $json.id, node: '98 · Retry failed jobs', error: 'Gave up after 3 attempts',
          execution_url: '', retry_note: 'dead-lettered — needs a human' } } };""",
        (9, 0.2),
        each=True,
    )
    s = w.send("Email admin", (10, 0.2))
    w.link(split, sw)
    w.link(sw, rerun, 0)
    w.link(sw, redeliver, 1)
    w.chain(rerun, rres, result)
    w.chain(redeliver, eres, result)
    w.chain(result, dead)
    w.link(dead, alert, 0)
    w.link(alert, s)
    finish(w, get, count_summary("Retry: ${items.length} job(s) retried"))
    return w


def error_handler() -> WF:
    w = WF(ERROR_ID, "99 · Error handler", "error-handler", active=False, error_handler=False, tags=("platform",))
    w.note(
        """## 99 · Error handler
Set as the *Error workflow* of every other workflow. On any failed execution it:
1. records the error in the CRM queue (workflow, node, message, link to the execution) — the CRM decides how to retry it,
2. emails the admin (deduplicated: one alert per error per 10 minutes).
Retries are performed by *98 · Retry failed jobs*.""",
        (0, -2),
        w=560,
        h=220,
        color=3,
    )
    t = w.add("On workflow error", "n8n-nodes-base.errorTrigger", 1, {}, (0, 1))
    n = w.code(
        "Normalise error",
        """
const e = $json.execution || {}; const wf = $json.workflow || {};
const err = e.error || $json.trigger?.error || {};
return { json: {
  workflow: wf.name || 'unknown', node: e.lastNodeExecuted || err.node?.name || null,
  message: String(err.message || err.description || 'Unknown error').slice(0, 1000),
  execution_id: e.id ? String(e.id) : null, execution_url: e.url || null,
} };""",
        (1, 1),
        each=True,
    )
    rec = w.http("Record in CRM error queue", "POST", "/errors", (2, 1), "={{ JSON.stringify($json) }}")
    first = w.iff("New error?", "={{ $json.duplicate }}", "true", (3, 1), op="notEquals", type_="string")
    m = w.code(
        "Alert email",
        """
const e = $('Normalise error').item.json;
return { json: { template: 'error_alert', channels: ['email'], workflow: $workflow.name,
  vars: { workflow: e.workflow, node: e.node || '—', error: e.message, execution_url: e.execution_url || '—',
          retry_note: $json.retry_target ? 'automatic (' + $json.retry_target + ')' : 'manual — no safe automatic retry' } } };""",
        (4, 0.8),
        each=True,
    )
    s = w.send("Email admin", (5, 0.8))
    w.chain(t, n, rec, first)
    w.link(first, m, 0)
    w.link(m, s)
    return w


ALL = [
    heartbeat,
    lead_intake,
    sla_monitor,
    quote_sent,
    quote_followup,
    inbound_whatsapp,
    inbound_gmail,
    inbound_email_processor,
    booking_confirmed,
    payment_reminders,
    pre_travel,
    post_trip,
    nps_router,
    winback,
    daily_report,
    send_message,
    retry_failed,
    error_handler,
]


def credentials() -> list[dict]:
    """Placeholders so the WhatsApp/Gmail nodes are pre-wired. Fill them in n8n to go live."""
    return [
        {
            "id": WA_CRED["whatsAppApi"]["id"],
            "name": WA_CRED["whatsAppApi"]["name"],
            "type": "whatsAppApi",
            "data": {"accessToken": "REPLACE_WITH_META_ACCESS_TOKEN", "businessAccountId": "REPLACE_WITH_WABA_ID"},
        },
        {
            "id": HOOK_CRED["httpHeaderAuth"]["id"],
            "name": HOOK_CRED["httpHeaderAuth"]["name"],
            "type": "httpHeaderAuth",
            "data": {"name": "X-Automation-Key", "value": "SET_AT_BOOT_FROM_AUTOMATION_KEY"},
        },
        {
            "id": GMAIL_CRED["gmailOAuth2"]["id"],
            "name": GMAIL_CRED["gmailOAuth2"]["name"],
            "type": "gmailOAuth2",
            "data": {"clientId": "REPLACE_WITH_GOOGLE_CLIENT_ID", "clientSecret": "REPLACE_WITH_GOOGLE_CLIENT_SECRET"},
        },
    ]


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for f in OUT.glob("*.json"):
        f.unlink()
    for build in ALL:
        wf = build()
        names = [n["name"] for n in wf.nodes]
        assert len(names) == len(set(names)), f"duplicate node names in {wf.name}"
        for src, c in wf.conn.items():
            assert src in names, f"{wf.name}: unknown source {src}"
            for outs in c["main"]:
                for d in outs:
                    assert d["node"] in names, f"{wf.name}: unknown target {d['node']}"
        slug = wf.name.split(" · ")[0] + "-" + wf.key
        (OUT / f"{slug}.json").write_text(json.dumps(wf.json(), indent=2, ensure_ascii=False))
    (OUT.parent / "credentials.json").write_text(json.dumps(credentials(), indent=2))
    print(f"wrote {len(ALL)} workflows to {OUT}")


if __name__ == "__main__":
    main()
