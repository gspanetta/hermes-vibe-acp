#!/usr/bin/env python3
"""Provider E2E for the vibe-acp plugin (M1) — without depending on the Hermes gateway.

The `hermes -z` CLI goes through the profile's gateway (attach/daemon). On a host
where the profile's gateway is not supervised, this test exercises EXACTLY the same
transport path as the runtime:

  1. plugin discovery ($HERMES_HOME/plugins/model-providers/vibe-acp)
  2. hermes_cli.auth.resolve_external_process_provider_credentials('vibe-acp')
     → the real resolution of the external_process creds (command/args/base_url)
  3. ProviderProfile.create_client(...) → vibe ACPClient
  4. chat.completions.create(model=..., messages=[...]) → billed ACP prompt

Modes:
  with key:    MISTRAL_API_KEY in the env (or $VIBE_HOME/.env) → must answer PONG
  without key: remove both → must fail fast (< ~35 s) with
               "Missing API key for mistral provider" (error -32000, not a hang)

Never logs the key. Output: JSON {ok, mode, elapsed_s, response|error}.
"""
import json
import os
import sys
import time

sys.path.insert(0, "/opt/hermes")

MODEL = os.environ.get("E2E_MODEL", "")  # installation-specific model id
PROMPT = "Reply ONLY: PONG"


def main() -> int:
    from providers import get_provider_profile
    from hermes_cli.auth import resolve_external_process_provider_credentials

    profile = get_provider_profile("vibe-acp")
    if profile is None:
        print(json.dumps({"ok": False, "error": "provider 'vibe-acp' not registered (plugin not discovered)"}))
        return 1
    creds = resolve_external_process_provider_credentials("vibe-acp")
    client = profile.create_client(api_key=creds["api_key"], base_url=creds["base_url"],
                                   command=creds["command"], args=creds["args"])
    mode = "with_key" if (os.environ.get("MISTRAL_API_KEY") or
                          os.path.isfile(os.path.join(os.environ.get("VIBE_HOME", ""), ".env"))) else "without_key"
    t0 = time.time()
    try:
        resp = client.chat.completions.create(
            model=MODEL,
            messages=[{"role": "user", "content": PROMPT}],
        )
        text = (resp.choices[0].message.content or "").strip()
        out = {"ok": text == "PONG", "mode": mode, "elapsed_s": round(time.time() - t0, 1),
               "response": text[:400]}
    except Exception as exc:  # noqa: BLE001 — reports the error, never logging the env
        msg = str(exc)[:400]
        out = {"ok": "Missing API key" in msg, "mode": mode,
               "elapsed_s": round(time.time() - t0, 1), "error": msg}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
