# One image for both roles (server and build agent); the command picks the role:
#   docker run conduit-ci                         server (same as "serve")
#   docker run conduit-ci agent --server URL …    build agent (needs the Docker socket, see docs/deployment.md)
#   docker run conduit-ci adduser admin           any other server.py command (token, setsecret, config, …)
FROM python:3.13-alpine
# apk upgrade: take the Alpine security fixes released after the base image was built
RUN apk upgrade --no-cache && apk add --no-cache docker-cli docker-cli-buildx git openssh-client
WORKDIR /app
COPY server/requirements.txt ./
# pip is not needed at runtime; removing it also drops its vendored libraries (urllib3, msgpack, …) and their CVEs
RUN pip install --no-cache-dir -r requirements.txt && pip uninstall -y pip
COPY server/server.py ./
COPY server/conduit_server ./conduit_server
COPY server/static ./static
COPY server/conduit.docker.yaml /etc/conduit/conduit.yaml
COPY sdk/conduit ./conduit
COPY deploy/entrypoint.sh /usr/local/bin/conduit-entrypoint
ARG VERSION=dev
ENV CONDUIT_VERSION=$VERSION PYTHONPATH=/app PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
EXPOSE 8000
# Server: /api/health; agent: the process is alive.
HEALTHCHECK --interval=30s --timeout=3s CMD if pgrep -f "[s]erver.py serve" >/dev/null; \
  then wget -qO- http://127.0.0.1:8000/api/health; else pgrep -f "[c]onduit agent" >/dev/null; fi || exit 1
ENTRYPOINT ["conduit-entrypoint"]
CMD ["serve"]
