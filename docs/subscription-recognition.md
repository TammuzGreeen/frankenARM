# Per-engine subscription recognition

Each engine role selects its own provider and model. Since AILA-396 there are
two roles: the primary engine (engine 1, local Ollama and `UARM_VISION_MODEL_1`
by default) and the on-demand identity fallback (engine 3,
`UARM_IDENTITY_FALLBACK_PROVIDER/MODEL`, alias `UARM_THIRD_*`, disabled by
default). Engine 2 is deprecated and never runs. Nonblank `UARM_ENGINE_N_MODEL`
overrides only that engine's legacy or profile model. Nonblank
`UARM_ENGINE_3_PROVIDER` overrides `UARM_THIRD_PROVIDER`.

**OpenCode is enabled only for the host-qualified Linux 2.4.1 launcher.**
`uarm/opencode_isolation.py` pins the exact qualified client binary and the one
audited, plugin-free UARM ancestor config. Unknown binaries, changed ancestor
settings, system/managed config, ancestor plugin directories and uninspectable
sources fail closed **before any diagnostic client starts or any photos are
read**. Use `claude-code` or local `ollama` if that qualification fails.

The private server uses `OPENCODE_DISABLE_PROJECT_CONFIG=1`,
`OPENCODE_DISABLE_CLAUDE_CODE=1`, `OPENCODE_DISABLE_CLAUDE_CODE_PROMPT=1` and
`OPENCODE_DISABLE_AUTOUPDATE=1`. Each request gets an empty `XDG_CONFIG_HOME` and
an explicit `OPENCODE_CONFIG` containing only the recognition agent and restrictive
policies. `HOME` and the real `XDG_DATA_HOME` preserve the existing sign-in without
copying credentials. Other parent OpenCode/config/API-key overrides are discarded.

Before reading photos, the same private launch environment must return the pinned
version and **exactly** the empty config directory plus the generated recognition
config from `--standalone debug config`, with no unexpected effective settings.
Preflight performs these same source checks without a model request.

After photograph/prompt preparation, the launcher re-audits config sources and
the empty config directory, rehashes the executable, and compares the generated
settings text and launch environment with the verified snapshots. This guard
runs inside the process runner immediately before `Popen`; mutation causes
rejection without starting recognition. The earlier pre-photo checks are retained.

The project/Claude-discovery flags are documented in the V2
[instructions guide](https://opencode.ai/docs/rules/); explicit config redirection
and empty-XDG behavior were additionally qualified on this host. A client update
or ancestor-config change requires repeating the credential-free local
marker-prompt/plugin-sentinel probe before updating the pins. Do not remove the
pins, trust arbitrary versions, or treat `--standalone` alone as isolation.

For example, keep engine 1 local, use the signed-in Claude subscription for
engine 2, and leave the third engine disabled:

```dotenv
UARM_ENGINE_1_PROVIDER=ollama
UARM_ENGINE_2_PROVIDER=claude-code
UARM_ENGINE_2_MODEL=sonnet
UARM_ENGINE_3_PROVIDER=none
```

For the qualified OpenAI path, change only engine 2:

```dotenv
UARM_ENGINE_2_PROVIDER=opencode
UARM_ENGINE_2_MODEL="openai/gpt-6.1-sol#medium"
```

Select a model/alias your Claude Code subscription actually offers. No model or
subscription entitlement is assumed. Qualified OpenCode requests accept
`openai/model#variant` (quote the whole value in `.env`, e.g.
`UARM_ENGINE_2_MODEL="openai/gpt-6.1-sol#medium"`, because unquoted `#` starts a
comment), but never permit a request while isolation is unqualified. The same provider
choices apply independently to engines 1 and 3. Engine 3 additionally retains
`none`, local `ollama`, and the existing `openai-compatible` API backend.

Subscription engine 1 currently requires `UARM_ENGINE_1_PIPELINE=multimodal`.
Local OCR pipeline choices are not silently replaced or sent to the cloud.
Set the pipeline explicitly when switching a profile that uses OCR.

## Installed clients and sign-in

Run the appliance as the user whose clients are signed in, with that user's
HOME. Use Claude Code's normal `claude auth login`, or OpenCode's normal OpenAI
subscription sign-in. Do not copy tokens into UARM, commit credential files,
or substitute a paid API key and call it subscription usage. UARM delegates
authentication and refresh to the installed clients; their account configuration
determines billing and entitlements. API-key billing remains separate.

The CLI must be available to the actual runner, not only an interactive shell.
`UARM_CLAUDE_EXECUTABLE` and `UARM_OPENCODE_EXECUTABLE` accept absolute executable
paths. Default-name discovery also checks `~/.local/bin/claude` and
`~/.opencode/bin/opencode`. Containers need their own qualified CLI runtime and
sign-in; the host installation is not automatically exposed to them.

Claude Code needs the documented `--safe-mode`, stream-JSON image input and
tool-disabling flags. OpenCode's `run --format json --file`, primary-agent steps
and permission policies are used only after the pinned isolation checks above.
Incompatible/unqualified clients fail closed.

## Privacy and evidence

Selecting a subscription backend opts that engine into uploading the retained
disc photographs and recognition prompt to its cloud provider. Engine 1/2
requests stay independent; no earlier identity claims are supplied to either.
Engine 3 persists a blind answer before its separate adjudication request
discloses prior claims. Its required explanation, uncertainty and detention
rules are unchanged.

Each request gets a fresh private working directory and conversation, no model
tools, no approval bypass, and no shell interpolation. OpenCode uses a private
server after qualification, never the operator's shared session. These flags are
not an OS sandbox. No optical access or publication authority is granted to the
model. Claude session persistence is disabled; OpenCode retains an archived session
in its client-managed data store. Provider and client retention policies still apply.
CLI authentication remains client-owned. API-key/endpoint environment overrides
are not forwarded. stdout, time and model response sizes are bounded; stderr
is not persisted. Invalid, truncated, unavailable or timed-out answers cannot
establish identity or bypass existing verification.

Prompt, raw model answer, configured model/provider, image hashes and parse
method remain observation evidence. Executable preflight checks do not claim
that a subscription, image-capable model or network request has been qualified.
Mocked software tests do not qualify physical recognition or a rip.
