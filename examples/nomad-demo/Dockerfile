FROM nginx:1.27-alpine
ARG VERSION=dev
RUN printf '<!doctype html><title>nomad-demo</title><h1>nomad-demo %s</h1>\n' "$VERSION" > /usr/share/nginx/html/index.html
