"""Disabled by default. Attach only to trusted identity and owner transports."""
import json
from http.client import HTTPConnection
from .policy import Policy, Action


class Automation:
    def __init__(self, grants, subscriptions, token, notify, connection=HTTPConnection):
        self.policy = Policy(grants, subscriptions, self._call)
        self._token = token
        self._connect = connection
        self._notify = notify

    def _call(self, action):
        if not self._token:
            raise PermissionError
        domain, operation = action.operation.split(".")
        conn = self._connect("supervisor", timeout=5)
        try:
            conn.request("POST", f"/core/api/services/{domain}/{operation}",
                         json.dumps({"entity_id":action.entity}),
                         {"Authorization":"Bearer "+self._token,"Content-Type":"application/json"})
            result = conn.getresponse()
            return result.status == 200
        finally:
            conn.close()

    def request(self, authenticated_resident, entity, operation):
        return self.policy.request(Action(authenticated_resident, entity, operation))

    def on_event(self, event):
        if event.get("event_type") != "state_changed":
            return
        data = event["data"]
        old = (data.get("old_state") or {}).get("state")
        new = (data.get("new_state") or {}).get("state")
        if new in (None,"unavailable","unknown"):
            return
        for resident in self.policy.event_targets(data["entity_id"], old, new):
            self._notify(resident, {"entity_id":data["entity_id"],"state":new})
