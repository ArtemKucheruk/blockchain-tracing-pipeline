#!/bin/bash
# Runs on the EC2 instance (first boot and every deploy): Neo4j and the API as Docker containers.
set -euo pipefail
cd /opt/bybit-trace
source deploy.env
export HOME=/root AWS_DEFAULT_REGION=us-east-1

dnf install -y -q docker
systemctl enable --now docker

NEO4J_PASSWORD=$(aws ssm get-parameter --name /bybit-trace/neo4j-password --with-decryption --query Parameter.Value --output text)
export NEO4J_PASSWORD NEO4J_AUTH="neo4j/$NEO4J_PASSWORD"

if ! docker inspect neo4j >/dev/null 2>&1; then
  docker run -d --name neo4j --restart unless-stopped --network host -v neo4j-data:/data \
    -e NEO4J_AUTH -e NEO4J_PLUGINS='["graph-data-science"]' \
    -e NEO4J_server_memory_heap_max__size=1G -e NEO4J_server_memory_pagecache_size=512M \
    neo4j:5-community
fi

docker build -q -t bybit-api .
docker rm -f bybit-api >/dev/null 2>&1 || true
docker run -d --name bybit-api --restart unless-stopped --network host \
  -e NEO4J_PASSWORD -e BUCKET="$BUCKET" -e WEB_ORIGIN="$WEB_ORIGIN" bybit-api
