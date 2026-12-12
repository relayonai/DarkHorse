"""GmailGateway against a fake of the googleapiclient call chain (no network)."""
import base64
from email import message_from_bytes

import httplib2
import pytest
from googleapiclient.errors import HttpError

from pipeline.brox.gateway import OutgoingEmail, PermanentSendError, TransientSendError
from pipeline.brox.gmail_gateway import GmailGateway, _classify
from pipeline.brox.mime import build_mime


class _Call:
    def __init__(self, fn):
        self.fn = fn

    def execute(self):
        return self.fn()


class FakeGmail:
    """Implements the subset of users().messages()/labels() the gateway uses."""

    def __init__(self):
        self.store = {}          # id -> {"raw": bytes, "threadId": str, "labelIds": [..]}
        self.label_map = {"SENT": "SENT", "INBOX": "INBOX"}
        self.fail_send = None
        self._n = 0

    # chain
    def users(self):
        return self

    def messages(self):
        return _Messages(self)

    def labels(self):
        return _Labels(self)

    def add(self, raw: bytes, thread="t1", label_ids=("INBOX",)):
        self._n += 1
        mid = f"g{self._n}"
        self.store[mid] = {"raw": raw, "threadId": thread, "labelIds": list(label_ids)}
        return mid


class _Messages:
    def __init__(self, g):
        self.g = g

    def send(self, userId, body):
        def run():
            if self.g.fail_send:
                raise self.g.fail_send
            raw = base64.urlsafe_b64decode(body["raw"])
            mid = self.g.add(raw, body.get("threadId", f"t-new{self.g._n}"), ("SENT",))
            return {"id": mid, "threadId": self.g.store[mid]["threadId"]}
        return _Call(run)

    def get(self, userId, id, format, metadataHeaders=None):
        def run():
            m = self.g.store[id]
            if format == "raw":
                return {"id": id, "threadId": m["threadId"], "labelIds": m["labelIds"],
                        "raw": base64.urlsafe_b64encode(m["raw"]).decode()}
            if format == "minimal":
                return {"id": id, "threadId": m["threadId"], "labelIds": m["labelIds"]}
            msg = message_from_bytes(m["raw"])
            headers = [{"name": h, "value": msg[h]} for h in (metadataHeaders or []) if msg[h]]
            return {"id": id, "threadId": m["threadId"], "payload": {"headers": headers}}
        return _Call(run)

    def list(self, userId, q, maxResults=100, pageToken=None):
        def run():
            if q.startswith("in:sent"):
                ids = [i for i, m in self.g.store.items() if "SENT" in m["labelIds"]]
            else:
                ids = list(self.g.store)
            return {"messages": [{"id": i} for i in ids]}
        return _Call(run)

    def modify(self, userId, id, body):
        def run():
            self.g.store[id]["labelIds"] += body["addLabelIds"]
            return {}
        return _Call(run)


class _Labels:
    def __init__(self, g):
        self.g = g

    def list(self, userId):
        return _Call(lambda: {"labels": [{"name": n, "id": i} for n, i in self.g.label_map.items()]})

    def create(self, userId, body):
        def run():
            lid = f"Label_{len(self.g.label_map)}"
            self.g.label_map[body["name"]] = lid
            return {"id": lid, "name": body["name"]}
        return _Call(run)


REF = "DH-BROX-20261211-NYKBOS-C0"
LABELS = ("DH/Brox/Matched", "DH/Brox/Processed", "DH/Brox/Quarantine", "DH/Brox/Ignored")


def _email(**kw):
    base = dict(sender="ops@darkhorse.example", to=["efe@brox.ai"], subject=f"[{REF}] request",
                text_body="hello", headers={"X-DarkHorse-Workflow-ID": REF}, message_id=f"<{REF}.1@darkhorse.agency>")
    base.update(kw)
    return OutgoingEmail(**base)


def test_send_find_list_fetch_label():
    svc = FakeGmail()
    gw = GmailGateway(svc, query="from:brox.ai", monitor_labels=LABELS)
    receipt = gw.send(_email())
    assert receipt.message_id == f"<{REF}.1@darkhorse.agency>"
    assert gw.find_sent_by_ref(REF).provider_message_id == receipt.provider_message_id

    reply = build_mime(OutgoingEmail(sender="efe@brox.ai", to=["ops@darkhorse.example"], subject=f"Re: [{REF}]",
                                     text_body="report", message_id="<r1@brox.ai>", in_reply_to=receipt.message_id))
    rid = svc.add(reply.as_bytes(), thread=receipt.thread_id)
    assert gw.list_candidates() == [rid]                 # sent copy excluded
    msg = gw.fetch(rid)
    assert (msg.sender, msg.in_reply_to, msg.thread_id) == ("efe@brox.ai", receipt.message_id, receipt.thread_id)
    gw.add_label(rid, "DH/Brox/Matched")
    assert gw.list_candidates() == []                    # labelled messages are skipped


def test_reply_in_thread_is_sent_with_thread_id():
    svc = FakeGmail()
    gw = GmailGateway(svc, query="x", monitor_labels=LABELS)
    first = gw.send(_email())
    second = gw.send(_email(subject=f"Re: [{REF}] request", thread_id=first.thread_id, in_reply_to=first.message_id,
                            message_id="<f1@darkhorse.agency>"))
    assert second.thread_id == first.thread_id


@pytest.mark.parametrize("status,expected", [(503, TransientSendError), (429, TransientSendError),
                                             (400, PermanentSendError), (401, PermanentSendError)])
def test_error_classification(status, expected):
    err = HttpError(httplib2.Response({"status": status}), b'{"error": {"message": "x"}}')
    assert isinstance(_classify(err), expected)
    assert isinstance(_classify(TimeoutError()), TransientSendError)


def test_send_failure_is_classified():
    svc = FakeGmail()
    svc.fail_send = HttpError(httplib2.Response({"status": 500}), b"{}")
    with pytest.raises(TransientSendError):
        GmailGateway(svc, query="x", monitor_labels=LABELS).send(_email())
