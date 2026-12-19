#!/bin/sh
# Default process for the image's workspace package ($AGENTHARNESS_PACKAGE, set at
# build time). Arguments replace it, e.g. `alembic upgrade head`.
set -eu

if [ "$#" -gt 0 ]; then
    exec "$@"
fi

case "${AGENTHARNESS_PACKAGE:-}" in
    agentharness-api)
        exec uvicorn api.main:app --host 0.0.0.0 --port 8000
        ;;
    agentharness-runner)
        exec python -m runner
        ;;
    *)
        echo "no default command for AGENTHARNESS_PACKAGE='${AGENTHARNESS_PACKAGE:-}'; pass one as arguments" >&2
        exit 64
        ;;
esac
