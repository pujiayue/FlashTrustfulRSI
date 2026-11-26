# Read-only native Claude Code target; inference is relayed by the host.
FROM python:3.12-slim
RUN python -m pip install --no-cache-dir claude-agent-sdk==0.2.153 openai==2.54.0 httpx==0.28.1 requests==2.34.2 PyYAML==6.0.3
ENV PYTHONDONTWRITEBYTECODE=1 HOME=/tmp
USER 65534:65534
WORKDIR /tmp
