"""Restricted writer storage; never stage private state in the reader repository."""
import base64
import json
import urllib.error
import urllib.request

REPO = "kitune2go/manuscript-engine"
ROOT = "daily-story-private"
BASE = "https://api.github.com/repos/" + REPO


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class PrivateStore:
    def __init__(self, token):
        self.token = token
        self.opener = urllib.request.build_opener(NoRedirect)
        repo = self.request("")
        if repo.get("visibility") != "private" or repo.get("full_name") != REPO:
            raise RuntimeError("執筆用リポジトリの非公開設定を確認できません")
        self.request("/contents/" + ROOT + "?ref=main")

    def request(self, suffix, payload=None, missing_ok=False):
        request = urllib.request.Request(
            BASE + suffix, data=None if payload is None else json.dumps(payload).encode(),
            headers={"Authorization": "Bearer " + self.token,
                     "Accept": "application/vnd.github+json", "Content-Type": "application/json"},
            method="GET" if payload is None else "PUT")
        try:
            with self.opener.open(request, timeout=20) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code == 404 and missing_ok:
                return None
            raise RuntimeError(f"非公開の執筆データにアクセスできません (HTTP {exc.code})") from None
        except (ValueError, OSError):
            raise RuntimeError("非公開の執筆データにアクセスできません") from None

    def get(self, path):
        item = self.request("/contents/" + ROOT + "/" + path + "?ref=main", missing_ok=True)
        if item is None:
            return None
        try:
            return json.loads(base64.b64decode(item["content"]))
        except (ValueError, TypeError, KeyError):
            raise RuntimeError("非公開の執筆データの形式が不正です") from None

    def put(self, path, data):
        endpoint = "/contents/" + ROOT + "/" + path
        item = self.request(endpoint + "?ref=main", missing_ok=True)
        encoded = base64.b64encode(json.dumps(data, ensure_ascii=False, indent=2).encode()).decode()
        if item and json.loads(base64.b64decode(item["content"])) == data:
            return
        payload = {"message": "Save daily story writer state", "content": encoded, "branch": "main"}
        if item:
            payload["sha"] = item["sha"]
        self.request(endpoint, payload)
