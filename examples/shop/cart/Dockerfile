FROM python:3.13-alpine
ARG VERSION=dev
ENV APP_VERSION=${VERSION}
RUN adduser -S app
USER app
COPY app.py /app/app.py
EXPOSE 8080
CMD ["python", "/app/app.py"]
