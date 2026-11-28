# Build-Agent: holt Jobs vom Server, startet die Steps als Geschwister-Container über den Docker-Socket des Hosts.
FROM python:3.13-alpine
RUN apk add --no-cache docker-cli git
WORKDIR /app
COPY cicd ./cicd
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
ENTRYPOINT ["python", "-m", "cicd", "agent"]
