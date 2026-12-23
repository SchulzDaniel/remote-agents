FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    gh \
    git \
    && rm -rf /var/lib/apt/lists/*

# Copy static Docker CLI binary to spawn disposable sibling worker containers
COPY --from=docker:27-cli /usr/local/bin/docker /usr/local/bin/docker

WORKDIR /app
COPY scripts/ /app/scripts/

ENV PYTHONUNBUFFERED=1
CMD ["python3", "scripts/poll_issues.py", "--watch"]
