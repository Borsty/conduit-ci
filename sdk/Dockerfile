# Build agent: fetches jobs from the server, starts the steps as sibling containers via the host's Docker socket.
FROM python:3.13-alpine
RUN apk add --no-cache docker-cli git openssh-client
WORKDIR /app
COPY conduit ./conduit
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
ENTRYPOINT ["python", "-m", "conduit", "agent"]
