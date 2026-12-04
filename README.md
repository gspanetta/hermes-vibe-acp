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
export MISTRAL_API_KEY=<api-key>
bash scripts/install-vibe-config.sh

# 3. Register the provider in Hermes
cp -r . $HERMES_HOME/plugins/model-providers/vibe-acp/
hermes -p <profile> --provider vibe-acp --model <economy-model> -z "ping"
```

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
