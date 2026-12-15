"""Self-check for the login refresh, without touching Vinted: python test_auth.py"""
import base64
import json
import os
import tempfile
import time

folder = tempfile.mkdtemp()
os.environ.update(STATE_PATH=f"{folder}/state.json", TOKEN_PATH=f"{folder}/token.json")

import requests                     # noqa: E402  (config reads the environment on import)

import auth                         # noqa: E402
import vinted_api as api            # noqa: E402


def jwt(name):
    claims = {"sub": 1, "exp": int(time.time()) + 3600, "name": name}
    return "h." + base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=") + ".s"


class Vinted(requests.Session):
    """Answers the refresh with `reply`: a body, and cookies it sets for www.vinted.nl."""
    reply = ({}, {})

    def post(self, url, timeout=None):
        body, cookies = Vinted.reply
        for name, value in cookies.items():
            self.cookies.set(name, value, domain="www.vinted.nl")
        answer = requests.Response()
        answer.status_code, answer._content = 200, json.dumps(body).encode()
        return answer


api.new_session = Vinted


def start():
    auth.save_state({"refresh_token_web": "R1", "access_token_web": jwt("old")})


# the tokens as cookies only, the body just says how long they last (Vinted since Dec 2026)
start()
Vinted.reply = ({"expires_in": 3599, "token_type": "bearer"}, {"access_token_web": jwt("new"), "refresh_token_web": "R2"})
auth.refresh_now()
state = auth.load_state()
assert state["refresh_token_web"] == "R2" and state["previous_refresh_tokens"] == ["R1"]
assert auth.load_token()["access_token"] == jwt("new") == state["access_token_web"]

# the tokens in the body, as before
start()
Vinted.reply = ({"access_token": jwt("body"), "refresh_token": "R3"}, {})
auth.refresh_now()
assert auth.load_state()["refresh_token_web"] == "R3" and auth.load_token()["access_token"] == jwt("body")

# no new token anywhere: refused, and the stored login is left as it was
start()
Vinted.reply = ({"expires_in": 3599}, {})
try:
    auth.refresh_now()
    raise SystemExit("accepted a refresh without a token")
except auth.AuthError:
    pass
assert auth.load_state()["refresh_token_web"] == "R1"
print("PASS")
