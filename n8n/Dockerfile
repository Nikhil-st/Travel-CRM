# TripDesk CRM automation engine: n8n with the workflow bundle baked in.
FROM n8nio/n8n:1.123.111

USER root
COPY workflows /td/workflows
COPY credentials.json /td/credentials.json
COPY docker/bootstrap.js docker/entrypoint.sh /td/
RUN chmod 0755 /td/entrypoint.sh && chown -R node:node /td
USER node

ENV N8N_PORT=5678 \
    N8N_RUNNERS_ENABLED=false \
    N8N_BLOCK_ENV_ACCESS_IN_NODE=false \
    NODE_FUNCTION_ALLOW_BUILTIN=crypto \
    N8N_SELF_URL=http://127.0.0.1:5678 \
    N8N_DIAGNOSTICS_ENABLED=false \
    N8N_PERSONALIZATION_ENABLED=false \
    N8N_VERSION_NOTIFICATIONS_ENABLED=false \
    N8N_TEMPLATES_ENABLED=false \
    N8N_HIRING_BANNER_ENABLED=false \
    EXECUTIONS_DATA_PRUNE=true \
    EXECUTIONS_DATA_MAX_AGE=72 \
    EXECUTIONS_DATA_PRUNE_MAX_COUNT=3000 \
    GENERIC_TIMEZONE=Asia/Kolkata \
    TZ=Asia/Kolkata \
    NODE_OPTIONS=--max-old-space-size=320

EXPOSE 5678
ENTRYPOINT ["tini", "--", "/td/entrypoint.sh"]
