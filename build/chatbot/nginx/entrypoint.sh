#!/bin/sh
set -eu
: "${CHATBOT_WS_URL:=ws://localhost:30900/ws/chat}"
export CHATBOT_WS_URL
envsubst '$CHATBOT_WS_URL' < /usr/share/nginx/html/config.js.template > /usr/share/nginx/html/config.js
exec nginx -g 'daemon off;'
