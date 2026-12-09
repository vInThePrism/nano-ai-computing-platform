# Python SDK and CLI

```
sdk/python/
├── openapi.json                 exported from the backend (make sdk)
├── openapi-python-client.yaml   generator settings
├── miniai-client/               GENERATED - do not edit; `make sdk` rewrites it
└── miniai-cli/                  hand-written `miniai` command on top of the SDK
```

The SDK is generated from the platform's OpenAPI document with
[openapi-python-client](https://github.com/openapi-generators/openapi-python-client),
and CI fails if the committed SDK differs from what the current API would
generate. A field renamed on the server therefore shows up as a type error in
the CLI's build, not as a researcher's failed job.

```bash
cd sdk/python/miniai-cli && uv sync
export MINIAI_URL=http://localhost:8000      # MINIAI_BACKEND=kubernetes make dev-backend
uv run miniai submit llama-sft --tenant research --replicas 4 --gpus 8 --topology required:rack
uv run miniai ls
uv run miniai why research/llama-sft        # root-cause report (queueing, preemption, GPU faults)
uv run miniai timeline research/llama-sft
uv run miniai cancel research/llama-sft
```

Why generated and not hand-written: the API is the contract; a generator keeps
every endpoint and error type in the SDK for free (including problem+json error
bodies, which caught a router that returned FastAPI's default `{"detail": ...}`).
The cost is less idiomatic code, which is why the CLI is a thin hand-written
layer on top.
