#!/bin/sh
set -eu

# Require BACKEND_ORIGIN to be set (no defaults here)
if [ -z "${BACKEND_ORIGIN:-}" ]; then
  echo "ERROR: BACKEND_ORIGIN is not set. Set it via environment (e.g., docker-compose env file)." >&2
  exit 1
fi

AUTH_MODE="${HB_AUTH_MODE:-proxy}"
case "${AUTH_MODE}" in
  lan)
    envsubst '${BACKEND_ORIGIN}' < /etc/nginx/conf.d/lan.conf.template > /etc/nginx/conf.d/default.conf
    ;;
  proxy)
    : "${HB_SESSION_URL:?Private session verifier is required when HB_AUTH_MODE=proxy}"
    envsubst '${BACKEND_ORIGIN} ${HB_SESSION_URL}' < /etc/nginx/conf.d/default.conf.template > /etc/nginx/conf.d/default.conf
    ;;
  *)
    echo "ERROR: Unsupported HB_AUTH_MODE='${AUTH_MODE}' (expected 'proxy' or 'lan')." >&2
    exit 1
    ;;
esac

exec "$@"
