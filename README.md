# hermes-vibe-acp

[Hermes](https://hermes-agent.nousresearch.com) **model-provider** plugin that uses
**Mistral Vibe CLI** as its coding brain via **ACP**: Hermes orchestrates
(sessions, memory, prompts), Vibe executes (editing, grep, skills, hooks), and an
optional review gate forces a read-only review before concluding.

Invariant: Hermes ↔ ACP ↔ Vibe. Models, paths, keys = environment variables
(see the table in [SPEC.md](SPEC.md)).

## Quick setup

```bash
# 1. Vibe runtime (persistent venv + symlinks) — F = persistent root
F=$HOME/.local/share/hermes-vibe-acp bash scripts/bootstrap.sh

# 2. Headless vibe config (replaces the placeholders with your models)
export VIBE_ACP_MODEL=<economy-model> VIBE_REVIEW_MODEL=<review-model>
export MISTRAL_API_KEY=<api-key>   # only if vibe is not logged in yet
bash scripts/install-vibe-config.sh

# 3. Register the provider in Hermes
cp -r . $HERMES_HOME/plugins/model-providers/vibe-acp/
hermes -p <profile> --provider vibe-acp --model <economy-model> -z "ping"
```

## Setup with an existing Vibe and Hermes install

If `vibe` is already installed and logged in, and Hermes is already installed,
skip `bootstrap.sh` (it builds a venv you do not need) and do only this:

1. **Check the prerequisites.**
   - `hermes --version` shows 0.23.3 or newer.
   - `which vibe-acp` finds the binary in the `PATH` that Hermes runs with.
     If not, set `HERMES_VIBE_ACP_COMMAND=/full/path/to/vibe-acp` for Hermes.
   - `vibe --version` shows 3.1.4 or newer (the version this repo was verified
     against); older versions may work but are untested.

2. **The key: usually nothing to do.** `vibe`'s own login stores the key in the
   OS keychain (service `ai.mistral.vibe`) and `vibe-acp` reads it from there.
   Set `MISTRAL_API_KEY` only if vibe has no key yet, or if Hermes runs as a
   background service that is not allowed to read the keychain (vibe then fails
   with "Can't read … from the system keyring").

3. **Install the plugin into Hermes.** Only two files are needed:
   ```bash
   mkdir -p ~/.hermes/plugins/model-providers/vibe-acp
   cp plugin.yaml __init__.py ~/.hermes/plugins/model-providers/vibe-acp/
   ```
   Use `$HERMES_HOME` instead of `~/.hermes` if you set it, or
   `~/.hermes/profiles/<profile>/plugins/model-providers/vibe-acp/` for a single
   profile. Restart a running Hermes gateway so it discovers the plugin.

4. **Decide the approval policy.** Vibe's default policy (`accept-edits`) applies
   file edits on its own but asks before shell commands. The plugin answers those
   requests with `cancelled` by default, so vibe cannot run bash. To allow it, set
   for Hermes:
   ```bash
   export VIBE_ACP_APPROVAL=allow
   ```
   or `VIBE_ACP_APPROVAL=allowlist` with `VIBE_ACP_APPROVAL_ALLOWLIST=...` for
   selected tools only.

   An `export` only lasts for the current shell. To make it permanent, put it in
   Hermes' own env file, which the CLI and the gateway load on start (its values
   take precedence over shell exports):
   ```bash
   echo 'VIBE_ACP_APPROVAL=allow' >> ~/.hermes/.env
   ```
   Use `$HERMES_HOME/.env` if you set `HERMES_HOME`. The same file is the place
   for `VIBE_ACP_MODEL` and the other `VIBE_ACP_*` variables. Restart a running
   gateway afterwards; new `hermes` CLI calls pick it up right away.

5. **Optional: default model.** Without `--model`, vibe uses its own
   `active_model`. To set the default from Hermes' side, and to get a model list
   in the picker even when vibe cannot be reached, set `VIBE_ACP_MODEL` (and
   optionally `VIBE_REVIEW_MODEL`) for Hermes.

6. **Test.**
   ```bash
   hermes --provider vibe-acp -z "ping"
   ```
   Add `-p <profile>` and `--model <model-id>` as needed. "Mistral Vibe (ACP)" should
   also appear in the model picker.

7. **Optional: builder/reviewer agents and review gate.**
   `scripts/install-vibe-config.sh` **overwrites** `$VIBE_HOME/config.toml`
   (and writes `hooks.toml` and `agents/`). Back up your config first:
   ```bash
   cp ~/.vibe/config.toml ~/.vibe/config.toml.bak
   VIBE_HOME=~/.vibe VIBE_ACP_MODEL=<model-id> VIBE_REVIEW_MODEL=<model-id> \
     bash scripts/install-vibe-config.sh
   ```
   Note that this config sets `default_approval_policy = "auto-approve"`.
   The gate stays inactive until you arm it with `scripts/revgate-init.sh`
   (see [docs/REVIEW-GATE.md](docs/REVIEW-GATE.md)).

Details: [docs/SETUP.md](docs/SETUP.md) · Review gate: [docs/REVIEW-GATE.md](docs/REVIEW-GATE.md) · Multi-packet/parallelism: [docs/MULTI-PACKET.md](docs/MULTI-PACKET.md) ·
Specification & known pitfalls: [SPEC.md](SPEC.md)

## Docker image

The runtime can also be shipped as an image, with no pip or bootstrap on the host:
a `mistral-vibe==3.2.0` venv (console_scripts `vibe`, `vibe-acp`,
`vibe-app-server`) under `/opt/hermes-vibe/venv`, a minimal config
(`enable_telemetry = false`), the `assets/vibe/` templates (`__VIBE_*__` placeholders,
rendered by `scripts/install-vibe-config.sh`) and the plugin
(`plugin.yaml`, `__init__.py`). `image/Dockerfile` is self-contained
(`FROM python:3.12-slim`), with no `ENV VIBE_HOME` and no secrets at all.

No key-selection wrapper in this image: this repository does not version
one (the infra image ships its own `vibe-acp-keymap`) — nothing is
invented here. The key is still read by vibe from `MISTRAL_API_KEY` /
`$VIBE_HOME/.env`, provided by the consumer's environment.

**Public reference image: `marty314/hermes-vibe:v3.2.0` on Docker Hub.**

```bash
docker run --rm marty314/hermes-vibe:v3.2.0 /opt/hermes-vibe/venv/bin/vibe --version
# expected: vibe 3.2.0
```

Build it yourself (context = repository root, tag derived from the pin):

```bash
bash image/build-local.sh
IMAGE=myorg/hermes-vibe TAG=dev ENGINE=podman bash image/build-local.sh
```

The Dockerfile's `mistral-vibe` pin is the single source of the tag: the script
rejects a diverging `VIBE_VERSION`, and the build fails if `vibe-acp` is not
executable, if `vibe --version` does not return the pin, or if a hard-coded key
appears in the embedded files. Bumping = changing the pin **and** the tag
together (a 3.2.1 exists upstream; the reference image stays on 3.2.0). In a
cluster, the reference upstream build is kaniko (infra, `hermes/vibe-image/build.sh`).

### Kubernetes — seeding via initContainer

Infra pattern (repo `k8s.git`, **not duplicated here**): the `seed-vibe`
initContainer runs on `marty314/hermes-vibe:v3.2.0`, reads `/opt/hermes-vibe`
from its own image and drops it onto the application pod's PVC as
seed-if-missing (`cp -a` only if the destination is absent, then
`chown`), so that a PVC purge or a restart comes back to a healthy state without
human intervention. Exact manifests: `hermes/values-agent.yaml`
(§ `seed-vibe`) and `hermes/vibe-image/README.md` in the infra repo — deliberately
not copied here, to avoid creating two diverging sources.

If you do not trust the published image, build your own
upstream (`bash image/build-local.sh`, or kaniko in your CI), push it to
your registry and pin that tag in your initContainer as well as in your
provider.

## Tests

```bash
python tests/acp_probe.py            # ACP handshake probe (no billed call)
python tests/e2e_tools.py            # M2 tooling/approvals on ACP stub (no billed call)
python tests/e2e_tools.py --live     # same against the real vibe-acp (billed calls)
python tests/e2e_vibe_acp.py         # single-turn E2E (1 billed call)
python tests/e2e_review_gate.py --scenario B   # gate bypassed (VIBE_FAST)
```

## License

MIT
