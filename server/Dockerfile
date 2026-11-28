FROM python:3.13-alpine
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY server.py ./
COPY conduit_server ./conduit_server
COPY static ./static
COPY conduit.docker.yaml /etc/conduit/conduit.yaml
ARG VERSION=dev
ENV CONDUIT_VERSION=$VERSION PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD wget -qO- http://127.0.0.1:8000/api/health || exit 1
CMD ["python", "server.py", "serve"]
