#!/bin/sh
set -e

: "${WORD_MCP_AUTH_TOKEN:?WORD_MCP_AUTH_TOKEN is required}"

: "${NGINX_PORT:=8081}"
export NGINX_PORT

rm -f /etc/nginx/conf.d/default.conf
envsubst '$WORD_MCP_AUTH_TOKEN $NGINX_PORT' < /etc/nginx/templates/word-mcp.conf.template > /etc/nginx/conf.d/word-mcp.conf

nginx

exec python -m word_document_server
