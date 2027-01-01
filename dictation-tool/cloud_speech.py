"""Google Cloud Speech-to-Text (v1 REST) with an OAuth 2.0 access token.

No API key is used or stored. The OAuth token comes from auth.GoogleAuth.
Usage is billed to the Google Cloud project named in the quota header
x-goog-user-project.
"""

import base64
import json
import urllib.error
import urllib.request

ENDPOINT = "https://speech.googleapis.com/v1/speech:recognize"
USER_AGENT = "PersianDictation"
MODEL = ""  # optional model override (for example "latest_long")


class CloudSpeechError(Exception):
    """Speech request problem with a user-readable message."""

    def __init__(self, message, status=0):
        super().__init__(message)
        self.status = status


def build_request(flac_bytes, language="fa-IR", sample_rate=16000, model=""):
    config = {
        "encoding": "FLAC",
        "sampleRateHertz": int(sample_rate),
        "languageCode": language,
    }
    if model:
        config["model"] = model
    return {
        "config": config,
        "audio": {
            "content": base64.b64encode(bytes(flac_bytes)).decode("ascii"),
        },
    }


def parse_response(data):
    texts = []
    if not isinstance(data, dict):
        return ""
    for result in data.get("results") or []:
        alternatives = result.get("alternatives") or []
        if not alternatives or not isinstance(alternatives[0], dict):
            continue
        transcript = str(alternatives[0].get("transcript") or "").strip()
        if transcript and (not texts or texts[-1] != transcript):
            texts.append(transcript)
    return " ".join(texts)


def recognize(flac_bytes, access_token, language="fa-IR", project_id="",
              timeout=25, endpoint=None, model=""):
    """Recognize 16 kHz mono FLAC audio. Returns raw transcript text."""
    if not access_token:
        raise CloudSpeechError("Not signed in to Google.", 401)
    url = endpoint or ENDPOINT
    body = json.dumps(build_request(flac_bytes, language, model=model)
                      ).encode("utf-8")
    headers = {
        "Authorization": "Bearer " + access_token,
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    if project_id:
        headers["x-goog-user-project"] = project_id
    req = urllib.request.Request(url, data=body, headers=headers,
                                 method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            raw_err = e.read().decode("utf-8", "replace")
            obj = json.loads(raw_err)
            if isinstance(obj, dict):
                err = obj.get("error")
                if isinstance(err, dict):
                    detail = str(err.get("message") or "")
                elif err:
                    detail = str(err)
        except Exception:
            detail = ""
        if e.code == 401:
            raise CloudSpeechError("Google sign-in expired. Sign in again.",
                                   401) from e
        if e.code == 403:
            raise CloudSpeechError(
                "Google Cloud speech denied access: "
                + (detail[:120] or "check the project and API"), 403) from e
        if e.code == 429:
            raise CloudSpeechError("Google Cloud speech quota reached.",
                                   429) from e
        raise CloudSpeechError(
            "Google Cloud speech error: "
            + (detail[:120] or f"HTTP {e.code}"), e.code) from e
    except urllib.error.URLError as e:
        raise CloudSpeechError("Cannot reach Google Cloud speech.") from e
    except Exception as e:
        raise CloudSpeechError("Google Cloud speech request failed.") from e
    try:
        data = json.loads(raw or "{}")
    except Exception as e:
        raise CloudSpeechError("Google Cloud speech returned invalid data."
                               ) from e
    return parse_response(data)
