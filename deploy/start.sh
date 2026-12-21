#!/bin/sh
set -e

: "${WORD_MCP_AUTH_TOKEN:?WORD_MCP_AUTH_TOKEN is required}"

: "${NGINX_PORT:=8081}"
: "${PORT:=8000}"
export NGINX_PORT

rm -f /etc/nginx/conf.d/default.conf
envsubst '$WORD_MCP_AUTH_TOKEN $NGINX_PORT $PORT' < /etc/nginx/templates/word-mcp.conf.template > /etc/nginx/conf.d/word-mcp.conf

nginx

exec word_mcp_server
