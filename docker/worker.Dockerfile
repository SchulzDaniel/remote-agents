FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    git \
    nodejs \
    npm \
    && rm -rf /var/lib/apt/lists/*

# Install Antigravity CLI (agy)
RUN curl -fsSL https://antigravity.google/cli/install.sh | bash

WORKDIR /app
COPY scripts/harnesses/ /app/scripts/harnesses/

ENV PATH="/root/.local/bin:${PATH}"
ENV SSH_CONNECTION="1"
ENV PYTHONUNBUFFERED=1
