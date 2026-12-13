"""Fake of hermes-agent v0.23.6 `bots/live_delivery.py`, for tests only.

Same public surface and contract as the real module (read at tag v0.23.6):
- find_canonical_live_owner(profile_home): ValueError('profile authority is not ready') when the
  profile's gateway is down; None when the profile has no store; else the owner pin.
- deliver_to_live_owner(profile_home, owner, message, *, delivery_id, author=None,
  notification_category='result'): delivery id = 32..64 lowercase hex; a replay of the same id
  returns its existing receipt (never a second admission); the same id with another payload is
  refused (admission_conflict); PreDialError when the dial died before the RPC (nothing admitted);
  a 'held' refusal carries data={'admitted': False}.
- read_delivery_result(profile_home, delivery_id): the receipt under runtime/bot_live_delivery, or None.
Admission writes the message as a user turn in the profile's 'Bot Chat' (state.db), like the owner.
Behaviour switches (env): FAKE_GW = up | down | predial | held | lost ; FAKE_GW_STATUS = receipt status ;
FAKE_GW_NO_CHAT=1 = the profile has a store but no Bot Chat yet ;
FAKE_GW_DOWN_PROFILES=a,b = only these profiles' authorities are down.
FAKE_GW_LOG: one JSON line per RPC that reached the owner."""
import json
import os
import re
import sqlite3
from pathlib import Path


class PreDialError(ValueError):
    pass


class GatewayRPCError(ValueError):
    def __init__(self, reason, data=None):
        super().__init__(reason)
        self.data = data or {}


def _mode():
    return os.environ.get('FAKE_GW', 'up')


def _root(home):
    return Path(home).resolve() / 'runtime' / 'bot_live_delivery'


def _log(entry):
    path = os.environ.get('FAKE_GW_LOG')
    if path:
        with open(path, 'a', encoding='utf-8') as f:
            f.write(json.dumps(entry) + '\n')


def find_canonical_live_owner(profile_home):
    down = [x for x in os.environ.get('FAKE_GW_DOWN_PROFILES', '').split(',') if x]
    if _mode() == 'down' or Path(profile_home).name in down:
        raise ValueError('profile authority is not ready')
    home = Path(profile_home).resolve()
    if not (home / 'state.db').is_file():
        return None
    tip = '' if os.environ.get('FAKE_GW_NO_CHAT') else 'bc-1'   # '' = no Bot Chat yet (the door would create it)
    return dict(profile_home=str(home), session_id=tip, canonical=True, lease_id='inst-1', live_session_id=tip)


def read_delivery_result(profile_home, delivery_id):
    if not re.fullmatch(r'[0-9a-f]{32,64}', delivery_id or ''):
        raise ValueError('delivery id must be 32 to 64 lowercase hex characters')
    p = _root(profile_home) / (delivery_id + '.json')
    return json.loads(p.read_text(encoding='utf-8')) if p.is_file() else None


def deliver_to_live_owner(profile_home, owner, message, *, delivery_id=None, author=None,
                          notification_category='result'):
    home = Path(profile_home).resolve()
    if owner.get('profile_home') != str(home):
        raise ValueError('owner belongs to a different profile home')
    if not isinstance(delivery_id, str) or not re.fullmatch(r'[0-9a-f]{32,64}', delivery_id):
        raise ValueError('delivery id must be 32 to 64 lowercase hex characters')
    mode = _mode()
    if mode in ('predial', 'down'):
        raise PreDialError('connection refused')
    _log({'id': delivery_id, 'profile': home.name, 'author': author, 'category': notification_category,
          'message': message, 'mode': mode})
    if mode == 'held':
        raise GatewayRPCError('runtime_coordination_required', {'admitted': False})
    root = _root(home)
    root.mkdir(parents=True, exist_ok=True)
    path = root / (delivery_id + '.json')
    if path.is_file():
        rec = json.loads(path.read_text(encoding='utf-8'))
        if rec['message'] != message or rec.get('author') != author:
            raise GatewayRPCError('admission_conflict')
        return rec
    rec = dict(delivery_id=delivery_id, profile_home=str(home), session_id=owner['session_id'] or 'bc-1',
               admission_id='adm-' + delivery_id[:8], message=message,
               status=os.environ.get('FAKE_GW_STATUS', 'queued'), reply='')
    if author is not None:
        rec['author'] = author
    if rec['status'] == 'failed':
        rec.update(error='turn failed', reason='provider_error')
    path.write_text(json.dumps(rec), encoding='utf-8')
    db = sqlite3.connect(home / 'state.db')
    db.execute("INSERT INTO messages (session_id, role, content) VALUES (?,?,?)", (rec['session_id'], 'user', message))
    db.commit()
    db.close()
    if mode == 'lost':
        raise ConnectionResetError('gateway disconnected; turn outcome is unknown')
    return rec
